import pytest
from conftest import CHANNEL_ID

from tubekiroku.errors import TubeKirokuError
from tubekiroku.search import parse_query
from tubekiroku.search_index import windows
from tubekiroku.sources.base import Cue


def cues(*texts, step_ms=3000):
    return [Cue(i * step_ms, i * step_ms + step_ms - 100, t) for i, t in enumerate(texts)]


FILLER = [f"filler sentence number {i} about nothing in particular" for i in range(20)]

SWARM = cues(
    *FILLER[:8],
    "now let's look at docker",
    "swarm mode which turns several hosts",
    "into one cluster for deploying services",
    *FILLER[8:14],
    "you can scale the service with docker service scale",
    *FILLER[14:],
)
CPP = cues(
    *FILLER[:5], "this example is written in C++ with templates", *FILLER[5:10], "run it with --force to skip checks"
)
K8S = cues(*FILLER[:3], "kubernetes deploys services gradually", *FILLER[3:6])


@pytest.fixture
def lib(app, source, channel_source):
    source.add("SWARMVIDEO1", SWARM, title="Docker Swarm in 10 minutes")
    source.add("CPPVIDEO001", CPP, title="Templates in C++")
    source.add("K8SVIDEO001", K8S, title="Kubernetes rollouts")
    for v in ("SWARMVIDEO1", "CPPVIDEO001", "K8SVIDEO001"):
        app.library.ensure_transcript(v)
    return app


@pytest.mark.parametrize(
    ("n", "expected"),
    [(0, []), (1, [(0, 0)]), (6, [(0, 5)]), (7, [(0, 5), (3, 6)]), (10, [(0, 5), (3, 8), (6, 9)])],
)
def test_windows_cover_every_adjacent_pair(n, expected):
    spans = windows(n)
    assert spans == expected
    for i in range(n - 1):
        assert any(a <= i and i + 1 <= b for a, b in spans)


def test_parse_query_drops_filler_and_keeps_symbols():
    terms = parse_query('Where did they explain "Docker Swarm" in C++ with --force?')
    assert [t.raw for t in terms] == ["Docker Swarm", "C++", "--force"]
    assert [t.exact for t in terms] == [None, "c++", "--force"]
    assert terms[0].fts() == '"docker swarm"'


def test_phrase_across_cue_boundary(lib):
    result = lib.search.search('"docker swarm"')
    [hit] = result.hits
    assert hit.video_id == "SWARMVIDEO1" and hit.title == "Docker Swarm in 10 minutes"
    assert hit.timestamp == "00:24" and hit.url.endswith("&t=24s")
    assert "**docker swarm**" in hit.excerpt
    assert result.match == "all"


def test_stemming_matches_word_forms(lib):
    result = lib.search.search("deploy services")
    assert {h.video_id for h in result.hits} == {"SWARMVIDEO1", "K8SVIDEO001"}
    assert "**deploying**" in next(h for h in result.hits if h.video_id == "SWARMVIDEO1").excerpt


@pytest.mark.parametrize(
    "question", ["Where did they explain Docker Swarm?", "where does he talk about docker swarm", "Find docker swarm"]
)
def test_natural_question(lib, question):
    result = lib.search.search(question)
    assert [t.lower() for t in result.terms] == ["docker", "swarm"] and result.match == "all"
    assert result.hits[0].video_id == "SWARMVIDEO1"


def test_symbol_tokens_match_literally(lib):
    assert [h.video_id for h in lib.search.search("C++").hits] == ["CPPVIDEO001"]
    hit = lib.search.search("--force").hits[0]
    assert hit.video_id == "CPPVIDEO001" and "**--force**" in hit.excerpt
    assert lib.search.search("C#").hits == []


def test_auto_falls_back_to_any_term(lib):
    result = lib.search.search("kubernetes swarm")
    assert result.match == "any" and {h.video_id for h in result.hits} == {"SWARMVIDEO1", "K8SVIDEO001"}
    assert "every term" in result.message
    strict = lib.search.search("kubernetes swarm", match="all")
    assert strict.hits == [] and "No passage matches" in strict.message


def test_overlapping_windows_merge_and_per_video_cap(lib):
    hits = lib.search.search("filler", per_video=2, limit=50).hits
    per_video = {}
    for h in hits:
        per_video[h.video_id] = per_video.get(h.video_id, 0) + 1
    assert max(per_video.values()) == 2
    for h in hits:
        first, last = (int(s[1:]) for s in h.segment_ids)
        assert last - first < 12


