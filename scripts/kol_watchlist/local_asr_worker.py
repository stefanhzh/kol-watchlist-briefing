#!/usr/bin/env python3
"""Isolated local ASR worker.

Native ASR backends can crash the Python process on some Windows machines.
Running them in a worker keeps the daily report process alive and lets it
surface the failure as a diagnostic instead.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--backend", required=True, choices=["faster-whisper", "openai-whisper"])
    parser.add_argument("--input", required=True)
    args = parser.parse_args()

    path = Path(args.input)
    if args.backend == "faster-whisper":
        text = _transcribe_with_faster_whisper(path)
    else:
        text = _transcribe_with_openai_whisper(path)
    print(json.dumps({"text": text}, ensure_ascii=False))
    return 0


def _transcribe_with_faster_whisper(path: Path) -> str:
    from faster_whisper import WhisperModel

    model_name = os.environ.get("KOL_LOCAL_WHISPER_MODEL", "base")
    device = os.environ.get("KOL_LOCAL_WHISPER_DEVICE", "cpu")
    compute_type = os.environ.get("KOL_LOCAL_WHISPER_COMPUTE_TYPE", "int8")
    model = WhisperModel(model_name, device=device, compute_type=compute_type)
    segments, _info = model.transcribe(
        str(path),
        language=os.environ.get("KOL_LOCAL_WHISPER_LANGUAGE") or "zh",
        vad_filter=True,
        beam_size=int(os.environ.get("KOL_LOCAL_WHISPER_BEAM_SIZE") or "5"),
    )
    return " ".join(segment.text.strip() for segment in segments if segment.text.strip()).strip()


def _transcribe_with_openai_whisper(path: Path) -> str:
    import whisper

    model_name = os.environ.get("KOL_LOCAL_WHISPER_MODEL", "base")
    model = whisper.load_model(model_name)
    result = model.transcribe(
        str(path),
        language=os.environ.get("KOL_LOCAL_WHISPER_LANGUAGE") or "zh",
        fp16=False,
    )
    return str(result.get("text") or "").strip()


if __name__ == "__main__":
    raise SystemExit(main())
