import json

import pytest
from conftest import CHANNEL_ID, make_cues

from tubekiroku.errors import TubeKirokuError
from tubekiroku.jobs import JobConfig, Jobs
from tubekiroku.sources.base import ChannelEntry

IDS = [f"VID{i:08d}" for i in range(100)]
ABSENT = IDS[10:14]
FLAKY = IDS[20:22]
SAVED_BEFORE = IDS[0]


@pytest.fixture
def channel(channel_source, source):
    channel_source.add(CHANNEL_ID, "Example Channel", "@example", IDS)
    for v in IDS:
        if v not in ABSENT:
            source.add(v, make_cues(3, prefix=v))
    for v in FLAKY:
        source.fail(v, TubeKirokuError("network_error", "connection reset", retryable=True))
    return CHANNEL_ID


def run(jobs: Jobs, max_steps: int = 10_000) -> int:
    steps = 0
    while jobs.step():
        steps += 1
        assert steps < max_steps, "job did not settle"
    return steps


def start(app, ref="@example", **kw):
    kw.setdefault("scope", "all")
    return app.jobs.start_import(ref, confirm=True, **kw)


def test_preview_does_not_create_a_job(app, channel):
    preview = app.jobs.start_import("https://www.youtube.com/@example/videos", limit=10)
    assert preview.status == "preview" and preview.job_id is None
    assert preview.estimated_uploads == 100 and preview.will_import == 10
    assert "confirm=true" in preview.message
    assert app.jobs.list_jobs().jobs == []


def test_hundred_video_import_matches_the_proposal_fixture(app, channel, source, clock):
    app.library.ensure_transcript(SAVED_BEFORE)  # saved earlier from a single-video request
    job = start(app)
    run(app.jobs)

    first = app.jobs.status(job.job_id, limit=0)
    t = first.totals
    assert (t.discovered, t.ready, t.absent, t.retry, t.failed) == (100, 94, 4, 2, 0)
    assert t.reused == 1 and first.status == "fetching" and first.next_run_at
    assert source.fetched.count(SAVED_BEFORE) == 1  # reused, not refetched

    clock.advance(31)  # past the first retry delay
    run(app.jobs)
    final = app.jobs.status(job.job_id, item_status=["absent"])
    t = final.totals
    assert (t.ready, t.absent, t.retry, t.failed) == (96, 4, 0, 0)
    assert final.status == "completed_with_issues" and final.finished_at
    assert {i.video_id for i in final.items} == set(ABSENT)
    assert all(i.error_code == "no_captions" for i in final.items)
    assert "4 have no usable captions" in final.guidance


def test_ready_items_are_readable_while_the_job_runs(app, channel):
    job = start(app, scope="latest", limit=5)
    for _ in range(3):  # discovery + two fetches
        app.jobs.step()
    status = app.jobs.status(job.job_id)
    ready = [i for i in status.items if i.status == "ready"]
    assert status.status == "fetching" and len(ready) == 2
    page = app.library.get_transcript(ready[0].video_id)
    assert page.version == ready[0].version and page.title == f"Video {ready[0].video_id}"


def test_latest_scope_takes_newest_uploads(app, channel):
    job = start(app, scope="latest", limit=3)
    run(app.jobs)
    status = app.jobs.status(job.job_id)
    assert [i.video_id for i in status.items] == IDS[:3]
    assert status.status == "completed"


def test_retries_are_bounded(app, channel, source, clock):
    victim = IDS[2]
    source.fail(victim, *[TubeKirokuError("network_error", "down", retryable=True)] * 5)
    job = start(app, scope="latest", limit=3)
    for _ in range(5):
        run(app.jobs)
        clock.advance(600)
    status = app.jobs.status(job.job_id, item_status=["failed"])
    assert status.status == "completed_with_issues"
    assert [(i.video_id, i.attempts) for i in status.items] == [(victim, 3)]
    assert "retry_job" in status.guidance

    source.failures[victim].clear()
    app.jobs.retry(job.job_id)
    run(app.jobs)
    assert app.jobs.status(job.job_id).status == "completed"


def test_interrupted_discovery_resumes_without_duplicates(app, channel, channel_source, clock):
    channel_source.break_after = 30
    job = start(app)
    app.jobs.step()
    interrupted = app.jobs.status(job.job_id, limit=0)
    assert not interrupted.discovery_complete and interrupted.totals.discovered == 0  # first batch not flushed
    assert interrupted.status == "discovering" and interrupted.next_run_at

    clock.advance(61)
    run(app.jobs)
    t = app.jobs.status(job.job_id, limit=0).totals
    assert t.discovered == 100 and t.ready == 94


def test_blocked_network_pauses_job_without_consuming_attempts(app, channel, source, clock):
    blocked = TubeKirokuError("blocked", "YouTube is blocking requests", retryable=True)
    source.fail(IDS[0], blocked, blocked)
    job = start(app, scope="latest", limit=2)
    run(app.jobs)
    paused = app.jobs.status(job.job_id)
    assert paused.status == "fetching" and paused.error_code == "blocked"
    assert "rate-limiting" in paused.guidance
    assert paused.items[0].status == "pending" and paused.items[0].attempts == 0

    clock.advance(61)
    run(app.jobs)
    clock.advance(121)  # second block doubles the backoff
    run(app.jobs)
    assert app.jobs.status(job.job_id, limit=0).status == "completed"


def test_persistent_block_stops_job_and_retry_resumes(app, channel, source, clock):
    source.fail(IDS[0], *[TubeKirokuError("blocked", "blocked", retryable=True)] * 5)
    job = start(app, scope="latest", limit=2)
    for _ in range(6):
        run(app.jobs)
        clock.advance(3600)
    stopped = app.jobs.status(job.job_id, limit=0)
    assert stopped.status == "failed" and stopped.error_code == "blocked"
    source.failures[IDS[0]].clear()
    app.jobs.retry(job.job_id)
    run(app.jobs)
    assert app.jobs.status(job.job_id, limit=0).status == "completed"


