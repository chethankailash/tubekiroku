"""Search across saved transcripts: ranked, merged, timestamped passages with coverage reporting."""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from tubekiroku import cursors, db
from tubekiroku.channels import Channels
from tubekiroku.errors import TubeKirokuError
from tubekiroku.library import fmt_timestamp, version_label
from tubekiroku.models import SearchCoverage, SearchHit, SearchResult
from tubekiroku.urls import parse_video_id, watch_url

STOPWORDS = frozenset(
    """a an and are as at be been but by can could did do does for from had has have how i if in into is it its
    me my of on or our please show so tell than that the their them then there these they this those to us was
    we were what when where which who why will with would you your about explain explained explains talk talks
    talked mention mentioned mentions say says said video videos he she him his her hers its it's they're we're
    i'm someone somebody anyone anything something discuss discussed discusses describe described part parts
    find any some all does doing done go goes went where's what's""".split()
)
EDGE_PUNCT = "\"'.,;:!?()[]{}"
MAX_MERGED_CUES = 12
Match = Literal["auto", "all", "any"]


@dataclass
class Term:
    raw: str  # as typed, used for display and exact symbol matching
    words: list[str]  # word tokens, used for the FTS phrase
    exact: str | None = None  # substring that must appear verbatim (terms like C++, --force, node.js)
    quoted: bool = False  # typed in quotes: highlighted only as a whole phrase

    def fts(self) -> str:
        return '"' + " ".join(self.words) + '"'


def parse_query(query: str) -> list[Term]:
    terms: list[Term] = []
    for quoted, bare in re.findall(r'"([^"]+)"|(\S+)', query):
        raw = (quoted or bare).strip()
        if not quoted:
            raw = raw.strip(EDGE_PUNCT)
        words = re.findall(r"\w+", raw.lower())
        if not words or (not quoted and len(words) == 1 and words[0] in STOPWORDS and raw.isalnum()):
            continue
        symbolic = re.search(r"[^\w\s]", raw) is not None
        terms.append(Term(raw, words, raw.lower() if symbolic else None, bool(quoted)))
    return terms


@dataclass
class _Hit:
    version_id: int
    first: int
    last: int