def test_pagination(lib):
    first = lib.search.search("filler", per_video=10, limit=2)
    assert len(first.hits) == 2 and first.next_cursor
    second = lib.search.search("ignored", cursor=first.next_cursor, limit=2)
    assert second.query == "filler" and len(second.hits) == 2
    assert {(h.video_id, h.segment_ids[0]) for h in first.hits}.isdisjoint(
        {(h.video_id, h.segment_ids[0]) for h in second.hits}
    )


def test_only_current_version_is_searched(lib, source):
    source.add("K8SVIDEO001", cues("this talk is now about helm charts"), title="Kubernetes rollouts")
    lib.library.ensure_transcript("K8SVIDEO001", refresh=True)
    assert lib.search.search("kubernetes").hits == []
    assert [h.video_id for h in lib.search.search("helm").hits] == ["K8SVIDEO001"]


def test_video_scope(lib):
    result = lib.search.search("filler", videos=["https://youtu.be/CPPVIDEO001"], per_video=1)
    assert [h.video_id for h in result.hits] == ["CPPVIDEO001"]
    assert result.coverage.videos_in_scope == 1 and result.scope == "1 videos"


def test_channel_scope_and_coverage(app, source, channel_source, clock):
    ids = [f"CHAN{i:07d}" for i in range(5)]
    channel_source.add(CHANNEL_ID, "Example", "@example", ids)
    for i, v in enumerate(ids[:4]):  # the fifth has no captions
        source.add(v, cues(f"episode {i} covers raft consensus" if i % 2 else f"episode {i} covers paxos"))
    source.add("OUTSIDE0001", cues("raft consensus outside the channel"))
    app.library.ensure_transcript("OUTSIDE0001")
    app.jobs.start_import("@example", scope="all", confirm=True)
    while app.jobs.step():
        pass
    result = app.search.search("raft", channel="@example")
    assert {h.video_id for h in result.hits} == {ids[1], ids[3]}
    cov = result.coverage
    assert (cov.videos_in_scope, cov.searchable_videos, cov.without_transcript) == (5, 4, 1)
    assert "1 videos in scope have no transcript" in result.message
    everywhere = app.search.search("raft")
    assert len(everywhere.hits) == 3 and everywhere.coverage.videos_in_scope == 6


def test_running_import_is_reported(app, source, channel_source):
    channel_source.add(CHANNEL_ID, "Example", "@example", ["RUNNING0001", "RUNNING0002"])
    source.add("RUNNING0001", cues("gossip protocols"))
    source.add("RUNNING0002", cues("gossip protocols again"))
    job = app.jobs.start_import("@example", scope="all", confirm=True)
    app.jobs.step()
    app.jobs.step()
    result = app.search.search("gossip", channel="@example")
    assert result.coverage.active_jobs == [job.job_id] and "may be incomplete" in result.message


def test_empty_library_explains_itself(app):
    result = app.search.search("consensus")
    assert result.hits == [] and "Nothing in this scope has a saved transcript" in result.message


def test_query_without_words(app):
    with pytest.raises(TubeKirokuError) as exc:
        app.search.search("the and of ?")
    assert exc.value.code == "invalid_input"


def test_language_filter(app, source):
    source.add("MULTILANG01", cues("hello world"), language="en")
    source.add("MULTILANG01", cues("hallo welt"), language="de")
    app.library.ensure_transcript("MULTILANG01", language="en")
    app.library.ensure_transcript("MULTILANG01", language="de")
    assert [h.language for h in app.search.search("welt", language="de").hits] == ["de"]
    assert app.search.search("welt", language="en").hits == []


def test_existing_libraries_are_backfilled(app, settings, source, channel_source, clock):
    from tubekiroku.app import App

    source.add("BACKFILL001", cues("vector clocks explained"))
    app.library.ensure_transcript("BACKFILL001")
    conn = app.jobs._conn()
    conn.execute("DELETE FROM passage")  # as if saved before the search index existed
    conn.close()
    assert app.search.search("vector clocks").hits == []
    reopened = App.build(settings, source, channel_source, clock=clock, sleep=lambda s: None)
    assert [h.video_id for h in reopened.search.search("vector clocks").hits] == ["BACKFILL001"]


def test_deleting_a_version_removes_it_from_the_index(lib):
    conn = lib.jobs._conn()
    conn.execute("DELETE FROM track_version WHERE video_id = 'CPPVIDEO001'")
    conn.close()
    assert lib.search.search("templates").hits == []
