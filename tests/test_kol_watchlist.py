#!/usr/bin/env python3
"""Tests for KOL watchlist briefing MVP behavior."""

from __future__ import annotations

from datetime import datetime, timezone
import io
import json
import os
from types import ModuleType, SimpleNamespace
from pathlib import Path
import sys
import tempfile
import unittest
import sqlite3
from contextlib import redirect_stdout
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.kol_watchlist import cli  # noqa: E402
from scripts.kol_watchlist.config import load_watchlist_config  # noqa: E402
from scripts.kol_watchlist.content_brief import build_content_brief  # noqa: E402
from scripts.kol_watchlist.deep_dive import deep_dive  # noqa: E402
from scripts.kol_watchlist.dedupe import dedupe_items  # noqa: E402
from scripts.kol_watchlist.enrichers.crawl4ai_fulltext import enrich_items_with_crawl4ai  # noqa: E402
from scripts.kol_watchlist.models import WatchAccount, WatchItem, WatchlistConfig, WatchlistReport  # noqa: E402
from scripts.kol_watchlist.providers.bilibili import BilibiliProvider  # noqa: E402
from scripts.kol_watchlist.providers.rss import RssProvider  # noqa: E402
from scripts.kol_watchlist.providers.we_mp_rss import WeMpRssProvider  # noqa: E402
from scripts.kol_watchlist.providers.xiaoyuzhou import XiaoyuzhouProvider  # noqa: E402
from scripts.kol_watchlist.providers.youtube import YouTubeProvider  # noqa: E402
from scripts.kol_watchlist.render import render_markdown  # noqa: E402
from scripts.kol_watchlist.scoring import score_items  # noqa: E402
from scripts.kol_watchlist.state import filter_unseen_items, load_state, mark_seen  # noqa: E402
from scripts.kol_watchlist.transcripts import parse_vtt  # noqa: E402


RSS_FIXTURE = """<?xml version="1.0" encoding="UTF-8" ?>
<rss version="2.0">
  <channel>
    <title>Example Feed</title>
    <item>
      <title>New AI agent workflow</title>
      <link>https://example.com/post?utm_source=test</link>
      <guid>post-1</guid>
      <pubDate>Thu, 11 Jun 2026 01:00:00 GMT</pubDate>
      <description>AI agents for daily research work.</description>
    </item>
    <item>
      <title>Old item</title>
      <link>https://example.com/old</link>
      <guid>post-old</guid>
      <pubDate>Mon, 01 Jun 2026 01:00:00 GMT</pubDate>
      <description>Too old.</description>
    </item>
  </channel>
</rss>
"""


YOUTUBE_FIXTURE = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns:yt="http://www.youtube.com/xml/schemas/2015"
      xmlns:media="http://search.yahoo.com/mrss/"
      xmlns="http://www.w3.org/2005/Atom">
  <title>Google Developers</title>
  <entry>
    <id>yt:video:abc123</id>
    <yt:videoId>abc123</yt:videoId>
    <yt:channelId>UC_x5XG1OV2P6uZZ5FSM9Ttw</yt:channelId>
    <title>AI developer update</title>
    <link rel="alternate" href="https://www.youtube.com/watch?v=abc123"/>
    <published>2026-06-11T02:00:00+00:00</published>
    <updated>2026-06-11T02:00:00+00:00</updated>
    <media:group>
      <media:description>Agents and developer tools.</media:description>
    </media:group>
  </entry>
