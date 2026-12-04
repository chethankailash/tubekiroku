import pytest
from conftest import CHANNEL_ID, VIDEO, make_cues
from test_files import SRT

from tubekiroku.errors import TubeKirokuError


def count(app, sql):
    conn = app.jobs._conn()
    try:
        return conn.execute(sql).fetchone()[0]
    finally:
        conn.close()


def test_import_srt_from_inbox_is_timed_and_searchable(app, settings):
    (settings.import_dir / "talk.srt").write_text(SRT)
    result = app.manager.import_file("https://youtu.be/FILEVIDEO01", file="talk.srt", language="en", title="My talk")
    assert (result.status, result.format, result.segments, result.timed) == ("saved", "srt", 3, True)
    assert result.source == "file:talk.srt" and result.title == "My talk"
    page = app.library.get_transcript("FILEVIDEO01", fmt="segments")
    assert page.origin == "file" and page.segments[1].url.endswith("&t=3s")
    hit = app.search.search("rust deep dive").hits[0]
    assert hit.video_id == "FILEVIDEO01" and hit.timestamp == "00:03"
    again = app.manager.import_file("FILEVIDEO01", file="talk.srt", language="en")
    assert again.status == "unchanged" and again.version == result.version


def test_import_pasted_text_has_no_timestamps(app):
    result = app.manager.import_file("PASTEDVIDEO", content="first thought\nsecond thought", title="Notes")
    assert result.format == "txt" and not result.timed and result.language == "und"
    assert "no timing" in result.message and "Language was not given" in result.message
    page = app.library.get_transcript("PASTEDVIDEO", fmt="text")
    assert page.text == "first thought second thought"
    hit = app.search.search("second thought").hits[0]
    assert hit.url is None and hit.timestamp == "--:--"


def test_import_needs_exactly_one_input(app):
    for kwargs in ({}, {"file": "a.srt", "content": "x"}):
        with pytest.raises(TubeKirokuError) as exc:
            app.manager.import_file(VIDEO, **kwargs)
        assert exc.value.code == "invalid_input"


def test_file_track_preferred_over_auto_but_not_creator(app, source):
    source.add("RANKVIDEO01", make_cues(3, prefix="auto"), origin="auto")
    app.library.ensure_transcript("RANKVIDEO01")
    app.manager.import_file("RANKVIDEO01", content="human made text", language="en")
    assert app.library.get_transcript("RANKVIDEO01").origin == "file"
    source.add("RANKVIDEO01", make_cues(3, prefix="creator"), origin="creator")
    app.library.ensure_transcript("RANKVIDEO01", origin="creator")
    assert app.library.get_transcript("RANKVIDEO01").origin == "creator"


def test_list_saved_videos(app, source):
    for i in range(3):
        source.add(f"LISTVIDEO0{i}", make_cues(2 + i))
        app.library.ensure_transcript(f"LISTVIDEO0{i}")
    first = app.manager.list_videos(limit=2)
    assert first.total == 3 and len(first.videos) == 2 and first.next_cursor
    rest = app.manager.list_videos(cursor=first.next_cursor, limit=2)
    assert len(rest.videos) == 1 and rest.next_cursor is None
    assert {v.video_id for v in first.videos + rest.videos} == {f"LISTVIDEO0{i}" for i in range(3)}
    assert first.videos[0].tracks == ["en/creator"]


def test_delete_video_preview_then_delete(app, library):
    library.get_transcript(VIDEO)
    preview = app.manager.delete_video(VIDEO)
    assert preview.status == "preview" and preview.segments == 50
    assert library.get_video_info(VIDEO).saved_tracks
    done = app.manager.delete_video(VIDEO, confirm=True)
    assert done.status == "deleted" and done.versions == 1
    for table in ("video", "track_version", "cue", "passage"):
        assert count(app, f"SELECT count(*) FROM {table}") == 0
    assert app.search.search("line").hits == []
    with pytest.raises(TubeKirokuError) as exc:
        app.manager.delete_video(VIDEO)
    assert exc.value.code == "not_found"


def test_delete_one_version_promotes_previous(app, library, source):
    v1 = library.get_transcript(VIDEO).version
    source.add(VIDEO, make_cues(5, prefix="edited"))
    v2 = library.get_transcript(VIDEO, refresh=True).version
    app.manager.delete_video(VIDEO, version=v2, confirm=True)
    page = library.get_transcript(VIDEO)
    assert page.version == v1 and page.total_segments == 50
    with pytest.raises(TubeKirokuError):
        app.manager.delete_video(VIDEO, version="tr_999", confirm=True)


def test_delete_video_refuses_while_queued(app, channel_source, source):
    channel_source.add(CHANNEL_ID, "Example", "@example", ["QUEUEDVIDEO"])
    source.add("QUEUEDVIDEO", make_cues(2))
    app.library.ensure_transcript("QUEUEDVIDEO")
    app.jobs.start_import("@example", confirm=True)
    app.jobs.step()  # discovered, not fetched yet
    with pytest.raises(TubeKirokuError, match="Cancel that job first"):
        app.manager.delete_video("QUEUEDVIDEO", confirm=True)
    app.jobs.cancel("job_1")
    assert app.manager.delete_video("QUEUEDVIDEO", confirm=True).status == "deleted"


def test_delete_channel(app, channel_source, source, library):
    ids = [f"DELCHAN000{i}" for i in range(3)]
    channel_source.add(CHANNEL_ID, "Example", "@example", ids)
    for v in ids:
        source.add(v, make_cues(4))
    library.get_transcript(VIDEO)  # unrelated single video survives
    app.jobs.start_import("@example", scope="all", confirm=True)
    while app.jobs.step():
        pass
    preview = app.manager.delete_channel("@example")
    assert preview.status == "preview" and (preview.videos, preview.versions, preview.segments) == (3, 3, 12)
    done = app.manager.delete_channel("@example", confirm=True)
    assert done.status == "deleted"
    assert count(app, "SELECT count(*) FROM video") == 1
    assert count(app, "SELECT count(*) FROM job") == 0 and count(app, "SELECT count(*) FROM channel") == 0
    assert app.channels.saved().channels == []


def test_delete_channel_keeping_transcripts_and_cancelling_jobs(app, channel_source, source, clock):
    ids = [f"KEEPCHAN00{i}" for i in range(4)]
    channel_source.add(CHANNEL_ID, "Example", "@example", ids)
    for v in ids:
        source.add(v, make_cues(2))
    app.jobs.start_import("@example", scope="all", confirm=True)
    app.jobs.step()
    app.jobs.step()
    preview = app.manager.delete_channel("@example", delete_transcripts=False)
    assert preview.cancelled_jobs == ["job_1"] and preview.videos == 0
    done = app.manager.delete_channel("@example", delete_transcripts=False, confirm=True)
    assert done.cancelled_jobs == ["job_1"]
    assert count(app, "SELECT count(*) FROM video") == 1 and not app.jobs.step()


def test_delete_channel_waits_for_a_busy_worker(app, channel_source, source):
    channel_source.add(CHANNEL_ID, "Example", "@example", ["BUSYVIDEO01"])
    app.jobs.start_import("@example", confirm=True)
    conn = app.jobs._conn()
    conn.execute("UPDATE job SET lease_until = '2999-01-01T00:00:00+00:00'")
    conn.close()
    with pytest.raises(TubeKirokuError) as exc:
        app.manager.delete_channel("@example", confirm=True)
    assert exc.value.code == "busy" and exc.value.retryable
    assert app.jobs.status("job_1", limit=0).status == "cancelled"
