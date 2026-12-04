import pytest
from conftest import VIDEO, make_cues

from tubekiroku.errors import TubeKirokuError
from tubekiroku.library import Library, render_text
from tubekiroku.models import Segment


def read_all(library, **kwargs):
    pages = [library.get_transcript(VIDEO, fmt="segments", **kwargs)]
    while pages[-1].next_cursor:
        pages.append(library.get_transcript(cursor=pages[-1].next_cursor))
    return pages


def test_first_fetch_saves_and_second_read_uses_cache(library, source):
    page = library.get_transcript(f"https://youtu.be/{VIDEO}?si=x", fmt="segments")
    assert page.title == "Deploying a sample service"
    assert page.total_segments == 50 and len(page.segments) == 50
    assert page.end_of_transcript and page.next_cursor is None
    assert page.segments[17].id == "s17"
    assert page.segments[17].url == f"https://www.youtube.com/watch?v={VIDEO}&t=68s"
    library.get_transcript(VIDEO)
    assert source.fetch_calls == 1


def test_pagination_reconstructs_exact_text(library):
    pages = read_all(library, max_segments=7)
    assert [p.offset for p in pages] == [0, 7, 14, 21, 28, 35, 42, 49]
    texts = [s.text for p in pages for s in p.segments]
    assert texts == [f"line {i}" for i in range(50)]
    assert pages[-1].end_of_transcript and pages[-1].next_cursor is None
    assert not any(p.end_of_transcript for p in pages[:-1])


def test_char_budget_splits_pages_but_never_returns_empty(library):
    page = library.get_transcript(VIDEO, fmt="segments", max_chars=1)
    assert len(page.segments) == 1 and page.next_cursor


def test_cursor_keeps_format(library):
    first = library.get_transcript(VIDEO, fmt="text", max_segments=10)
    second = library.get_transcript(cursor=first.next_cursor)
    assert second.text is not None and second.segments is None
    assert second.text.startswith("[00:40] line 10")


def test_refresh_with_same_content_reuses_version(library):
    v1 = library.get_transcript(VIDEO).version
    v2 = library.get_transcript(VIDEO, refresh=True).version
    assert v1 == v2


def test_changed_captions_create_new_version_and_old_cursor_still_works(library, source):
    first = library.get_transcript(VIDEO, fmt="segments", max_segments=10)
    source.add(VIDEO, make_cues(30, prefix="edited"))
    new = library.get_transcript(VIDEO, refresh=True, fmt="segments")
    assert new.version != first.version and new.total_segments == 30
    cont = library.get_transcript(cursor=first.next_cursor)
    assert cont.version == first.version and cont.segments[0].text == "line 10"
    info = library.get_video_info(VIDEO)
    assert [t.is_current for t in info.saved_tracks] == [True, False]


def test_empty_track_is_an_error_not_an_empty_transcript(library, source):
    source.add("EMPTYVIDEO1", [])
    with pytest.raises(TubeKirokuError) as exc:
        library.get_transcript("EMPTYVIDEO1")
    assert exc.value.code == "empty_track" and exc.value.retryable
    assert library.get_video_info(VIDEO).saved_tracks == []


@pytest.mark.parametrize("cursor", ["garbage!!", "eyJ2IjogOTk5LCAibyI6IDAsICJmIjogInRleHQifQ"])
def test_bad_cursor(library, cursor):
    with pytest.raises(TubeKirokuError) as exc:
        library.get_transcript(cursor=cursor)
    assert exc.value.code == "cursor_invalid"


def test_segment_window_includes_context(library):
    version = library.get_transcript(VIDEO).version
    window = library.get_segment(version=version, start_ms=40_000, end_ms=44_000, context_ms=4_000)
    assert [s.id for s in window.segments] == ["s9", "s10", "s11", "s12"]
    assert window.start_ms == 36_000 and not window.truncated


def test_segment_by_video_fetches_on_demand(library):
    window = library.get_segment(video=VIDEO, start_ms=0, end_ms=0, context_ms=0)
    assert [s.id for s in window.segments] == ["s0"]


def test_languages_marks_saved(library, source):
    source.add(VIDEO, make_cues(5), language="de")
    library.get_transcript(VIDEO, language="en")
    langs = {(t.language, t.saved) for t in library.list_languages(VIDEO).tracks}
    assert langs == {("en", True), ("de", False)}


def test_video_info_unknown_video(library):
    with pytest.raises(TubeKirokuError) as exc:
        library.get_video_info("NOTAVIDEO00")
    assert exc.value.code == "video_unavailable"


def test_library_persists_across_instances(settings, source, library):
    library.get_transcript(VIDEO)
    again = Library(settings.db_path, source)
    again.get_transcript(VIDEO)
    assert source.fetch_calls == 1


def test_render_text_groups_into_paragraphs():
    segs = [Segment(id=f"s{i}", start_ms=i * 10_000, end_ms=None, text=f"t{i}", url=None) for i in range(7)]
    assert render_text(segs) == "[00:00] t0 t1 t2\n\n[00:30] t3 t4 t5\n\n[01:00] t6"