</feed>
"""


XIAOYUZHOU_PODCAST_FIXTURE = """<!doctype html><html><body>
<script id="__NEXT_DATA__" type="application/json">{"props":{"pageProps":{"podcast":{"pid":"PODCAST_1","title":"听懂涨声","episodes":[{"eid":"EP_1","pid":"PODCAST_1","title":"SpaceX IPO deep dive","description":"AI and IPO discussion","duration":3484,"playCount":20827,"commentCount":36,"favoriteCount":12,"pubDate":"2026-06-11T02:00:00.000Z"}]}}}}</script>
</body></html>"""


XIAOYUZHOU_EPISODE_FIXTURE = """<!doctype html><html><body>
<script id="__NEXT_DATA__" type="application/json">{"props":{"pageProps":{"episode":{"eid":"EP_1","pid":"PODCAST_1","title":"SpaceX IPO deep dive","description":"Episode description","shownotes":"<p>重点一：SpaceX IPO。</p><p>重点二：AI 巨头上市。</p>","duration":3484,"playCount":20827,"commentCount":36,"favoriteCount":12,"pubDate":"2026-06-11T02:00:00.000Z","podcast":{"pid":"PODCAST_1","title":"听懂涨声"}},"comments":[{"text":"评论一"},{"text":"评论二"}]}}}</script>
</body></html>"""


class KolWatchlistTest(unittest.TestCase):
    def test_load_watchlist_config_from_yaml(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            path = Path(tmp_dir) / "watchlist.yaml"
            path.write_text(
                """
version: 1
timezone: Asia/Shanghai
default_lookback_hours: 24
defaults:
  fetch_limit: 3
accounts:
  - platform: rss
    feed_url: https://example.com/feed.xml
    display_name: Example
    priority: high
    topics: [ai]