class Search:
    def __init__(self, db_path: Path, channels: Channels) -> None:
        self.db_path = db_path
        self.channels = channels

    def search(
        self,
        query: str,
        channel: str | None = None,
        videos: list[str] | None = None,
        language: str | None = None,
        match: Match = "auto",
        per_video: int = 3,
        limit: int = 10,
        cursor: str | None = None,
    ) -> SearchResult:
        offset = 0
        if cursor:
            data = cursors.decode(cursor, ("q", "o"))
            query, offset = data["q"], int(data["o"])
            channel, videos, language, match, per_video = data["c"], data["v"], data["l"], data["m"], data["p"]
        terms = parse_query(query)
        if not terms:
            raise TubeKirokuError("invalid_input", "The query has no searchable words. Use specific keywords.")

        channel_id = self.channels.resolve(channel).channel_id if channel else None
        video_ids = sorted({parse_video_id(v) for v in videos}) if videos else None
        scope = f"channel {channel_id}" if channel_id else (f"{len(video_ids)} videos" if video_ids else "library")

        conn = db.open_db(self.db_path)
        try:
            coverage = self._coverage(conn, channel_id, video_ids, language)
            used: Literal["all", "any"] = "any" if match == "any" else "all"
            need = offset + limit + 1
            hits = self._query(conn, terms, used, channel_id, video_ids, language, per_video, need)
            if not hits and match == "auto" and len(terms) > 1:
                used = "any"
                hits = self._query(conn, terms, used, channel_id, video_ids, language, per_video, need)
            page = hits[offset : offset + limit]
            results = [self._render(conn, h, terms) for h in page]
        finally:
            conn.close()

        has_more = len(hits) > offset + limit
        next_cursor = None
        if has_more:
            next_cursor = cursors.encode(
                {"q": query, "o": offset + limit, "c": channel, "v": videos, "l": language, "m": match, "p": per_video}
            )
        return SearchResult(
            query=query,
            scope=scope,
            match=used,
            terms=[t.raw for t in terms],
            hits=results,
            coverage=coverage,
            message=self._message(results, coverage, used, match, offset),
            next_cursor=next_cursor,
        )

    # ----- internals ---------------------------------------------------------------------------

    @staticmethod
    def _scope_sql(channel_id: str | None, video_ids: list[str] | None) -> tuple[str, list]:
        if channel_id:
            return (
                " AND tv.video_id IN (SELECT video_id FROM channel_video WHERE channel_id = ? AND removed_at IS NULL)",
                [channel_id],
            )
        if video_ids:
            return f" AND tv.video_id IN ({','.join('?' * len(video_ids))})", list(video_ids)
        return "", []

    @staticmethod
    def _language_sql(language: str | None, alias: str = "tv") -> tuple[str, list]:
        if not language:
            return "", []
        return (
            f" AND (lower({alias}.language_code) = lower(?) OR lower({alias}.language_code) LIKE lower(?) || '-%')",
            [language, language],
        )

    def _query(self, conn, terms, used, channel_id, video_ids, language, per_video, need) -> list[_Hit]:
        joiner = " AND " if used == "all" else " OR "
        fts = joiner.join(t.fts() for t in terms)
        scope_sql, scope_args = self._scope_sql(channel_id, video_ids)
        lang_sql, lang_args = self._language_sql(language)
        lang2_sql, lang2_args = self._language_sql(language, "t2")
        exact = [t.exact for t in terms if t.exact]
        if exact:
            checks = ["instr(lower(p.text), ?) > 0" for _ in exact]
            exact_sql = " AND (" + (" AND " if used == "all" else " OR ").join(checks) + ")"
        else:
            exact_sql = ""
        # One version per video: the best current track in the requested language.
        sql = (
            "SELECT p.version_id, p.first_idx, p.last_idx, tv.video_id, bm25(passage_fts) AS score"
            " FROM passage_fts JOIN passage p ON p.id = passage_fts.rowid"
            " JOIN track_version tv ON tv.id = p.version_id"
            " WHERE passage_fts MATCH ? AND tv.id = (SELECT t2.id FROM track_version t2 WHERE t2.video_id = tv.video_id"
            f" AND t2.is_current = 1{lang2_sql} ORDER BY CASE t2.origin WHEN 'creator' THEN 0 WHEN 'file' THEN 1"
            f" ELSE 2 END, t2.fetched_at DESC LIMIT 1){scope_sql}{lang_sql}{exact_sql}"
            " ORDER BY score LIMIT ?"
        )
        try:
            rows = conn.execute(sql, (fts, *lang2_args, *scope_args, *lang_args, *exact, max(need * 4, 50))).fetchall()
        except sqlite3.OperationalError as exc:
            raise TubeKirokuError("invalid_input", f"Could not search for that query: {exc}") from exc

        merged: list[_Hit] = []
        per_video_count: dict[str, int] = {}
        for r in rows:
            for h in merged:  # overlapping or adjacent windows of one version become one hit
                if (
                    h.version_id == r["version_id"]
                    and r["first_idx"] <= h.last + 1
                    and r["last_idx"] >= h.first - 1
                    and max(h.last, r["last_idx"]) - min(h.first, r["first_idx"]) < MAX_MERGED_CUES
                ):
                    h.first, h.last = min(h.first, r["first_idx"]), max(h.last, r["last_idx"])
                    break
            else:
                vid = r["video_id"]
                if per_video_count.get(vid, 0) >= per_video:
                    continue
                per_video_count[vid] = per_video_count.get(vid, 0) + 1
                merged.append(_Hit(r["version_id"], r["first_idx"], r["last_idx"]))
        return merged[:need]

    @staticmethod
    def _patterns(terms: list[Term]) -> tuple[re.Pattern[str] | None, re.Pattern[str]]:
        """(strong, any): strong matches whole phrases and literal tokens; any also matches single words.

        Word prefixes approximate the stemmer, so "deploy" also marks "deploying".
        """

        def word(w: str) -> str:
            return r"\b" + re.escape(w[: max(4, len(w) - 2)]) + r"\w*"

        strong = [re.escape(t.raw) for t in terms if t.exact]
        strong += [
            r"\W+".join(word(w) for w in t.words) for t in terms if not t.exact and (len(t.words) > 1 or t.quoted)
        ]
        words = [word(w) for t in terms if not t.quoted for w in t.words if len(w) > 1]
        strong_re = re.compile("(" + "|".join(strong) + ")", re.IGNORECASE) if strong else None
        return strong_re, re.compile("(" + "|".join(strong + words) + ")", re.IGNORECASE)

    def _render(self, conn: sqlite3.Connection, hit: _Hit, terms: list[Term]) -> SearchHit:
        row = conn.execute(
            "SELECT tv.*, v.title, v.channel_name FROM track_version tv JOIN video v USING (video_id) WHERE tv.id = ?",
            (hit.version_id,),
        ).fetchone()
        cues = conn.execute(
            "SELECT idx, start_ms, end_ms, text FROM cue WHERE version_id = ? AND idx BETWEEN ? AND ? ORDER BY idx",
            (hit.version_id, hit.first, hit.last),
        ).fetchall()
        # Join cues, remembering where each starts, so a match spanning two cues maps back to the first.
        texts = [" ".join(c["text"].split()) for c in cues]
        starts, pos = [], 0
        for t in texts:
            starts.append(pos)
            pos += len(t) + 1
        text = " ".join(texts)
        strong, anything = self._patterns(terms)
        found = (strong.search(text) if strong else None) or anything.search(text)
        at = found.start() if found else 0
        anchor = cues[max(i for i, s0 in enumerate(starts) if s0 <= at)]
        start = anchor["start_ms"]
        return SearchHit(
            video_id=row["video_id"],
            title=row["title"],
            channel_name=row["channel_name"],
            version=version_label(hit.version_id),
            language=row["language_code"],
            timestamp=fmt_timestamp(start),
            start_ms=start,
            end_ms=cues[-1]["end_ms"],
            url=watch_url(row["video_id"], start) if start is not None else None,
            excerpt=anything.sub(r"**\1**", text),
            segment_ids=[f"s{cues[0]['idx']}", f"s{cues[-1]['idx']}"],
        )

    def _coverage(self, conn, channel_id, video_ids, language) -> SearchCoverage:
        lang_sql, lang_args = self._language_sql(language)
        has_track = (
            f"EXISTS (SELECT 1 FROM track_version tv WHERE tv.video_id = s.video_id AND tv.is_current = 1{lang_sql})"
        )
        if channel_id:
            scope = "SELECT video_id FROM channel_video WHERE channel_id = ? AND removed_at IS NULL"
            args: list = [channel_id]
            jobs = conn.execute(
                "SELECT id FROM job WHERE channel_id = ? AND status IN ('queued', 'discovering', 'fetching')",
                (channel_id,),
            ).fetchall()
        elif video_ids:
            scope = " UNION ".join("SELECT ? AS video_id" for _ in video_ids)
            args = list(video_ids)
            jobs = []
        else:
            scope = "SELECT video_id FROM video UNION SELECT video_id FROM channel_video WHERE removed_at IS NULL"
            args = []
            jobs = conn.execute("SELECT id FROM job WHERE status IN ('queued', 'discovering', 'fetching')").fetchall()
        total, searchable = conn.execute(
            f"SELECT count(*), coalesce(sum({has_track}), 0) FROM ({scope}) s", (*lang_args, *args)
        ).fetchone()
        return SearchCoverage(
            videos_in_scope=total,
            searchable_videos=searchable,
            without_transcript=total - searchable,
            active_jobs=[f"job_{j[0]}" for j in jobs],
        )

    @staticmethod
    def _message(hits, cov: SearchCoverage, used: str, requested: Match, offset: int) -> str:
        parts = []
        if cov.searchable_videos == 0:
            return (
                "Nothing in this scope has a saved transcript yet. Fetch a video with get_transcript or import a"
                " channel with import_channel first."
            )
        if not hits:
            parts.append(
                "No more matches." if offset else f"No passage matches in {cov.searchable_videos} searchable videos."
            )
        elif used == "any" and requested == "auto":
            parts.append("No passage contained every term, so these match any of them; check relevance.")
        else:
            parts.append(f"Ranked passages from {cov.searchable_videos} searchable videos.")
        if cov.without_transcript:
            parts.append(f"{cov.without_transcript} videos in scope have no transcript and were not searched.")
        if cov.active_jobs:
            parts.append(f"Imports still running ({', '.join(cov.active_jobs)}): results may be incomplete.")
        if hits:
            parts.append(
                "This is a ranked selection, not proof that other videos never mention it."
                " Use get_transcript_segment to read around a hit before quoting."
            )
        return " ".join(parts)
