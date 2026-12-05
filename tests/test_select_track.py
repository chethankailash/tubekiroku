import pytest

from tubekiroku.errors import TubeKirokuError
from tubekiroku.sources.base import TrackInfo, select_track

EN_AUTO = TrackInfo("en", "English (auto)", "auto")
EN = TrackInfo("en", "English", "creator")
DE = TrackInfo("de", "German", "creator")
PT_BR = TrackInfo("pt-BR", "Portuguese (Brazil)", "creator")


def test_prefers_creator_over_auto_in_requested_language():
    assert select_track([EN_AUTO, EN, DE], "en") == EN


def test_matches_base_language():
    assert select_track([PT_BR, EN], "pt") == PT_BR


def test_default_uses_spoken_language_from_auto_track():
    de_auto = TrackInfo("de", "German (auto)", "auto")
    assert select_track([EN, DE, de_auto], None) == DE


def test_default_ignores_auto_dubbed_tracks():
    """Auto-dubbed videos list an automatic track per language; the dubs often come first."""
    ar_dub = TrackInfo("ar", "Arabic (auto-generated)", "auto", dubbed=True)
    de_dub = TrackInfo("de", "German (auto-generated)", "auto", dubbed=True)
    assert select_track([ar_dub, de_dub, EN_AUTO], None) == EN_AUTO
    assert select_track([ar_dub, EN_AUTO], "ar") == ar_dub  # still available on request


def test_origin_filter():
    assert select_track([EN_AUTO, EN], "en", "auto") == EN_AUTO


def test_missing_language_lists_alternatives():
    with pytest.raises(TubeKirokuError) as exc:
        select_track([EN, DE], "fr")
    assert exc.value.code == "language_unavailable"
    assert {"language": "de", "origin": "creator"} in exc.value.details["available"]


def test_no_tracks():
    with pytest.raises(TubeKirokuError) as exc:
        select_track([], None)
    assert exc.value.code == "no_captions"