""",
                encoding="utf-8",
            )
            config = load_watchlist_config(path)
        self.assertEqual(config.accounts[0].fetch_limit, 3)
        self.assertEqual(config.accounts[0].priority, "high")
        self.assertEqual(config.accounts[0].topics, ["ai"])

    def test_rss_provider_normalizes_recent_items(self) -> None:
        account = WatchAccount(
            platform="rss",
            display_name="Example",
            feed_url="https://example.com/feed.xml",
            priority="high",
            topics=["ai"],
            fetch_limit=10,
        )
        provider = RssProvider()
        with patch.object(provider, "request_text", return_value=RSS_FIXTURE):
            result = provider.fetch(account, lookback_hours=48)
        self.assertEqual(result.status, "ok")
        self.assertEqual(len(result.items), 1)
        self.assertEqual(result.items[0].title, "New AI agent workflow")
        self.assertEqual(result.items[0].canonical_url, "https://example.com/post")
        self.assertEqual(result.items[0].source_reliability, "public_rss")

    def test_youtube_provider_builds_feed_url_and_video_items(self) -> None:
        account = WatchAccount(
            platform="youtube",
            account_id="UC_x5XG1OV2P6uZZ5FSM9Ttw",
            display_name="Google Developers",
            priority="high",
            topics=["developer"],
            fetch_limit=5,
        )
        provider = YouTubeProvider()
        with patch.object(provider, "request_text", return_value=YOUTUBE_FIXTURE):
            result = provider.fetch(account, lookback_hours=48)
        self.assertEqual(len(result.items), 1)
        item = result.items[0]
        self.assertEqual(item.platform, "youtube")
        self.assertEqual(item.content_type, "video")
        self.assertEqual(item.content_id, "abc123")
        self.assertEqual(item.source_reliability, "official_rss")

    def test_bilibili_provider_normalizes_browser_video_items(self) -> None:
        account = WatchAccount(
            platform="bilibili",
            account_id="538596213",
            display_name="罗永浩的十字路口",
            priority="high",
            topics=["tech"],
            fetch_limit=5,
            source_mode="browser_api",
        )
        videos = [
            {
                "title": "【正片】王晶×罗永浩",
                "bvid": "BV19vEd6hEpn",
                "author": "罗永浩的十字路口",
                "description": "深度播客节目",
                "created": 1781150400,
                "play": 886960,
                "comment": 2414,
                "video_review": 16019,
            }
        ]
        items = BilibiliProvider()._items_from_vlist(account, videos, lookback_hours=24 * 30)
        self.assertEqual(len(items), 1)
        item = items[0]
        self.assertEqual(item.platform, "bilibili")
        self.assertEqual(item.content_type, "video")
        self.assertEqual(item.content_id, "BV19vEd6hEpn")
        self.assertEqual(item.source_reliability, "browser_api")
        self.assertEqual(item.metrics["play"], 886960)

    def test_dedupe_and_state_filter_seen_items(self) -> None:
        item = WatchItem(
            id="rss:1",
            platform="rss",
            account_id="feed",
            account_display_name="Feed",
            account_priority="medium",
            content_id="1",
            content_type="article",
            title="Same",
            url="https://example.com/a?utm_source=x",
            canonical_url="https://example.com/a",
            state_key="rss:feed",
        )
        duplicate = WatchItem(**{**item.to_dict(), "id": "rss:2"})
        deduped = dedupe_items([item, duplicate])
        self.assertEqual(len(deduped), 1)
        state = load_state(Path("missing-state.json"))
        mark_seen(deduped, state)
        self.assertEqual(filter_unseen_items(deduped, state), [])

    def test_scoring_prioritizes_high_priority_topic_match(self) -> None:
        config = WatchlistConfig(
            version=1,
            timezone="Asia/Shanghai",
            default_lookback_hours=24,
            defaults={},
            ranking={
                "account_priority_weight": 0.24,
                "topic_match_weight": 0.22,
                "recency_weight": 0.16,
                "engagement_weight": 0.14,
                "content_type_weight": 0.10,
                "enrichment_weight": 0.08,
                "reliability_weight": 0.06,
            },
            accounts=[],
        )
        high = WatchItem(
            id="1",
            platform="rss",
            account_id="a",
            account_display_name="A",
            account_priority="high",
            content_id="1",
            content_type="article",
            title="AI agent launch",
            text="developer tools",
            url="https://example.com/a",
            canonical_url="https://example.com/a",
            published_at="2026-06-11T01:00:00+00:00",
            topics_configured=["ai"],
            source_reliability="public_rss",
        )
        low = WatchItem(**{**high.to_dict(), "id": "2", "account_priority": "low", "title": "Random update"})
        ranked = score_items(
            [low, high],
            config,
            now=datetime(2026, 6, 11, 3, 0, tzinfo=timezone.utc),
        )
        self.assertEqual(ranked[0].id, "1")
        self.assertIn("matched topics: ai", ranked[0].importance_reasons)

    def test_render_markdown_includes_links_and_diagnostics(self) -> None:
        item = WatchItem(
            id="1",
            platform="rss",
            account_id="feed",
            account_display_name="Feed",
            account_priority="high",
            content_id="1",
            content_type="article",
            title="AI agent launch",
            text="summary",
            url="https://example.com/a",
            canonical_url="https://example.com/a",
            published_at="2026-06-11T01:00:00+00:00",
            importance_score=72.0,
            importance_reasons=["high-priority account"],
        )
        report = WatchlistReport(
            run_meta={"generated_at": "2026-06-11T10:00:00+08:00", "lookback_hours": 24, "account_count": 1},
            source_summaries=[{"platform": "rss", "account": "Feed", "status": "ok", "raw_count": 1}],
            items=[item],
        )
        markdown = render_markdown(report)
        self.assertIn("## 最值得先看", markdown)
        self.assertIn("[AI agent launch](https://example.com/a)", markdown)
        self.assertIn("## 抓取诊断", markdown)

    def test_content_brief_prefers_transcript_material(self) -> None:
        item = WatchItem(
            id="1",
            platform="youtube",
            account_id="channel",
            account_display_name="Channel",
            account_priority="high",
            content_id="video",
            content_type="video",
            title="乌克兰无人机奇袭莫斯科",
            text="RSS description",
            transcript_text="本期讨论乌克兰无人机如何绕过俄方防空体系。核心变化是低成本无人机开始影响纵深目标，莫斯科炼油厂成为案例。",
            url="https://youtube.com/watch?v=video",
            canonical_url="https://youtube.com/watch?v=video",
        )
        brief = build_content_brief(item)
        self.assertIn("已抓到字幕/transcript", brief)
        self.assertIn("无人机", brief)

    def test_parse_vtt_removes_timestamps_and_duplicate_caption_lines(self) -> None:
        text = parse_vtt(
            """WEBVTT

00:00:00.000 --> 00:00:02.000
大家好 今天我们谈乌克兰无人机

00:00:02.000 --> 00:00:03.000
大家好 今天我们谈乌克兰无人机

