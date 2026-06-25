#!/usr/bin/env python3
"""Best-effort transcript enrichment for KOL watchlist items."""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from urllib.request import Request, urlopen
from typing import Iterable

from .models import WatchItem
from .utils import clean_text, request_text


YOUTUBE_LANG_ATTEMPTS = [
    "zh-Hans-zh-Hans,zh-Hant-zh-Hans,zh-Hans,zh-CN,zh",
    "zh.*,zh-Hans.*,zh-Hant.*",
    "en.*,en",
]


@dataclass
class TranscriptSummary:
    attempted: int = 0
    enriched: int = 0
    skipped: int = 0
    diagnostics: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def to_diagnostics(self) -> list[str]:
        diagnostics: list[str] = []
        if self.attempted:
            diagnostics.append(f"Transcript enrichment attempted for {self.attempted} item(s), enriched {self.enriched}.")
        if self.skipped:
            diagnostics.append(f"Transcript enrichment skipped {self.skipped} item(s).")
        diagnostics.extend(self.diagnostics[:8])
        diagnostics.extend(self.errors[:5])
        return diagnostics


def enrich_items_with_transcripts(
    items: Iterable[WatchItem],
    *,
    output_dir: Path,
    max_items: int = 3,
) -> TranscriptSummary:
    """Attach public captions/transcripts when a supported platform exposes them.

    YouTube public subtitles are preferred. For podcasts/videos without public
    captions, the workflow can fall back to ASR when local prerequisites exist.
    """

    summary = TranscriptSummary()
    output_dir.mkdir(parents=True, exist_ok=True)
    enriched_count = 0
    asr_ready, asr_messages = _asr_readiness()
    if not asr_ready:
        summary.diagnostics.extend(asr_messages)
    for item in items:
        if item.transcript_text:
            continue
        if enriched_count >= max_items:
            summary.skipped += 1
            continue
        transcript = ""
        if item.platform == "youtube":
            summary.attempted += 1
            try:
                transcript = fetch_youtube_transcript(item.url or item.canonical_url, output_dir=output_dir, video_id=item.content_id)
            except Exception as exc:  # noqa: BLE001
                summary.errors.append(f"{item.account_display_name or item.platform}: public captions failed: {exc.__class__.__name__}: {exc}")
        elif item.platform == "xiaoyuzhou" and item.content_type == "podcast_episode":
            if not asr_ready:
                summary.skipped += 1
                continue
            summary.attempted += 1
            try:
                transcript = fetch_xiaoyuzhou_asr_transcript(item, output_dir=output_dir)
            except Exception as exc:  # noqa: BLE001
                summary.errors.append(f"{item.account_display_name or item.platform}: Xiaoyuzhou ASR failed: {exc.__class__.__name__}: {exc}")
        elif item.platform == "bilibili" and item.content_type == "video":
            if not asr_ready:
                summary.skipped += 1
                continue
            summary.attempted += 1
            try:
                transcript = fetch_bilibili_asr_transcript(item, output_dir=output_dir)
            except Exception as exc:  # noqa: BLE001
                summary.errors.append(f"{item.account_display_name or item.platform}: Bilibili ASR failed: {exc.__class__.__name__}: {exc}")
        elif item.content_type in {"video", "podcast_episode"}:
            summary.skipped += 1
            continue
        if transcript:
            item.transcript_text = transcript
            item.enrichment_status = "transcript"
            summary.enriched += 1
            enriched_count += 1
        elif item.content_type in {"video", "podcast_episode"}:
            summary.skipped += 1
    return summary


def transcript_environment_diagnostics() -> list[str]:
    """Human-readable readiness checks for transcript depth."""

    yt_dlp = _yt_dlp_executable()
    ffmpeg = _ffmpeg_executable()
    local_backend = _local_asr_backend()
    openai_ready = bool(os.environ.get("OPENAI_API_KEY"))
    diagnostics = [
        f"YouTube public captions: {'ready' if yt_dlp else 'missing yt-dlp'}",
        f"Free local ASR: {'ready via ' + local_backend if local_backend else 'missing faster-whisper or openai-whisper'}",
        f"OpenAI ASR: {'ready' if openai_ready else 'not configured'}",
        f"Audio/video preprocessing: {'ready' if ffmpeg else 'missing ffmpeg; local ASR may still read m4a/mp3 directly'}",
    ]
    if not local_backend and not openai_ready:
        diagnostics.append("Xiaoyuzhou/Bilibili full transcripts need either free local Whisper or OPENAI_API_KEY; otherwise the report falls back to shownotes/description.")
    return diagnostics


