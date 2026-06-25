#!/usr/bin/env python3
"""Generate readable content briefs from available KOL item material."""

from __future__ import annotations

import re
from typing import Iterable

from .models import WatchItem
from .utils import clean_text


NOISE_PATTERNS = [
    r"欢迎.*?(订阅|关注|点赞|转发)",
    r"点击.*?(链接|阅读原文)",
    r"https?://\S+",
    r"商务合作[:：].*",
    r"加入会员.*",
]


def enrich_items_with_content_briefs(items: Iterable[WatchItem]) -> None:
    for item in items:
        item.content_brief = build_content_brief(item)


def build_content_brief(item: WatchItem, *, max_chars: int = 520) -> str:
    material = _best_material(item)
    material_name = _material_name(item)
    title = clean_text(item.title)
    if not material:
        return _truncate(f"这条更新的可见材料只有标题。主题是「{title}」，需要点开源页面或补 transcript 才能进一步判断具体论点。", max_chars)

    cleaned = _clean_material(material)
    sentences = _split_sentences(cleaned)
    selected = _select_sentences(sentences, title=title, limit=4)
    if not selected:
        selected = [cleaned[:260]]

    lead = f"这条更新围绕「{title}」。"
    if material_name:
        lead += f" 已抓到{material_name}。"
    body = " ".join(selected)
    return _truncate(f"{lead}{body}", max_chars)


def _best_material(item: WatchItem) -> str:
    for value in [item.transcript_text, item.enriched_text, item.text, item.comments_summary]:
        text = clean_text(value)
        if text:
            return text
    return ""


def _material_name(item: WatchItem) -> str:
    if item.transcript_text:
        return "字幕/transcript"
    if item.platform == "we_mp_rss" and item.enriched_text:
        return "微信正文"
    if item.platform == "xiaoyuzhou" and item.enriched_text:
        return "小宇宙 shownotes"
    if item.enriched_text:
        return "正文材料"
    if item.text:
        return "简介"
    return ""


def _clean_material(value: str) -> str:
    text = clean_text(value)
    for pattern in NOISE_PATTERNS:
        text = re.sub(pattern, " ", text, flags=re.IGNORECASE)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _split_sentences(value: str) -> list[str]:
    chunks = re.split(r"(?<=[。！？!?])\s+|(?<=[。！？!?])", value)
    sentences = [clean_text(chunk) for chunk in chunks if len(clean_text(chunk)) >= 14]
    if len(sentences) <= 1 and len(value) > 140:
        sentences = [clean_text(value[index : index + 120]) for index in range(0, min(len(value), 520), 120)]
    return sentences


def _select_sentences(sentences: list[str], *, title: str, limit: int) -> list[str]:
    title_terms = _title_terms(title)
    scored: list[tuple[int, int, str]] = []
    for index, sentence in enumerate(sentences):
        score = 0
        for term in title_terms:
            if term and term in sentence:
                score += 3
        if re.search(r"\d", sentence):
            score += 1
        if re.search(r"(因为|所以|但是|核心|问题|变化|意味着|风险|机会|观点|结论|原因|影响)", sentence):
            score += 2
        if 24 <= len(sentence) <= 180:
            score += 1
        scored.append((score, -index, sentence))
    picked = sorted(scored, reverse=True)[:limit]
    ordered = sorted(picked, key=lambda row: -row[1])
    return [row[2] for row in ordered]


def _title_terms(title: str) -> list[str]:
    terms = re.findall(r"[\u4e00-\u9fff]{2,}|[A-Za-z][A-Za-z0-9_-]{2,}|\d{2,}", title)
    return [term for term in terms if len(term) >= 2][:12]


def _truncate(value: str, max_chars: int) -> str:
    text = clean_text(value)
    if len(text) <= max_chars:
        return text
    return text[: max_chars - 3].rstrip() + "..."
