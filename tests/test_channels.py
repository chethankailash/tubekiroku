import pytest
from conftest import CHANNEL_ID, make_cues

from tubekiroku.errors import TubeKirokuError
from tubekiroku.urls import channel_page_url

IDS = [f"CHV{i:08d}" for i in range(12)]


@pytest.fixture
def channel(channel_source, source):
    channel_source.add(CHANNEL_ID, "Example Channel", "@example", IDS)
    for v in IDS:
        source.add(v, make_cues(2))
    return CHANNEL_ID


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (CHANNEL_ID, f"https://www.youtube.com/channel/{CHANNEL_ID}"),
        ("@example", "https://www.youtube.com/@example"),
        ("https://www.youtube.com/@example/videos", "https://www.youtube.com/@example"),
        ("youtube.com/@example?si=x", "https://www.youtube.com/@example"),
        (f"https://m.youtube.com/channel/{CHANNEL_ID}/featured", f"https://www.youtube.com/channel/{CHANNEL_ID}"),
        ("https://www.youtube.com/c/SomeName", "https://www.youtube.com/c/SomeName"),
        ("https://www.youtube.com/user/OldName", "https://www.youtube.com/user/OldName"),
    ],
)
def test_channel_page_url(value, expected):
    assert channel_page_url(value) == expected


@pytest.mark.parametrize("value", ["", "example", "https://www.youtube.com/watch?v=abc", "https://vimeo.com/@x"])
def test_channel_page_url_rejects(value):
    with pytest.raises(TubeKirokuError):
        channel_page_url(value)


def test_resolve_is_cached_by_handle_and_id(app, channel, channel_source):
    app.channels.resolve("@example")
    app.channels.resolve("@Example")
    app.channels.resolve(CHANNEL_ID)
    assert channel_source.resolve_calls == 1


def test_unknown_channel(app, channel):
    with pytest.raises(TubeKirokuError) as exc:
        app.channels.resolve("@nobody")
    assert exc.value.code == "not_found"


def test_list_videos_pages_and_marks_saved(app, channel):
    app.library.ensure_transcript(IDS[6])
    first = app.channels.list_videos("@example", None, limit=5)
    assert [v.video_id for v in first.videos] == IDS[:5] and first.estimated_uploads == 12
    second = app.channels.list_videos(None, first.next_cursor, limit=5)
    assert second.offset == 5 and [v.transcript_saved for v in second.videos] == [False, True, False, False, False]
    third = app.channels.list_videos(None, second.next_cursor, limit=5)
    assert [v.position for v in third.videos] == [10, 11] and third.next_cursor is None


def test_info_and_saved_channels(app, channel):
    assert app.channels.saved().channels == []
    app.jobs.start_import("@example", scope="latest", limit=4, confirm=True)
    while app.jobs.step():
        pass
    info = app.channels.info("@example")
    assert (info.estimated_uploads, info.known_videos, info.saved_transcripts) == (12, 4, 4)
    assert info.last_job == "job_1" and info.last_job_status == "completed"
    [saved] = app.channels.saved().channels
    assert saved.handle == "@example" and saved.saved_transcripts == 4
