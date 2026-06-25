#!/usr/bin/env python3
"""Markdown/HTML rendering for KOL watchlist reports."""

from __future__ import annotations

from collections import defaultdict
from html import escape
import json
from pathlib import Path
from typing import Any

from .models import WatchItem, WatchlistReport


def _md(value: object) -> str:
    return str(value or "").replace("|", "\\|").replace("\n", " ").strip()


def render_markdown(report: WatchlistReport) -> str:
    generated_at = report.run_meta.get("generated_at", "")
    lines = [
        f"# KOL Watchlist Briefing - {generated_at[:10]}",
        "",
        f"- Generated: `{generated_at}`",
        f"- Lookback: `{report.run_meta.get('lookback_hours')}h`",
        f"- Accounts: `{report.run_meta.get('account_count')}`",
        f"- Items: `{len(report.items)}`",
        "",
        "## 最值得先看",
        "",
    ]
    if not report.items:
        lines.append("本轮没有抓到新的关注账号更新。")
    for index, item in enumerate(report.items[:10], start=1):
        lines.extend(_render_item(index, item))

    by_platform: dict[str, list[WatchItem]] = defaultdict(list)
    by_account: dict[str, list[WatchItem]] = defaultdict(list)
    for item in report.items:
        by_platform[item.platform].append(item)
        by_account[item.account_display_name].append(item)

    lines.extend(["", "## 按平台", ""])
    for platform in sorted(by_platform):
        lines.extend([f"### {platform}", ""])
        for index, item in enumerate(by_platform[platform][:8], start=1):
            lines.extend(_render_item(index, item, compact=True))

    lines.extend(["", "## 按账号", ""])
    for account in sorted(by_account):
        lines.extend([f"### {account}", ""])
        for index, item in enumerate(by_account[account][:8], start=1):
            lines.extend(_render_item(index, item, compact=True))

    lines.extend(["", "## 抓取诊断", ""])
    for summary in report.source_summaries:
        note_parts = [str(summary.get("error") or "").strip()]
        note_parts.extend(str(item).strip() for item in (summary.get("diagnostics") or []) if str(item).strip())
        note = "; ".join(part for part in note_parts if part)
        lines.append(
            "- {platform} / {account}: {status}, {count} items{note}".format(
                platform=_md(summary.get("platform")),
                account=_md(summary.get("account")),
                status=_md(summary.get("status")),
                count=summary.get("raw_count", 0),
                note=f" - {_md(note)}" if note else "",
            )
        )
    return "\n".join(lines).rstrip() + "\n"


def _render_item(index: int, item: WatchItem, *, compact: bool = False) -> list[str]:
    title = _md(item.title) or "(untitled)"
    url = item.canonical_url or item.url
    reasons = "; ".join(item.importance_reasons[:3])
    meta = " | ".join(
        part
        for part in [
            item.account_display_name,
            item.platform,
            item.published_at,
            f"score {item.importance_score:.1f}",
        ]
        if part
    )
    lines = [f"{index}. [{title}]({url})", f"   - {meta}"]
    brief = item.content_brief or item.text
    if brief and not compact:
        lines.append(f"   - 内容提要: {_md(_truncate(brief, 420))}")
    material_status = _material_status(item)
    if material_status and not compact:
        lines.append(f"   - 材料: {_md(material_status)}")
    if reasons:
        lines.append(f"   - Why: {_md(reasons)}")
    lines.append("")
    return lines