00:00:03.000 --> 00:00:05.000
它为什么能影响莫斯科炼油厂
"""
        )
        self.assertIn("乌克兰无人机", text)
        self.assertIn("莫斯科炼油厂", text)
        self.assertEqual(text.count("大家好"), 1)

    def test_report_json_omits_raw_private_fields(self) -> None:
        item = WatchItem(
            id="1",
            platform="we_mp_rss",
            account_id="mp",
            account_display_name="Account",
            account_priority="high",
            content_id="1",
            content_type="article",
            title="Private path should not leak",
            url="https://mp.weixin.qq.com/s/example",
            canonical_url="https://mp.weixin.qq.com/s/example",
            raw={"db_path": "C:/private/we_mp_rss.db", "cookie": "secret"},
        )
        report = WatchlistReport(run_meta={"config": "kol_watchlist.yaml"}, source_summaries=[], items=[item])
        payload = report.to_dict()
        serialized = json.dumps(payload, ensure_ascii=False)
        self.assertNotIn("raw", payload["items"][0])
        self.assertNotIn("C:/private/we_mp_rss.db", serialized)
        self.assertNotIn("secret", serialized)

    def test_cli_init_creates_config_and_force_backs_up(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            example = root / "example.yaml"
            config = root / "kol_watchlist.yaml"
            example.write_text(
                """
version: 1
accounts:
  - platform: rss
    feed_url: https://example.com/feed.xml
    display_name: Example
""",
                encoding="utf-8",
            )
            with redirect_stdout(io.StringIO()):
                cli.main(["init", "--config", str(config), "--example", str(example)])
            self.assertTrue(config.exists())
            config.write_text("version: 1\naccounts: []\n", encoding="utf-8")
            with redirect_stdout(io.StringIO()):
                cli.main(["init", "--config", str(config), "--example", str(example), "--force"])
            self.assertTrue(config.with_name(config.name + ".bak").exists())

    def test_cli_doctor_does_not_print_private_db_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db_path = root / "we_mp_rss.db"
            self._create_we_mp_rss_db(db_path)
            config = root / "kol_watchlist.yaml"
            config.write_text(
                f"""
version: 1
accounts:
  - platform: we_mp_rss
    display_name: Local WeChat
    db_path: {db_path.as_posix()}
    fetch_limit: 5
""",
                encoding="utf-8",
            )
            output = io.StringIO()
            with redirect_stdout(output):
                cli.main(["doctor", "--config", str(config), "--example", str(config)])
            self.assertIn("Local database file is accessible", output.getvalue())
            self.assertNotIn(db_path.as_posix(), output.getvalue())

    def test_cli_legacy_args_parse_as_run(self) -> None:
        args = cli.parse_args(["--config", "config/kol_watchlist.example.yaml", "--dry-run"])
        self.assertEqual(args.command, "run")
        self.assertTrue(args.dry_run)

    def test_deep_dive_xiaoyuzhou_episode_extracts_notes_and_comments(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config, _example = self._create_empty_watchlist_config(Path(tmp))
            with patch("scripts.kol_watchlist.deep_dive.request_text", return_value=XIAOYUZHOU_EPISODE_FIXTURE):
                report = deep_dive("https://www.xiaoyuzhoufm.com/episode/EP_1", config_path=config)
        self.assertEqual(report.platform, "xiaoyuzhou")
        self.assertIn("SpaceX IPO", report.title)
        self.assertIn("SpaceX IPO", report.fulltext)
        self.assertTrue(report.comments)

    def test_deep_dive_wechat_reads_local_fulltext_by_title(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db_path = root / "we_mp_rss.db"
            self._create_we_mp_rss_db(db_path)
            config = root / "kol_watchlist.yaml"
            config.write_text(
                f"""
version: 1
accounts:
  - platform: we_mp_rss
    display_name: Local WeChat
    db_path: {db_path.as_posix()}
    fetch_limit: 5
    enrichment_level: fulltext
