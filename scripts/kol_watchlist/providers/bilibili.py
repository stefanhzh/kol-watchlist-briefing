#!/usr/bin/env python3
"""Bilibili provider using the public space page's browser API calls."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
from typing import Any

from .base import BaseProvider
from ..models import ProviderResult, WatchAccount, WatchItem
from ..utils import canonicalize_url, clean_text, iso_now, stable_id


ROOT = Path(__file__).resolve().parents[3]


class BilibiliProvider(BaseProvider):
    platform = "bilibili"

    def fetch(self, account: WatchAccount, *, lookback_hours: int) -> ProviderResult:
        uid = account.account_id or account.handle
        if not uid:
            return ProviderResult(account=account, status="skipped", error="Missing account_id Bilibili UID.")
        try:
            payload = self._fetch_space_video_payload(uid)
            videos = payload.get("data", {}).get("list", {}).get("vlist", [])
            if not isinstance(videos, list):
                videos = []
            items = self._items_from_vlist(account, videos, lookback_hours)
        except Exception as exc:  # noqa: BLE001
            return ProviderResult(account=account, status="failed", error=f"{exc.__class__.__name__}: {exc}")
        return ProviderResult(account=account, items=items, status="ok")

    def _fetch_space_video_payload(self, uid: str) -> dict[str, Any]:
        errors: list[str] = []
        for attempt in range(1, 4):
            try:
                return self._fetch_space_video_payload_once(uid, attempt=attempt)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"attempt {attempt}: {exc}")
        raise RuntimeError("; ".join(errors))

    def _fetch_space_video_payload_once(self, uid: str, *, attempt: int) -> dict[str, Any]:
        try:
            from playwright.sync_api import sync_playwright
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError("Playwright is required for Bilibili browser fetching.") from exc

        chrome_path = _chrome_executable_path()
        launch_kwargs: dict[str, Any] = {
            "headless": True,
            "args": ["--disable-blink-features=AutomationControlled", "--no-sandbox"],
        }
        if chrome_path:
            launch_kwargs["executable_path"] = chrome_path

        captured: list[dict[str, Any]] = []
        with sync_playwright() as playwright:
            context = playwright.chromium.launch_persistent_context(
                _bilibili_user_data_dir(),
                user_agent=(
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/136.0.0.0 Safari/537.36"
                ),
                viewport={"width": 1365 + attempt * 13, "height": 900 + attempt * 7},
                locale="zh-CN",
                timezone_id="Asia/Shanghai",
                extra_http_headers={"Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"},
                **launch_kwargs,
            )
            try:
                context.add_init_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined});")
                page = context.new_page()

                def on_response(response: Any) -> None:
                    if "x/space/wbi/arc/search" not in response.url:
                        return
                    try:
                        data = response.json()
                    except Exception:  # noqa: BLE001
                        return
                    if isinstance(data, dict):
                        captured.append(data)

                page.on("response", on_response)
                page.goto(f"https://space.bilibili.com/{uid}/video", wait_until="domcontentloaded", timeout=60000)
                page.wait_for_timeout(5000)
                page.mouse.move(200 + attempt * 10, 300 + attempt * 20)
                page.mouse.wheel(0, 1000)
                page.wait_for_timeout(25000)
                page.close()
            finally:
                context.close()

        for payload in captured:
            if payload.get("code") == 0 and payload.get("data", {}).get("list", {}).get("vlist"):
                return payload
        if captured:
            raise RuntimeError(f"Bilibili video API returned no usable vlist: {captured[-1].get('message', 'unknown')}")
        raise RuntimeError("Bilibili video API response was not observed from the space page.")

    def _items_from_vlist(self, account: WatchAccount, videos: list[Any], lookback_hours: int) -> list[WatchItem]:
        items: list[WatchItem] = []
        for video in videos:
            if not isinstance(video, dict):
                continue
            title = clean_text(str(video.get("title") or ""))
            bvid = clean_text(str(video.get("bvid") or ""))
            if not title or not bvid:
                continue
            created = _epoch_to_iso(video.get("created"))
            if created and not self.within_lookback(created, lookback_hours):
                continue
            url = f"https://www.bilibili.com/video/{bvid}"
            canonical = canonicalize_url(url)
            description = clean_text(str(video.get("description") or ""))
            content_id = bvid or str(video.get("aid") or canonical)
            items.append(
                WatchItem(
                    id=f"bilibili:{stable_id(account.key, content_id, title)}",
                    platform="bilibili",
                    account_id=account.account_id or account.handle,
                    account_display_name=account.display_name,
                    account_priority=account.priority,
                    content_id=content_id,
                    content_type="video",
                    title=title,
                    text=description,
                    url=url,
                    canonical_url=canonical,
                    published_at=created,
                    fetched_at=iso_now(),
                    author_name=clean_text(str(video.get("author") or account.display_name)),
                    topics_configured=list(account.topics),
                    metrics={
                        "play": video.get("play"),
                        "comment": video.get("comment"),
                        "danmaku": video.get("video_review"),
                    },
                    source_method=account.source_mode or "browser_api",
                    source_reliability="browser_api",
                    enrichment_status=account.enrichment_level,
                    dedupe_key=canonical or content_id,
                    state_key=account.key,
                )
            )
            if len(items) >= account.fetch_limit:
                break
        return items


def _epoch_to_iso(value: Any) -> str:
    try:
        timestamp = int(value)
    except (TypeError, ValueError):
        return ""
    return datetime.fromtimestamp(timestamp, tz=timezone.utc).isoformat()


def _chrome_executable_path() -> str:
    configured = os.environ.get("BILIBILI_CHROME_PATH", "").strip()
    if configured and Path(configured).exists():
        return configured
    candidates = [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    ]
    for candidate in candidates:
        if Path(candidate).exists():
            return candidate
    return ""


def _bilibili_user_data_dir() -> str:
    configured = os.environ.get("BILIBILI_USER_DATA_DIR", "").strip()
    path = Path(configured) if configured else ROOT / "data" / "kol_watchlist" / "bilibili_browser"
    path.mkdir(parents=True, exist_ok=True)
    return str(path.resolve())
