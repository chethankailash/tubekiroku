import os

import pytest

from tubekiroku.errors import TubeKirokuError
from tubekiroku.sources.files import decode, detect_format, parse_transcript, read_inbox_file

SRT = """1
00:00:01,000 --> 00:00:03,500
<i>Hello</i> and welcome

2
00:00:03,600 --> 00:00:06,000
{\\an8}to the C++ &amp; Rust
deep dive

3
01:02:03,004 --> 01:02:05,000
the end
"""

VTT = """WEBVTT
Kind: captions
Language: en

NOTE this is a comment
with two lines

STYLE
::cue { color: lime }

intro
00:01.000 --> 00:03.000 align:start position:0%
<v Speaker>First line</v>

00:03.000 --> 00:04.5
Second line
"""

# YouTube auto-caption VTT: each cue repeats the previous line, plus 10 ms "transition" duplicates.
ROLLING = """WEBVTT

00:00:00.000 --> 00:00:02.000
we<00:00:00.500><c> are</c><00:00:01.000><c> rolling</c>

00:00:02.000 --> 00:00:02.010
we are rolling

00:00:02.010 --> 00:00:04.000
we are rolling
and<00:00:02.500><c> adding</c><00:00:03.000><c> words</c>

00:00:04.000 --> 00:00:04.010
and adding words
"""


def test_srt():
    cues = parse_transcript(SRT, "srt")
    assert [(c.start_ms, c.end_ms, c.text) for c in cues] == [
        (1000, 3500, "Hello and welcome"),
        (3600, 6000, "to the C++ & Rust deep dive"),
        (3723004, 3725000, "the end"),
    ]


def test_vtt_skips_header_notes_and_styles():
    cues = parse_transcript(VTT, "vtt")
    assert [(c.start_ms, c.end_ms, c.text) for c in cues] == [(1000, 3000, "First line"), (3000, 4500, "Second line")]


def test_youtube_rolling_vtt_is_deduplicated():
    assert [c.text for c in parse_transcript(ROLLING, "vtt")] == ["we are rolling", "and adding words"]


def test_windows_line_endings():
    assert len(parse_transcript(SRT.replace("\n", "\r\n"), "srt")) == 3


def test_plain_text_is_untimed_and_splits_long_lines():
    text = "Short line one.\n\n  Second   line  \n" + "A sentence that keeps going. " * 15
    cues = parse_transcript(text, "txt")
    assert cues[0].text == "Short line one." and cues[1].text == "Second line"
    assert len(cues) == 17 and all(c.start_ms is None for c in cues)


@pytest.mark.parametrize(
    ("text", "name", "expected"),
    [
        (SRT, None, "srt"),
        (VTT, None, "vtt"),
        ("﻿WEBVTT\n", None, "vtt"),
        ("just words", None, "txt"),
        (SRT, "notes.txt", "txt"),
        ("x", "a.VTT", "vtt"),
    ],
)
def test_detect_format(text, name, expected):
    assert detect_format(text, name) == expected


def test_empty_input_is_rejected():
    with pytest.raises(TubeKirokuError):
        parse_transcript("WEBVTT\n\nNOTE nothing here\n", "vtt")


def test_decode():
    assert decode("héllo".encode("utf-8-sig")) == "héllo"
    assert decode("héllo".encode("utf-16")) == "héllo"
    assert decode("héllo".encode("cp1252")) == "héllo"


def test_inbox_reads_only_inside_folder(tmp_path):
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    (inbox / "talk.srt").write_text(SRT)
    (tmp_path / "secret.txt").write_text("private key")
    (inbox / "link.txt").symlink_to(tmp_path / "secret.txt")
    (inbox / "config.json").write_text("{}")

    text, name = read_inbox_file(inbox, "talk.srt")
    assert name == "talk.srt" and "welcome" in text
    assert read_inbox_file(inbox, str(inbox / "talk.srt"))[1] == "talk.srt"
    for bad in ["../secret.txt", str(tmp_path / "secret.txt"), "link.txt", "/etc/passwd"]:
        with pytest.raises(TubeKirokuError) as exc:
            read_inbox_file(inbox, bad)
        assert "import folder" in exc.value.message
    with pytest.raises(TubeKirokuError, match="srt, .vtt and .txt"):
        read_inbox_file(inbox, "config.json")
    with pytest.raises(TubeKirokuError) as exc:
        read_inbox_file(inbox, "missing.vtt")
    assert exc.value.code == "not_found"


def test_inbox_size_limit(tmp_path, monkeypatch):
    import tubekiroku.sources.files as files

    monkeypatch.setattr(files, "MAX_BYTES", 10)
    (tmp_path / "big.txt").write_bytes(os.urandom(11))
    with pytest.raises(TubeKirokuError, match="larger than"):
        read_inbox_file(tmp_path, "big.txt")
