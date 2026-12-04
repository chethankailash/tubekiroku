"""Parse user-supplied transcripts: SubRip (.srt), WebVTT (.vtt) and plain text (.txt)."""

from __future__ import annotations

import html
import re
from pathlib import Path
from typing import Literal

from tubekiroku.errors import TubeKirokuError
from tubekiroku.sources.base import Cue

FileFormat = Literal["srt", "vtt", "txt"]
EXTENSIONS: dict[str, FileFormat] = {".srt": "srt", ".vtt": "vtt", ".txt": "txt"}
MAX_BYTES = 10 * 1024 * 1024

_TS = r"(?:(\d+):)?(\d{1,2}):(\d{2})[,.](\d{1,3})"
_TIMING = re.compile(rf"^\s*{_TS}\s*-->\s*{_TS}")
_TAGS = re.compile(r"<[^>]*>|\{\\[^}]*\}")
_SENTENCE = re.compile(r"(?<=[.!?。！？])\s+")


def _ms(h: str | None, m: str, s: str, frac: str) -> int:
    return ((int(h or 0) * 60 + int(m)) * 60 + int(s)) * 1000 + int(frac.ljust(3, "0")[:3])


def _clean(lines: list[str]) -> str:
    return " ".join(html.unescape(_TAGS.sub("", " ".join(lines))).split())


def parse_timed(text: str) -> list[Cue]:
    """SRT and WebVTT share a shape: blocks separated by blank lines, each with an 'a --> b' timing line.

    Blocks without timing (WEBVTT header, NOTE, STYLE, REGION) are skipped. Rolling captions, where each
    cue repeats the previous line before adding new words, are reduced to the new words.
    """
    cues: list[Cue] = []
    previous = ""
    for block in re.split(r"\n\s*\n", text.replace("\r\n", "\n").replace("\r", "\n")):
        lines = block.strip("\n").split("\n")
        timing_at = next((i for i, line in enumerate(lines) if _TIMING.match(line)), None)
        if timing_at is None:
            continue
        m = _TIMING.match(lines[timing_at])
        start, end = _ms(*m.groups()[:4]), _ms(*m.groups()[4:])
        full = _clean(lines[timing_at + 1 :])
        if not full or previous.endswith(full):  # repeat of what was just shown
            continue
        body = full[len(previous) + 1 :] if previous and full.startswith(previous + " ") else full
        previous = full
        cues.append(Cue(start, end if end >= start else None, body))
    return cues


def parse_plain(text: str) -> list[Cue]:
    """One cue per line; long lines are split into sentences. No timing."""
    cues: list[Cue] = []
    for line in text.splitlines():
        line = " ".join(line.split())
        if not line:
            continue
        parts = _SENTENCE.split(line) if len(line) > 300 else [line]
        cues += [Cue(None, None, p) for p in parts if p]
    return cues


def detect_format(text: str, name: str | None = None) -> FileFormat:
    if name and (ext := Path(name).suffix.lower()) in EXTENSIONS:
        return EXTENSIONS[ext]
    head = text.lstrip("﻿ \n")
    if head.startswith("WEBVTT"):
        return "vtt"
    if any(_TIMING.match(line) for line in text.splitlines()[:50]):
        return "srt"
    return "txt"


def parse_transcript(text: str, fmt: FileFormat) -> list[Cue]:
    cues = parse_plain(text) if fmt == "txt" else parse_timed(text)
    if not cues:
        raise TubeKirokuError("invalid_input", f"No transcript text found in the {fmt.upper()} input.")
    return cues


def decode(data: bytes) -> str:
    """UTF-16 when it has a byte-order mark, else UTF-8, else Windows-1252 (old subtitle files)."""
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")


def read_inbox_file(inbox: Path, name: str) -> tuple[str, str]:
    """Read a transcript file from the inbox folder only. Returns (text, file name).

    The assistant chooses the path, and text it reads can contain instructions: never let it read
    arbitrary files (keys, configs) into the library, where get_transcript would hand them back.
    """
    inbox = inbox.resolve()
    candidate = Path(name)
    path = (candidate if candidate.is_absolute() else inbox / candidate).resolve()
    if not path.is_relative_to(inbox):
        raise TubeKirokuError(
            "invalid_input", f"Only files inside the import folder can be read. Put the file in {inbox} first."
        )
    if path.suffix.lower() not in EXTENSIONS:
        raise TubeKirokuError("invalid_input", "Only .srt, .vtt and .txt files can be imported.")
    if not path.is_file():
        raise TubeKirokuError("not_found", f"No file named {path.name!r} in {inbox}.")
    if path.stat().st_size > MAX_BYTES:
        raise TubeKirokuError("invalid_input", f"File is larger than {MAX_BYTES // (1024 * 1024)} MB.")
    return decode(path.read_bytes()), path.name