def render_html(report: WatchlistReport) -> str:
    generated_at = str(report.run_meta.get("generated_at") or "")
    lookback = report.run_meta.get("lookback_hours", "")
    by_platform: dict[str, list[WatchItem]] = defaultdict(list)
    for item in report.items:
        by_platform[item.platform].append(item)

    top_items = "\n".join(_html_item(index, item) for index, item in enumerate(report.items[:12], start=1))
    if not top_items:
        top_items = '<div class="empty">本轮没有抓到新的关注账号更新。</div>'

    platform_sections = []
    for platform in sorted(by_platform):
        items = "\n".join(_html_item(index, item, compact=True) for index, item in enumerate(by_platform[platform][:8], start=1))
        platform_sections.append(
            f"""
            <section class="panel">
              <div class="panel-title">
                <span>{escape(platform)}</span>
                <span class="muted">{len(by_platform[platform])} items</span>
              </div>
              <div class="item-list">{items}</div>
            </section>
            """
        )

    diagnostics = "\n".join(_html_source_summary(summary) for summary in report.source_summaries)
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>KOL Watchlist Briefing</title>
  <style>
    :root {{
      color-scheme: light;
      --bg: #f6f7f9;
      --paper: #ffffff;
      --ink: #19202a;
      --muted: #667085;
      --line: #e3e7ee;
      --accent: #1769aa;
      --accent-soft: #e9f3fb;
      --ok: #16794c;
      --bad: #b42318;
      --warn: #9a6700;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      background: var(--bg);
      color: var(--ink);
      font-family: "Inter", "Segoe UI", "Noto Sans SC", "Microsoft YaHei", sans-serif;
      line-height: 1.55;
    }}
    a {{ color: inherit; text-decoration: none; }}
    a:hover {{ color: var(--accent); }}
    .page {{ max-width: 1180px; margin: 0 auto; padding: 32px 20px 56px; }}
    .hero {{
      background: var(--paper);
      border: 1px solid var(--line);
      border-radius: 8px;
      padding: 28px;
      margin-bottom: 18px;
    }}
    .kicker {{ color: var(--accent); font-size: 13px; font-weight: 700; text-transform: uppercase; }}
    h1 {{ margin: 6px 0 16px; font-size: 34px; line-height: 1.12; letter-spacing: 0; }}
    .stats {{ display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 10px; }}
    .stat {{ border: 1px solid var(--line); border-radius: 8px; padding: 12px 14px; background: #fbfcfe; }}
    .stat strong {{ display: block; font-size: 22px; line-height: 1.1; }}
    .stat span, .muted {{ color: var(--muted); font-size: 13px; }}
    .layout {{ display: grid; grid-template-columns: minmax(0, 1fr) 360px; gap: 18px; align-items: start; }}
    .panel {{
      background: var(--paper);
      border: 1px solid var(--line);
      border-radius: 8px;
      padding: 18px;
      margin-bottom: 18px;
    }}
    .panel-title {{ display: flex; align-items: baseline; justify-content: space-between; gap: 16px; margin-bottom: 12px; font-weight: 800; font-size: 18px; }}
    .item-list {{ display: grid; gap: 12px; }}
    .item {{
      border: 1px solid var(--line);
      border-radius: 8px;
      padding: 16px;
      background: #ffffff;
    }}
    .item-top {{ display: flex; gap: 12px; align-items: flex-start; }}
    .rank {{
      flex: 0 0 30px;
      height: 30px;
      display: grid;
      place-items: center;
      border-radius: 999px;
      background: var(--accent-soft);
      color: var(--accent);
      font-weight: 800;
      font-size: 13px;
    }}
    .item h2 {{ margin: 0; font-size: 17px; line-height: 1.38; letter-spacing: 0; }}
    .meta {{ margin-top: 6px; color: var(--muted); font-size: 12px; display: flex; flex-wrap: wrap; gap: 8px; }}
    .summary {{
      margin: 12px 0 0;
      color: #293647;
      font-size: 14px;
      white-space: pre-line;
      background: #fbfcfe;
      border-left: 3px solid var(--accent);
      padding: 10px 12px;
      border-radius: 0 6px 6px 0;
    }}
    .material {{ margin-top: 10px; color: var(--muted); font-size: 12px; display: flex; flex-wrap: wrap; gap: 8px; }}
    .material span {{ border: 1px solid var(--line); border-radius: 999px; padding: 3px 8px; background: #fff; }}
    .why {{ margin-top: 10px; color: var(--accent); font-size: 13px; }}
    .badge {{
      display: inline-flex;
      align-items: center;
      border-radius: 999px;
      padding: 3px 8px;
      background: #eef2f7;
      color: #344054;
      font-size: 12px;
      font-weight: 650;
    }}
    .source {{ display: grid; gap: 10px; }}
    .source-row {{ border: 1px solid var(--line); border-radius: 8px; padding: 10px 12px; background: #fff; }}
    .source-head {{ display: flex; justify-content: space-between; gap: 10px; align-items: center; font-size: 13px; }}
    .status-ok {{ color: var(--ok); background: #ecfdf3; }}
    .status-failed, .status-not_configured {{ color: var(--bad); background: #fef3f2; }}
    .status-skipped, .status-stale {{ color: var(--warn); background: #fffaeb; }}
    .note {{ margin-top: 6px; color: var(--muted); font-size: 12px; white-space: pre-line; }}
    .empty {{ color: var(--muted); border: 1px dashed var(--line); border-radius: 8px; padding: 18px; background: #fbfcfe; }}
    @media (max-width: 900px) {{
      .layout {{ grid-template-columns: 1fr; }}
      .stats {{ grid-template-columns: repeat(2, minmax(0, 1fr)); }}
      h1 {{ font-size: 28px; }}
    }}
  </style>
</head>
<body>
  <main class="page">
    <header class="hero">
      <div class="kicker">KOL Watchlist</div>
      <h1>关注账号更新日报</h1>
      <div class="stats">
        <div class="stat"><strong>{escape(str(len(report.items)))}</strong><span>本轮条目</span></div>
        <div class="stat"><strong>{escape(str(report.run_meta.get("account_count", "")))}</strong><span>监控账号</span></div>
        <div class="stat"><strong>{escape(str(lookback))}h</strong><span>回看窗口</span></div>
        <div class="stat"><strong>{escape(generated_at[:10])}</strong><span>{escape(generated_at[11:19])}</span></div>
      </div>
    </header>
    <div class="layout">
      <div>
        <section class="panel">
          <div class="panel-title"><span>最值得先看</span><span class="muted">按重要性排序</span></div>
          <div class="item-list">{top_items}</div>
        </section>
        {''.join(platform_sections)}
      </div>
      <aside class="panel">
        <div class="panel-title"><span>抓取状态</span><span class="muted">{len(report.source_summaries)} sources</span></div>
        <div class="source">{diagnostics}</div>
      </aside>
    </div>
  </main>
</body>
</html>
"""


def _html_item(index: int, item: WatchItem, *, compact: bool = False) -> str:
    url = item.canonical_url or item.url
    summary = _truncate(item.content_brief or item.transcript_text or item.enriched_text or item.text, 760)
    reasons = "; ".join(item.importance_reasons[:3])
    meta = [
        item.account_display_name,
        item.platform,
        item.published_at,
        f"score {item.importance_score:.1f}",
    ]
    meta_html = "".join(f"<span>{escape(str(part))}</span>" for part in meta if part)
    summary_html = "" if compact or not summary else f'<p class="summary">{escape(summary)}</p>'
    material = _material_status(item)
    material_html = "" if compact or not material else (
        '<div class="material">'
        f'<span>{escape(material)}</span>'
        f'<span>{escape(_source_label(item))}</span>'
        "</div>"
    )
    why_html = "" if not reasons else f'<div class="why">{escape(reasons)}</div>'
    return f"""
    <article class="item">
      <div class="item-top">
        <div class="rank">{index}</div>
        <div>
          <h2><a href="{escape(url)}" target="_blank" rel="noreferrer">{escape(item.title or "(untitled)")}</a></h2>
          <div class="meta">{meta_html}</div>
          {summary_html}
          {material_html}
          {why_html}
        </div>
      </div>
    </article>
    """


def _html_source_summary(summary: dict[str, Any]) -> str:
    status = str(summary.get("status") or "")
    status_class = "status-" + status.replace(" ", "_").lower()
    note_parts = [str(summary.get("error") or "").strip()]
    note_parts.extend(str(item).strip() for item in (summary.get("diagnostics") or []) if str(item).strip())
    note = "; ".join(part for part in note_parts if part)
    note_html = f'<div class="note">{escape(note)}</div>' if note else ""
    return f"""
    <div class="source-row">
      <div class="source-head">
        <span>{escape(str(summary.get("platform") or ""))} / {escape(str(summary.get("account") or ""))}</span>
        <span class="badge {escape(status_class)}">{escape(status)} / {escape(str(summary.get("raw_count", 0)))}</span>
      </div>
      {note_html}
    </div>
    """


def _truncate(value: str, limit: int) -> str:
    text = " ".join(str(value or "").split())
    if len(text) <= limit:
        return text
    return text[: limit - 3].rstrip() + "..."


def _material_status(item: WatchItem) -> str:
    if item.transcript_text:
        return f"已抓到 transcript，约 {len(item.transcript_text)} 字。"
    if item.enriched_text:
        return f"已抓到正文/节目说明，约 {len(item.enriched_text)} 字。"
    if item.text:
        return f"已抓到简介，约 {len(item.text)} 字。"
    return ""


def _source_label(item: WatchItem) -> str:
    labels = {
        "youtube": "公开视频/字幕源",
        "xiaoyuzhou": "播客节目页",
        "bilibili": "B站空间页",
        "we_mp_rss": "本地微信公众号库",
        "xiaohongshu": "小红书实验源",
    }
    return labels.get(item.platform, item.source_reliability or item.platform)


def render_content_manuscript(report: WatchlistReport) -> str:
    lines = [
        f"# KOL Watchlist 全文材料稿 - {str(report.run_meta.get('generated_at') or '')[:10]}",
        "",
        "说明：以下内容按可抓到的材料生成；有 transcript 的条目优先放 transcript，没有 transcript 的条目放正文、shownotes 或简介。",
        "",
    ]
    if not report.items:
        lines.append("本轮没有可整理的条目。")
        return "\n".join(lines).rstrip() + "\n"
    for index, item in enumerate(report.items, start=1):
        lines.extend(
            [
                f"## {index}. {item.title}",
                "",
                f"- 账号：{item.account_display_name}",
                f"- 平台：{item.platform}",
                f"- 链接：{item.canonical_url or item.url}",
                f"- 发布时间：{item.published_at or '-'}",
                f"- 材料状态：{_material_status(item) or '未抓到可用正文材料。'}",
                "",
                "### 内容提要",
                "",
                item.content_brief or "暂无内容提要。",
                "",
                "### 可读材料",
                "",
                _manuscript_material(item),
                "",
            ]
        )
    return "\n".join(lines).rstrip() + "\n"


def _manuscript_material(item: WatchItem) -> str:
    material = item.transcript_text or item.enriched_text or item.text or item.comments_summary
    if not material:
        return "无。"
    return str(material).strip()


def write_outputs(output_dir: Path, report: WatchlistReport, formats: set[str]) -> dict[str, str]:
    output_dir.mkdir(parents=True, exist_ok=True)
    written: dict[str, str] = {}
    if "json" in formats:
        path = output_dir / "report.json"
        path.write_text(json.dumps(report.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        written["json"] = str(path)
    if "md" in formats:
        path = output_dir / "report.md"
        path.write_text(render_markdown(report), encoding="utf-8")
        written["md"] = str(path)
    if "html" in formats:
        path = output_dir / "index.html"
        path.write_text(render_html(report), encoding="utf-8")
        written["html"] = str(path)
    summary_path = output_dir / "source_summary.json"
    summary_path.write_text(
        json.dumps(report.source_summaries, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    written["source_summary"] = str(summary_path)
    manuscript_path = output_dir / "content_manuscript.md"
    manuscript_path.write_text(render_content_manuscript(report), encoding="utf-8")
    written["content_manuscript"] = str(manuscript_path)
    return written
