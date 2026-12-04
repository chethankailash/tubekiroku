import pytest

from tubekiroku.errors import TubeKirokuError
from tubekiroku.urls import parse_video_id, watch_url

ID = "dQw4w9WgXcQ"


@pytest.mark.parametrize(
    "value",
    [
        ID,
        f"https://www.youtube.com/watch?v={ID}",
        f"https://youtube.com/watch?v={ID}&list=PL123&index=4&si=tracking",
        f"https://m.youtube.com/watch?feature=share&v={ID}",
        f"https://music.youtube.com/watch?v={ID}",
        f"https://youtu.be/{ID}?si=abc&t=42",
        f"youtu.be/{ID}",
        f"https://www.youtube.com/shorts/{ID}",
        f"https://www.youtube.com/live/{ID}?feature=shared",
        f"https://www.youtube.com/embed/{ID}",
        f"https://www.youtube-nocookie.com/embed/{ID}",
        f"  {ID}  ",
    ],
)
def test_parse_video_id_accepts_known_forms(value):
    assert parse_video_id(value) == ID


@pytest.mark.parametrize(
    "value",
    [
        "",
        "hello",
        "https://example.com/watch?v=" + ID,
        "https://www.youtube.com/@somechannel",
        "https://youtu.be/short",
    ],
)
def test_parse_video_id_rejects_others(value):
    with pytest.raises(TubeKirokuError) as exc:
        parse_video_id(value)
    assert exc.value.code == "invalid_input"


def test_watch_url_with_timestamp():
    assert watch_url(ID) == f"https://www.youtube.com/watch?v={ID}"
    assert watch_url(ID, 123_400) == f"https://www.youtube.com/watch?v={ID}&t=123s"
