import csv
import io
import zipfile

import pytest
from conftest import CHANNEL_ID, VIDEO, make_cues

from tubekiroku.errors import TubeKirokuError
from tubekiroku.exports import safe_filename
from tubekiroku.sources.base import ChannelEntry


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Deploying a sample service", "Deploying a sample service [abc].md"),
        ('What is a/b? "Fun": <yes>|no*', "What is a b Fun yes no [abc].md"),
        ("..hidden..", "hidden [abc].md"),
        ("日本語のタイトル", "日本語のタイトル [abc].md"),
        ("", "abc.md"),
        (None, "abc.md"),
        ("x" * 200, "x" * 80 + " [abc].md"),
    ],
)
def test_safe_filename(title, expected):
    assert safe_filename(title, "abc", ".md") == expected


@pytest.fixture
def channel(app, channel_source, source):
    ids = ["EXPORTVID01", "EXPORTVID02", "EXPORTVID03"]
    channel_source.add(CHANNEL_ID, "Example", "@example", ids)
    channel_source.uploads[CHANNEL_ID] = [ChannelEntry(v, "Same title", 60) for v in ids]  # titles collide
    source.add("EXPORTVID01", make_cues(20))
    source.add("EXPORTVID02", make_cues(3))
    app.jobs.start_import("@example", scope="all", confirm=True)
    while app.jobs.step():
        pass
    return ids


def test_channel_zip_with_manifest(app, channel):
    result = app.exporter.export(channel="@example")
    assert (result.videos_exported, result.videos_missing) == (2, 1)
    with zipfile.ZipFile(result.path) as zf:
        names = sorted(zf.namelist())
        assert names == ["Same title [EXPORTVID01].md", "Same title [EXPORTVID02].md", "manifest.csv"]
        doc = zf.read("Same title [EXPORTVID01].md").decode()
        manifest = list(csv.DictReader(io.StringIO(zf.read("manifest.csv").decode())))
    assert doc.startswith("# Same title\n") and "- **Version:** tr_" in doc
    assert "[00:00](https://www.youtube.com/watch?v=EXPORTVID01&t=0s) line 0" in doc
    assert "[00:32](https://www.youtube.com/watch?v=EXPORTVID01&t=32s) line 8" in doc
    assert [(m["video_id"], m["status"], m["timed"]) for m in manifest] == [
        ("EXPORTVID01", "exported", "yes"),
        ("EXPORTVID02", "exported", "yes"),
        ("EXPORTVID03", "absent: no_captions", ""),
    ]
    assert "manifest.csv" in result.message and result.path.endswith(".zip")


def test_combined_text_without_timestamps(app, library):
    library.get_transcript(VIDEO)
    result = app.exporter.export(videos=[VIDEO, "NOTSAVED001"], fmt="text", layout="combined", timestamps=False)
    text = open(result.path, encoding="utf-8").read()
    assert result.path.endswith(".txt") and (result.videos_exported, result.videos_missing) == (1, 1)
    assert "NOTSAVED001): not saved" in text
    assert "Deploying a sample service\n==========" in text
    assert "line 0 line 1" in text and "[00:" not in text


def test_untimed_transcript_export(app):
    app.manager.import_file("PLAINVIDEO1", content="alpha\nbeta", title="Plain")
    result = app.exporter.export(videos=["PLAINVIDEO1"], layout="combined")
    assert "alpha beta" in open(result.path, encoding="utf-8").read()
    assert "no timing" in result.message


def test_library_export_and_language_filter(app, library, source):
    library.get_transcript(VIDEO)
    source.add("GERMANVIDEO", make_cues(2, prefix="hallo"), language="de")
    library.get_transcript("GERMANVIDEO")
    assert app.exporter.export().videos_exported == 2
    german = app.exporter.export(videos=[VIDEO, "GERMANVIDEO"], language="de")
    assert (german.videos_exported, german.videos_missing) == (1, 1)
    with zipfile.ZipFile(german.path) as zf:
        manifest = zf.read("manifest.csv").decode()
    assert f"{VIDEO},Deploying a sample service,no transcript in de" in manifest


def test_nothing_to_export(app):
    with pytest.raises(TubeKirokuError) as exc:
        app.exporter.export()
    assert exc.value.code == "not_found"


def test_exports_go_to_export_dir(app, library, settings):
    library.get_transcript(VIDEO)
    result = app.exporter.export()
    assert result.path.startswith(str(settings.export_dir)) and result.bytes > 0
    assert not list(settings.export_dir.glob("*.part"))