def test_retrying_a_completed_job_with_nothing_to_retry_changes_nothing(app, channel, clock):
    job = start(app, scope="latest", limit=2)
    run(app.jobs)
    done = app.jobs.status(job.job_id, limit=0)
    clock.advance(60)
    again = app.jobs.retry(job.job_id)
    assert again.status == "completed" and again.finished_at == done.finished_at
    assert not app.jobs.step()


def test_cancel_stops_work_and_keeps_saved_transcripts(app, channel):
    job = start(app, scope="latest", limit=10)
    for _ in range(4):
        app.jobs.step()
    cancelled = app.jobs.cancel(job.job_id)
    assert cancelled.status == "cancelled" and cancelled.totals.ready == 3
    assert not app.jobs.step()
    app.jobs.retry(job.job_id)
    run(app.jobs)
    assert app.jobs.status(job.job_id, limit=0).totals.ready == 10


def test_request_key_replays_and_rejects_conflicts(app, channel, clock):
    first = start(app, scope="latest", limit=5, request_key="k1")
    again = start(app, scope="latest", limit=5, request_key="k1")
    assert again.status == "replayed" and again.job_id == first.job_id
    with pytest.raises(TubeKirokuError) as exc:
        start(app, scope="latest", limit=6, request_key="k1")
    assert exc.value.code == "invalid_input"
    run(app.jobs)
    clock.advance(25 * 3600)
    with pytest.raises(TubeKirokuError):
        start(app, scope="latest", limit=5, request_key="k1")


def test_identical_running_import_is_not_duplicated(app, channel):
    first = start(app, scope="latest", limit=5)
    second = start(app, scope="latest", limit=5)
    assert second.status == "already_running" and second.job_id == first.job_id
    run(app.jobs)
    third = start(app, scope="latest", limit=5)
    assert third.status == "started" and third.job_id != first.job_id


def test_concurrent_imports_share_saved_tracks(app, channel, source):
    a = start(app, scope="latest", limit=5)
    b = start(app, scope="latest", limit=8)
    run(app.jobs)
    assert app.jobs.status(b.job_id, limit=0).totals.reused == 5
    assert len(set(source.fetched)) == len(source.fetched) == 8
    assert app.jobs.status(a.job_id, limit=0).status == "completed"


def _hold_lease(app, owner):
    conn = app.jobs._conn()
    conn.execute("UPDATE job SET lease_until = '2999-01-01T00:00:00+00:00', lease_owner = ?", (owner,))
    conn.close()


def test_lease_held_by_live_process_blocks_other_workers(app, channel, settings, clock):
    other = Jobs(settings.db_path, app.library, app.channels, app.channels.source, JobConfig(), clock, lambda s: None)
    job = start(app, scope="latest", limit=2)
    _hold_lease(app, app.jobs.owner)  # same live process
    assert not other.step()
    _hold_lease(app, "some-other-host:1:abc")  # cannot prove it dead: respect the lease
    assert not other.step()
    _hold_lease(app, None)
    assert other.step()
    assert app.jobs.status(job.job_id, limit=0).discovery_complete


def test_lease_of_dead_process_is_taken_over(app, channel):
    import socket
    import subprocess

    proc = subprocess.Popen(["true"])  # noqa: S607
    proc.wait()  # a PID that has just exited
    dead_pid = proc.pid
    job = start(app, scope="latest", limit=2)
    _hold_lease(app, f"{socket.gethostname()}:{dead_pid}:deadbeef")
    assert app.jobs.step()
    assert app.jobs.status(job.job_id, limit=0).discovery_complete


def test_refresh_reuses_previous_params_and_marks_removals(app, channel, channel_source, source, clock):
    first = start(app)
    run(app.jobs)
    clock.advance(31)  # let the two flaky videos finish their retry
    run(app.jobs)
    clock.advance(1)
    gone, new = IDS[5], "NEWVIDEO001"
    channel_source.uploads[CHANNEL_ID] = [e for e in channel_source.uploads[CHANNEL_ID] if e.video_id != gone]
    channel_source.uploads[CHANNEL_ID].insert(0, ChannelEntry(new, "Fresh upload", 60))
    source.add(new, make_cues(2))
    fetched_before = len(source.fetched)

    preview = app.jobs.refresh("@example")
    assert preview.status == "preview" and preview.scope == "all"
    refreshed = app.jobs.refresh("@example", confirm=True)
    run(app.jobs)
    status = app.jobs.status(refreshed.job_id, limit=1)
    assert status.kind == "refresh" and status.items[0].video_id == new
    assert source.fetched[fetched_before:].count(new) == 1
    conn = app.jobs._conn()
    removed = conn.execute("SELECT video_id FROM channel_video WHERE removed_at IS NOT NULL").fetchall()
    conn.close()
    assert [r[0] for r in removed] == [gone]
    assert first.job_id != refreshed.job_id


def test_refresh_requires_previous_import(app, channel):
    with pytest.raises(TubeKirokuError) as exc:
        app.jobs.refresh("@example")
    assert exc.value.code == "not_found"


def test_job_params_are_capped(app, channel, settings):
    preview = app.jobs.start_import("@example", scope="latest", limit=5000)
    assert preview.limit == settings.max_import
    job = start(app, scope="latest", limit=2, language="en")
    conn = app.jobs._conn()
    params = json.loads(conn.execute("SELECT params FROM job").fetchone()[0])
    conn.close()
    assert params == {"scope": "latest", "limit": 2, "language": "en"} and job.language == "en"