def fetch_youtube_transcript(url: str, *, output_dir: Path, video_id: str = "") -> str:
    if not url:
        return ""
    executable = _yt_dlp_executable()
    if executable is None:
        raise RuntimeError("yt-dlp is not installed or not on PATH.")

    safe_id = re.sub(r"[^A-Za-z0-9_-]+", "_", video_id or "youtube").strip("_") or "youtube"
    item_dir = output_dir / f"youtube_{safe_id}"
    item_dir.mkdir(parents=True, exist_ok=True)

    before = {path.resolve() for path in item_dir.glob("*.vtt")}
    last_error = ""
    for languages in YOUTUBE_LANG_ATTEMPTS:
        command = [
            executable,
            "--skip-download",
            "--write-subs",
            "--write-auto-subs",
            "--sub-format",
            "vtt",
            "--sub-langs",
            languages,
            "--output",
            str(item_dir / "%(id)s.%(ext)s"),
            url,
        ]
        completed = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=90)
        if completed.returncode != 0:
            last_error = clean_text(completed.stderr or completed.stdout)
        candidates = sorted(path for path in item_dir.glob("*.vtt") if path.resolve() not in before or path.stat().st_size > 0)
        for path in candidates:
            text = parse_vtt(path.read_text(encoding="utf-8", errors="replace"))
            if text:
                transcript_path = item_dir / "transcript.txt"
                transcript_path.write_text(text, encoding="utf-8")
                return text
    if last_error:
        raise RuntimeError(_short_error(last_error))
    return ""


def fetch_xiaoyuzhou_asr_transcript(item: WatchItem, *, output_dir: Path) -> str:
    item_dir = _item_output_dir(output_dir, "xiaoyuzhou", item.content_id)
    html = request_text(item.url or item.canonical_url, timeout=25)
    audio_url = _xiaoyuzhou_audio_url(html)
    if not audio_url:
        raise RuntimeError("No public Xiaoyuzhou audio URL was found on the episode page.")
    media_path = _download_media(audio_url, item_dir / _filename_from_url(audio_url, default_name="episode.m4a"))
    return _transcribe_media(media_path, item_dir)


def fetch_bilibili_asr_transcript(item: WatchItem, *, output_dir: Path) -> str:
    executable = _yt_dlp_executable()
    if executable is None:
        raise RuntimeError("yt-dlp is not installed or not on PATH.")
    item_dir = _item_output_dir(output_dir, "bilibili", item.content_id)
    before = {path.resolve() for path in item_dir.iterdir()} if item_dir.exists() else set()
    command = [
        executable,
        "--no-playlist",
        "--format",
        "bestaudio/best",
        "--output",
        str(item_dir / "%(id)s.%(ext)s"),
        item.url or item.canonical_url,
    ]
    cookies_from_browser = os.environ.get("KOL_YTDLP_COOKIES_FROM_BROWSER", "").strip()
    if cookies_from_browser:
        command[1:1] = ["--cookies-from-browser", cookies_from_browser]
    completed = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180)
    if completed.returncode != 0:
        raise RuntimeError(_short_error(completed.stderr or completed.stdout))
    candidates = sorted(
        path for path in item_dir.iterdir() if path.is_file() and path.resolve() not in before and path.name != "transcript.txt"
    )
    if not candidates:
        raise RuntimeError("yt-dlp did not produce a media file.")
    return _transcribe_media(candidates[-1], item_dir)


def parse_vtt(vtt_text: str) -> str:
    lines: list[str] = []
    last_line = ""
    for raw_line in vtt_text.splitlines():
        line = raw_line.strip()
        if not line or line == "WEBVTT" or line.startswith("Kind:") or line.startswith("Language:"):
            continue
        if "-->" in line:
            continue
        if re.fullmatch(r"\d+", line):
            continue
        line = re.sub(r"<[^>]+>", "", line)
        line = re.sub(r"\{\\an\d+\}", "", line)
        line = clean_text(line)
        if not line or line == last_line:
            continue
        lines.append(line)
        last_line = line
    return clean_text(" ".join(_dedupe_rolling_caption_lines(lines)))