""",
                encoding="utf-8",
            )
            report = deep_dive("OpenAI phone plans surface", config_path=config)
        self.assertEqual(report.platform, "we_mp_rss")
        self.assertEqual(report.account, "Example Account")
        self.assertIn("Full local article body", report.fulltext)

    def test_deep_dive_bilibili_reports_subtitle_limitations(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config, _example = self._create_empty_watchlist_config(Path(tmp))
            with patch("scripts.kol_watchlist.deep_dive.request_text", return_value="<html><title>Bili Video</title></html>"):
                report = deep_dive("https://www.bilibili.com/video/BV123", config_path=config, use_crawl4ai=False)
        self.assertEqual(report.platform, "bilibili")
        self.assertIn("Bilibili transcript/subtitle extraction is not implemented yet", " ".join(report.diagnostics))
        self.assertEqual(report.title, "Bili Video")

    def test_deep_dive_resolves_title_from_latest_report(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config, _example = self._create_empty_watchlist_config(root)
            latest = root / "report.json"
            latest.write_text(
                json.dumps(
                    {
                        "items": [
                            {
                                "title": "Bili Deep Dive Item",
                                "url": "https://www.bilibili.com/video/BV999",
                                "canonical_url": "https://www.bilibili.com/video/BV999",
                                "platform": "bilibili",
                                "account_display_name": "Bili Account",
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            with patch("scripts.kol_watchlist.deep_dive.request_text", return_value="<html><title>Bili Title</title></html>"):
                report = deep_dive("Bili Deep Dive", config_path=config, latest_report=latest, use_crawl4ai=False)
        self.assertEqual(report.url, "https://www.bilibili.com/video/BV999")
        self.assertEqual(report.platform, "bilibili")

    def test_crawl4ai_enricher_populates_fulltext_when_available(self) -> None:
        class FakeCrawler:
            async def __aenter__(self) -> "FakeCrawler":
                return self

            async def __aexit__(self, exc_type, exc, traceback) -> None:  # noqa: ANN001
                return None

            async def arun(self, url: str) -> object:
                return SimpleNamespace(markdown=SimpleNamespace(fit_markdown=f"Full markdown from {url}"))

        fake_module = ModuleType("crawl4ai")
        fake_module.AsyncWebCrawler = FakeCrawler  # type: ignore[attr-defined]
        original = sys.modules.get("crawl4ai")
        sys.modules["crawl4ai"] = fake_module
        try:
            item = WatchItem(
                id="rss:1",
                platform="rss",
                account_id="feed",
                account_display_name="Feed",
                account_priority="high",
                content_id="1",
                content_type="article",
                title="Article",
                url="https://example.com/article",
                canonical_url="https://example.com/article",
                enrichment_status="crawl4ai",
            )
            summary = enrich_items_with_crawl4ai([item], max_items=1)
        finally:
            if original is None:
                sys.modules.pop("crawl4ai", None)
            else:
                sys.modules["crawl4ai"] = original
        self.assertEqual(summary.attempted, 1)
        self.assertEqual(summary.enriched, 1)
        self.assertEqual(item.enrichment_status, "crawl4ai_fulltext")
        self.assertIn("Full markdown", item.enriched_text)

    def test_cli_add_rss_appends_source_and_backs_up(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config, example = self._create_empty_watchlist_config(Path(tmp))
            with redirect_stdout(io.StringIO()):
                cli.main(
                    [
                        "add-rss",
                        "https://example.com/feed.xml",
                        "--display-name",
                        "Example Feed",
                        "--priority",
                        "high",
                        "--topics",
                        "ai, markets",
                        "--config",
                        str(config),
                        "--example",
                        str(example),
                    ]
                )
            loaded = load_watchlist_config(config)
            self.assertEqual(len(loaded.accounts), 1)
            self.assertEqual(loaded.accounts[0].feed_url, "https://example.com/feed.xml")
            self.assertEqual(loaded.accounts[0].topics, ["ai", "markets"])
            self.assertTrue(config.with_name(config.name + ".bak").exists())

    def test_cli_add_rss_dedupes_same_feed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config, example = self._create_empty_watchlist_config(Path(tmp))
            command = [
                "add-rss",
                "https://example.com/feed.xml",
                "--display-name",
                "Example Feed",
                "--config",
                str(config),
                "--example",
                str(example),
            ]
            with redirect_stdout(io.StringIO()):
                cli.main(command)
                cli.main(command)
            loaded = load_watchlist_config(config)
            self.assertEqual(len(loaded.accounts), 1)

    def test_cli_add_youtube_parses_channel_url(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config, example = self._create_empty_watchlist_config(Path(tmp))
            with redirect_stdout(io.StringIO()):
                cli.main(
                    [
                        "add-youtube",
                        "https://www.youtube.com/channel/UC_x5XG1OV2P6uZZ5FSM9Ttw",
                        "--display-name",
                        "Google Developers",
                        "--config",
                        str(config),
                        "--example",
                        str(example),
                    ]
                )
            loaded = load_watchlist_config(config)
            self.assertEqual(loaded.accounts[0].platform, "youtube")
            self.assertEqual(loaded.accounts[0].account_id, "UC_x5XG1OV2P6uZZ5FSM9Ttw")

    def test_cli_add_xiaoyuzhou_episode_defaults_to_episode_notes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config, example = self._create_empty_watchlist_config(Path(tmp))
            with redirect_stdout(io.StringIO()):
                cli.main(
                    [
                        "add-xiaoyuzhou",
                        "https://www.xiaoyuzhoufm.com/episode/EP_1",
                        "--display-name",
                        "听懂涨声",
                        "--config",
                        str(config),
                        "--example",
                        str(example),
                    ]
                )
            loaded = load_watchlist_config(config)
            self.assertEqual(loaded.accounts[0].episode_url, "https://www.xiaoyuzhoufm.com/episode/EP_1")
            self.assertEqual(loaded.accounts[0].enrichment_level, "episode_notes")

    def test_we_mp_rss_provider_reads_local_sqlite_articles(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "we_mp_rss.db"
            self._create_we_mp_rss_db(db_path)
            account = WatchAccount(
                platform="we_mp_rss",
                display_name="WeChat Public Accounts",
                db_path=str(db_path),
                priority="high",
                topics=["openai"],
                fetch_limit=5,
                enrichment_level="fulltext",
                raw={"stale_after_hours": 24 * 60},
            )
            with patch.dict(os.environ, {}, clear=True):
                result = WeMpRssProvider().fetch(account, lookback_hours=24 * 30)
        self.assertEqual(result.status, "ok")
        self.assertEqual(len(result.items), 1)
        item = result.items[0]
        self.assertEqual(item.platform, "we_mp_rss")
        self.assertEqual(item.account_display_name, "Example Account")
        self.assertEqual(item.source_reliability, "local_database")
        self.assertEqual(item.enrichment_status, "fulltext")
        self.assertIn("Full local article body", item.enriched_text)

    def test_we_mp_rss_provider_filters_selected_accounts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "we_mp_rss.db"
            self._create_we_mp_rss_db(db_path)
            account = WatchAccount(
                platform="we_mp_rss",
                display_name="Selected",
                db_path=str(db_path),
                include_mp_names=["Other Account"],
                fetch_limit=5,
            )
            result = WeMpRssProvider().fetch(account, lookback_hours=24 * 30)
        self.assertEqual(result.items, [])

    def test_we_mp_rss_provider_warns_when_db_path_missing(self) -> None:
        account = WatchAccount(
            platform="we_mp_rss",
            display_name="WeChat Public Accounts",
            fetch_limit=5,
        )
        with patch.dict(os.environ, {}, clear=True):
            result = WeMpRssProvider().fetch(account, lookback_hours=24)
        self.assertEqual(result.status, "not_configured")
        self.assertIn("WE_MP_RSS_DB_PATH", " ".join(result.diagnostics))

    def test_we_mp_rss_provider_warns_when_archive_is_stale(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "we_mp_rss.db"
            self._create_we_mp_rss_db(db_path, published_at=datetime(2000, 1, 1, tzinfo=timezone.utc))
            account = WatchAccount(
                platform="we_mp_rss",
                display_name="WeChat Public Accounts",
                db_path=str(db_path),
                fetch_limit=5,
                raw={"stale_after_hours": 1},
            )
            result = WeMpRssProvider().fetch(account, lookback_hours=24)
        self.assertEqual(result.status, "stale")
        self.assertEqual(result.items, [])
        self.assertIn("login/session", " ".join(result.diagnostics))

    def test_xiaoyuzhou_provider_reads_podcast_page_and_episode_notes(self) -> None:
        account = WatchAccount(
            platform="xiaoyuzhou",
            display_name="听懂涨声",
            podcast_url="https://www.xiaoyuzhoufm.com/podcast/PODCAST_1",
            priority="high",
            topics=["IPO", "AI"],
            fetch_limit=5,
            enrichment_level="episode_notes",
        )
        provider = XiaoyuzhouProvider()

        def fake_request(url: str, *, timeout: int = 20) -> str:
            if "/episode/" in url:
                return XIAOYUZHOU_EPISODE_FIXTURE
            return XIAOYUZHOU_PODCAST_FIXTURE

        with patch.object(provider, "request_text", side_effect=fake_request):
            result = provider.fetch(account, lookback_hours=48)

        self.assertEqual(result.status, "ok")
        self.assertEqual(len(result.items), 1)
        item = result.items[0]
        self.assertEqual(item.platform, "xiaoyuzhou")
        self.assertEqual(item.account_display_name, "听懂涨声")
        self.assertEqual(item.content_type, "podcast_episode")
        self.assertEqual(item.enrichment_status, "episode_notes")
        self.assertIn("SpaceX IPO", item.enriched_text)
        self.assertIn("评论一", item.comments_summary)

    def test_xiaoyuzhou_provider_resolves_episode_url_to_podcast(self) -> None:
        account = WatchAccount(
            platform="xiaoyuzhou",
            display_name="听懂涨声",
            episode_url="https://www.xiaoyuzhoufm.com/episode/EP_1",
            fetch_limit=5,
        )
        provider = XiaoyuzhouProvider()
        seen_urls: list[str] = []

        def fake_request(url: str, *, timeout: int = 20) -> str:
            seen_urls.append(url)
            if "/episode/" in url:
                return XIAOYUZHOU_EPISODE_FIXTURE
            return XIAOYUZHOU_PODCAST_FIXTURE

        with patch.object(provider, "request_text", side_effect=fake_request):
            result = provider.fetch(account, lookback_hours=48)

        self.assertEqual(len(result.items), 1)
        self.assertIn("https://www.xiaoyuzhoufm.com/podcast/PODCAST_1", seen_urls)

    def _create_we_mp_rss_db(self, db_path: Path, published_at: datetime | None = None) -> None:
        published_at = published_at or datetime(2026, 6, 11, 1, 0, tzinfo=timezone.utc)
        connection = sqlite3.connect(db_path)
        try:
            connection.executescript(
                """
                CREATE TABLE feeds (
                    id TEXT PRIMARY KEY,
                    mp_name TEXT,
                    mp_cover TEXT,
                    mp_intro TEXT,
                    status INTEGER
                );
                CREATE TABLE articles (
                    id TEXT PRIMARY KEY,
                    mp_id TEXT,
                    title TEXT,
                    url TEXT,
                    description TEXT,
                    publish_time INTEGER,
                    status INTEGER,
                    has_content INTEGER,
                    content TEXT,
                    content_html TEXT
                );
                """
            )
            connection.execute(
                "INSERT INTO feeds (id, mp_name, status) VALUES (?, ?, ?)",
                ("MP_TEST", "Example Account", 1),
            )
            connection.execute(
                """
                INSERT INTO articles (
                    id, mp_id, title, url, description, publish_time,
                    status, has_content, content, content_html
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "ARTICLE_1",
                    "MP_TEST",
                    "OpenAI phone plans surface",
                    "https://mp.weixin.qq.com/s/example",
                    "A local WeChat article about OpenAI hardware.",
                    int(published_at.timestamp()),
                    1,
                    1,
                    "Full local article body mentioning OpenAI and phone.",
                    "<p>Full local article body mentioning OpenAI and phone.</p>",
                ),
            )
            connection.commit()
        finally:
            connection.close()

    def _create_empty_watchlist_config(self, root: Path) -> tuple[Path, Path]:
        example = root / "example.yaml"
        config = root / "kol_watchlist.yaml"
        text = "version: 1\ntimezone: Asia/Shanghai\naccounts: []\n"
        example.write_text(text, encoding="utf-8")
        config.write_text(text, encoding="utf-8")
        return config, example


if __name__ == "__main__":
    unittest.main()
