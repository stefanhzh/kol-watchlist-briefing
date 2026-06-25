#!/usr/bin/env python3
"""Experimental Xiaohongshu watchlist provider via local search connectors."""

from __future__ import annotations

from math import ceil
import json
import os
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit, urlunsplit
from urllib.request import Request, urlopen

from .base import BaseProvider
from ..models import ProviderResult, WatchAccount, WatchItem
from ..utils import canonicalize_url, clean_text, iso_now, stable_id


class XiaohongshuProvider(BaseProvider):
    platform = "xiaohongshu"

    def fetch(self, account: WatchAccount, *, lookback_hours: int) -> ProviderResult:
        query = clean_text(account.handle or account.account_id or account.display_name)
        if not query:
            return ProviderResult(account=account, status="skipped", error="Missing Xiaohongshu creator name or query.")

        config = {
            "id": "xiaohongshu",
            "use_xiaohongshu_mcp": True,
            "use_mediacrawler": True,
            "mcp_max_notes_count": account.fetch_limit,
            "mcp_request_interval_seconds": 0,
            **account.raw,
        }
        lookback_days = max(1, ceil(lookback_hours / 24))
        try:
            raw_items = self._search(query, lookback_days=lookback_days, limit=account.fetch_limit, config=config)
        except Exception as exc:  # noqa: BLE001
            return ProviderResult(
                account=account,
                status="failed",
                error=f"{exc.__class__.__name__}: {exc}",
                diagnostics=[
                    "Xiaohongshu is experimental and depends on a logged-in local MCP/MediaCrawler setup.",
                    "Set XIAOHONGSHU_MCP_API_BASE or start a logged-in Chrome CDP session for steadier capture.",
                ],
            )

        items = [self._to_watch_item(account, item) for item in raw_items]
        items = [item for item in items if item is not None]
        status = "ok" if items else "no_results"
        diagnostics = [
            "Experimental source: Xiaohongshu account monitoring is search/login-state based, not a guaranteed official feed."
        ]
        if not items:
            diagnostics.append("No matching notes were returned; confirm local login/MCP/CDP state and the exact creator name.")
        return ProviderResult(account=account, items=items, status=status, diagnostics=diagnostics)

    def _search(self, query: str, *, lookback_days: int, limit: int, config: dict[str, Any]) -> list[Any]:
        try:
            from scripts.cross_platform_search.connectors.xiaohongshu_cn import search
        except Exception:  # noqa: BLE001
            return _search_xiaohongshu_mcp(query, limit=limit, config=config)
        return search(
            query,
            lookback_days=lookback_days,
            limit=limit,
            config=config,
            timeout=int(config.get("timeout_seconds") or 90),
        )

    def _to_watch_item(self, account: WatchAccount, raw_item: Any) -> WatchItem | None:
        title = clean_text(_field(raw_item, "title") or _field(raw_item, "summary"))
        url = clean_text(_field(raw_item, "canonical_url") or _field(raw_item, "url"))
        if not title and not url:
            return None
        original_id = clean_text(_field(raw_item, "original_id") or _field(raw_item, "id"))
        summary = clean_text(_field(raw_item, "summary"))
        author = clean_text(_field(raw_item, "author") or account.display_name)
        content_id = original_id or stable_id(account.key, url, title)
        canonical = canonicalize_url(url)
        return WatchItem(
            id=f"xiaohongshu:{stable_id(account.key, content_id, title)}",
            platform="xiaohongshu",
            account_id=account.account_id or account.handle or account.display_name,
            account_display_name=account.display_name,
            account_priority=account.priority,
            content_id=content_id,
            content_type="note",
            title=title or summary[:80] or "Xiaohongshu note",
            text=summary,
            url=url,
            canonical_url=canonical,
            published_at=clean_text(_field(raw_item, "published_at")),
            fetched_at=iso_now(),
            author_name=author,
            topics_configured=list(account.topics),
            metrics=dict(_field(raw_item, "engagement") or {}),
            source_method="xiaohongshu_local_connector",
            source_reliability="experimental_probe",
            enrichment_status=account.enrichment_level or "metadata",
            dedupe_key=canonical or content_id,
            state_key=account.key,
        )


def _search_xiaohongshu_mcp(query: str, *, limit: int, config: dict[str, Any]) -> list[dict[str, Any]]:
    base_url = str(config.get("xiaohongshu_mcp_api_base") or config.get("mcp_api_base") or os.environ.get("XIAOHONGSHU_MCP_API_BASE") or "").strip()
    if not base_url:
        raise RuntimeError("XIAOHONGSHU_MCP_API_BASE is not configured and the optional cross_platform_search connector is unavailable.")
    path = str(config.get("mcp_search_path") or "/api/v1/search/notes")
    if not path.startswith("/"):
        path = "/" + path
    parsed = urlsplit(base_url.rstrip("/") + path)
    url = urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urlencode({"keyword": query, "limit": str(max(1, limit))}), ""))
    headers = {"Accept": "application/json", "User-Agent": "kol-watchlist/1.0"}
    token = str(config.get("xiaohongshu_mcp_token") or config.get("mcp_token") or os.environ.get("XIAOHONGSHU_MCP_TOKEN") or "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    try:
        with urlopen(Request(url, headers=headers), timeout=int(config.get("timeout_seconds") or 30)) as response:
            payload = json.loads(response.read().decode("utf-8", errors="replace"))
    except HTTPError as exc:
        raise RuntimeError(f"Xiaohongshu MCP returned HTTP {exc.code}") from exc
    except (TimeoutError, URLError) as exc:
        raise RuntimeError(f"Xiaohongshu MCP request failed: {exc.__class__.__name__}") from exc
    return _extract_mcp_notes(payload)


def _extract_mcp_notes(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if not isinstance(payload, dict):
        return []
    data = payload.get("data", payload)
    if isinstance(data, list):
        return [item for item in data if isinstance(item, dict)]
    if isinstance(data, dict):
        for key in ("items", "notes", "list", "results"):
            value = data.get(key)
            if isinstance(value, list):
                return [item for item in value if isinstance(item, dict)]
    return []


def _field(item: Any, name: str) -> Any:
    if isinstance(item, dict):
        if name == "summary":
            return item.get("summary") or item.get("desc") or item.get("description") or item.get("content") or ""
        if name == "author":
            user = item.get("user") if isinstance(item.get("user"), dict) else {}
            return item.get("author") or item.get("nickname") or user.get("nickname") or ""
        if name == "url":
            return item.get("url") or item.get("note_url") or item.get("share_url") or _note_url(item)
        if name == "canonical_url":
            return item.get("canonical_url") or item.get("url") or item.get("note_url") or item.get("share_url") or _note_url(item)
        if name == "original_id":
            return item.get("original_id") or item.get("note_id") or item.get("noteId") or item.get("id") or ""
        if name == "engagement":
            return {
                "likes": item.get("liked_count") or item.get("likes") or 0,
                "collects": item.get("collected_count") or item.get("collects") or 0,
                "comments": item.get("comment_count") or item.get("comments") or 0,
                "shares": item.get("share_count") or item.get("shares") or 0,
            }
        return item.get(name, "")
    return getattr(item, name, "")


def _note_url(item: dict[str, Any]) -> str:
    note_id = str(item.get("note_id") or item.get("noteId") or item.get("id") or "").strip()
    return f"https://www.xiaohongshu.com/explore/{note_id}" if note_id else ""