def _xiaoyuzhou_audio_url(html: str) -> str:
    match = re.search(r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', html)
    if not match:
        return ""
    try:
        payload = json.loads(match.group(1))
    except json.JSONDecodeError:
        return ""
    episode = payload.get("props", {}).get("pageProps", {}).get("episode") or {}
    candidates = [
        (((episode.get("media") or {}).get("source") or {}).get("url")),
        ((episode.get("enclosure") or {}).get("url")),
        episode.get("audioUrl"),
    ]
    for value in candidates:
        text = clean_text(str(value or ""))
        if text.startswith("http"):
            return text
    return ""


def _transcribe_media(media_path: Path, item_dir: Path) -> str:
    if _prefer_local_asr():
        transcript = _transcribe_media_local(media_path)
        transcript = clean_text(transcript)
        if transcript:
            (item_dir / "transcript.txt").write_text(transcript, encoding="utf-8")
        return transcript

    chunks = _prepare_audio_chunks(media_path, item_dir)
    transcript_parts: list[str] = []
    for index, chunk in enumerate(chunks, start=1):
        text = _transcribe_audio_chunk(chunk)
        if text:
            transcript_parts.append(f"[part {index}] {text}" if len(chunks) > 1 else text)
    transcript = clean_text("\n\n".join(transcript_parts))
    if transcript:
        (item_dir / "transcript.txt").write_text(transcript, encoding="utf-8")
    return transcript


def _prepare_audio_chunks(media_path: Path, item_dir: Path) -> list[Path]:
    max_bytes = _max_asr_file_bytes()
    if media_path.stat().st_size <= max_bytes:
        return [media_path]

    ffmpeg = _ffmpeg_executable()
    if not ffmpeg:
        raise RuntimeError(
            f"Media file is {_file_size_mb(media_path):.1f} MB; install ffmpeg so it can be compressed/split for ASR."
        )

    compressed = item_dir / "asr_audio.mp3"
    _run_ffmpeg(
        [
            ffmpeg,
            "-y",
            "-i",
            str(media_path),
            "-vn",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-b:a",
            "32k",
            str(compressed),
        ],
        timeout=600,
    )
    if compressed.stat().st_size <= max_bytes:
        return [compressed]

    chunks_dir = item_dir / "asr_chunks"
    chunks_dir.mkdir(parents=True, exist_ok=True)
    for existing in chunks_dir.glob("chunk_*.mp3"):
        existing.unlink()
    segment_seconds = int(os.environ.get("KOL_ASR_SEGMENT_SECONDS") or "900")
    _run_ffmpeg(
        [
            ffmpeg,
            "-y",
            "-i",
            str(compressed),
            "-f",
            "segment",
            "-segment_time",
            str(max(60, segment_seconds)),
            "-c",
            "copy",
            str(chunks_dir / "chunk_%03d.mp3"),
        ],
        timeout=600,
    )
    chunks = sorted(chunks_dir.glob("chunk_*.mp3"))
    if not chunks:
        raise RuntimeError("ffmpeg did not produce ASR chunks.")
    return chunks


def _transcribe_audio_chunk(path: Path) -> str:
    if not os.environ.get("OPENAI_API_KEY"):
        raise RuntimeError("OPENAI_API_KEY is not set.")
    try:
        from openai import OpenAI
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError("openai package is not installed.") from exc
    client = OpenAI()
    model = os.environ.get("OPENAI_TRANSCRIBE_MODEL", "gpt-4o-mini-transcribe")
    with path.open("rb") as audio_file:
        response = client.audio.transcriptions.create(
            model=model,
            file=audio_file,
            response_format="text",
        )
    return clean_text(str(response or ""))


def _transcribe_media_local(path: Path) -> str:
    backend = _local_asr_backend()
    if backend == "faster-whisper":
        return _transcribe_with_faster_whisper(path)
    if backend == "openai-whisper":
        return _transcribe_with_openai_whisper(path)
    raise RuntimeError("Free local ASR is not installed. Install faster-whisper or openai-whisper.")


def _transcribe_with_faster_whisper(path: Path) -> str:
    return _run_local_asr_worker("faster-whisper", path)


def _transcribe_with_openai_whisper(path: Path) -> str:
    return _run_local_asr_worker("openai-whisper", path)


def _run_local_asr_worker(backend: str, path: Path) -> str:
    timeout = int(os.environ.get("KOL_LOCAL_ASR_TIMEOUT_SECONDS") or "1800")
    command = [
        sys.executable,
        "-X",
        "utf8",
        "-m",
        "scripts.kol_watchlist.local_asr_worker",
        "--backend",
        backend,
        "--input",
        str(path),
    ]
    completed = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
    if completed.returncode != 0:
        detail = _short_error(completed.stderr or completed.stdout or f"worker exited with code {completed.returncode}")
        raise RuntimeError(f"local ASR worker failed: {detail}")
    try:
        payload = json.loads(completed.stdout.strip() or "{}")
    except json.JSONDecodeError as exc:
        raise RuntimeError("local ASR worker returned invalid output.") from exc
    return clean_text(str(payload.get("text") or ""))


def _download_media(url: str, destination: Path) -> Path:
    destination.parent.mkdir(parents=True, exist_ok=True)
    max_download_bytes = int(float(os.environ.get("KOL_ASR_MAX_DOWNLOAD_MB") or "250") * 1024 * 1024)
    request = Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urlopen(request, timeout=180) as response:
        expected = int(response.headers.get("Content-Length") or "0")
        if expected and expected > max_download_bytes:
            raise RuntimeError(f"Media file is too large for daily ASR download: {expected / 1024 / 1024:.1f} MB.")
        total = 0
        with destination.open("wb") as handle:
            while True:
                chunk = response.read(1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_download_bytes:
                    raise RuntimeError(f"Media file exceeded ASR download limit: {max_download_bytes / 1024 / 1024:.0f} MB.")
                handle.write(chunk)
    return destination


def _item_output_dir(output_dir: Path, platform: str, content_id: str) -> Path:
    safe_id = re.sub(r"[^A-Za-z0-9_-]+", "_", content_id or platform).strip("_") or platform
    item_dir = output_dir / f"{platform}_{safe_id}"
    item_dir.mkdir(parents=True, exist_ok=True)
    return item_dir


def _filename_from_url(url: str, *, default_name: str) -> str:
    match = re.search(r"/([^/?#]+)(?:[?#].*)?$", url)
    if not match:
        return default_name
    filename = re.sub(r"[^A-Za-z0-9._-]+", "_", match.group(1)).strip("._")
    return filename or default_name


def _asr_readiness() -> tuple[bool, list[str]]:
    if _prefer_local_asr():
        return True, []
    missing: list[str] = []
    if not _local_asr_backend():
        missing.append("missing free local Whisper")
    if not os.environ.get("OPENAI_API_KEY"):
        missing.append("missing OPENAI_API_KEY")
    if os.environ.get("OPENAI_API_KEY") and not _ffmpeg_executable():
        missing.append("missing ffmpeg for OpenAI-sized chunking")
    if missing:
        return False, ["ASR transcript fallback is unavailable: " + ", ".join(missing) + "."]
    return True, []


def _prefer_local_asr() -> bool:
    backend = os.environ.get("KOL_ASR_BACKEND", "auto").strip().lower()
    if backend in {"local", "whisper", "faster-whisper", "faster_whisper"}:
        return bool(_local_asr_backend())
    if backend == "openai":
        return False
    return bool(_local_asr_backend())


def _local_asr_backend() -> str:
    try:
        import faster_whisper  # noqa: F401
    except Exception:
        pass
    else:
        return "faster-whisper"
    try:
        import whisper  # noqa: F401
    except Exception:
        return ""
    return "openai-whisper"


def _max_asr_file_bytes() -> int:
    return int(float(os.environ.get("KOL_ASR_MAX_FILE_MB") or "24") * 1024 * 1024)


def _file_size_mb(path: Path) -> float:
    return path.stat().st_size / 1024 / 1024


def _run_ffmpeg(command: list[str], *, timeout: int) -> None:
    completed = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
    if completed.returncode != 0:
        raise RuntimeError(_short_error(completed.stderr or completed.stdout))


def _dedupe_rolling_caption_lines(lines: list[str]) -> list[str]:
    output: list[str] = []
    seen_recent: list[str] = []
    for line in lines:
        if line in seen_recent:
            continue
        output.append(line)
        seen_recent.append(line)
        if len(seen_recent) > 8:
            seen_recent.pop(0)
    return output


def _yt_dlp_executable() -> str | None:
    direct = shutil.which("yt-dlp") or shutil.which("yt-dlp.exe")
    if direct:
        return direct
    scripts_dir = Path(sys.executable).resolve().parent.parent / "Scripts"
    candidate = scripts_dir / "yt-dlp.exe"
    if candidate.exists():
        return str(candidate)
    return None


def _ffmpeg_executable() -> str | None:
    return shutil.which("ffmpeg") or shutil.which("ffmpeg.exe")


def _short_error(value: str, limit: int = 260) -> str:
    text = clean_text(value)
    if len(text) <= limit:
        return text
    return text[: limit - 3].rstrip() + "..."
