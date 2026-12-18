"""nCore's own names, HDR flavours, the Aither description and the techinfo cleaning."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest

from bdencode.release import ReleasePreparationState
from bdencode.release_publish import _film_name, dynamic_range_of
from bdencode.trackers import TrackerMatch, UploadResult, ncore
from test_release_publish import _Context, _FakeNcore

URL = "https://ncore.pro/torrents.php?action=details&id=9"


class _ListingNcore(_FakeNcore):
    """Marks a hit exact the way the real client does."""

    def __init__(self) -> None:
        super().__init__()
        self.listed: list[str] = []
        self.searched: list[tuple[str, tuple[str, ...]]] = []

    def search(self, *, imdb_id: str | None, release_name: str, also_named: tuple[str, ...] = ()) -> Any:
        self.searched.append((release_name, tuple(also_named)))
        wanted = {ncore._normal_name(name) for name in (release_name, *also_named)}
        return tuple(TrackerMatch(name=name, url=URL, exact=ncore._normal_name(name) in wanted) for name in self.listed)


@pytest.fixture
def context(tmp_path: Path) -> _Context:
    built = _Context(tmp_path, "ncore")
    built.ncore = _ListingNcore()
    return built


def test_the_race_check_sees_our_spaced_ncore_name(context: _Context) -> None:
    clear = context.ready_to_publish()
    request = context.ncore_request(clear)
    context.ncore.listed = [request.name]

    context.publisher.upload(clear.id, request)

    current = context.service.store.get(clear.id)
    assert current.state is ReleasePreparationState.READY_TO_PUBLISH
    assert "appeared on nCore meanwhile" in (current.error or "")
    assert context.ncore.uploads == []


def test_the_duplicate_check_marks_the_film_name_exact(context: _Context) -> None:
    context.ncore.listed = ["Example Movie 2160p UHD BluRay REMUX DV HDR"]

    review = context.ready_to_publish()

    assert review.dupe_receipt["matches"][0]["exact"] is True


def test_an_unclear_ncore_upload_can_be_adopted_by_its_sent_name(context: _Context) -> None:
    clear = context.ready_to_publish()
    request = context.ncore_request(clear)
    context.ncore.result = UploadResult(errors=("timeout",))
    context.publisher.upload(clear.id, request)
    unknown = context.service.store.get(clear.id)
    assert unknown.state is ReleasePreparationState.UNKNOWN
    assert unknown.publication_receipt["name"] == request.name
    # The Hungarian title is only in the name that was sent.
    context.ncore.listed = [request.name]

    review = context.publisher.dupe_check(clear.id, expected_version=unknown.version)
    assert request.name in context.ncore.searched[-1][1]
    context.publisher.adopt_upload(review.id, expected_version=review.version, url=URL)

    current = context.service.store.get(clear.id)
    assert current.state is ReleasePreparationState.PUBLISHED
    assert current.publication_receipt["torrent_id"] == 9
    assert current.qbittorrent_receipt["outcome"] == "SEEDING"
    assert len(context.ncore.uploads) == 1


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Film.2020.2160p.UHD.BluRay.REMUX.DV.HDR10Plus.HEVC.TrueHD.7.1-GRP", ("DV", "HDR10+")),
        ("Film.2020.2160p.UHD.BluRay.TrueHD.7.1.Atmos.DoVi.HDR10.x265-GRP", ("DV", "HDR")),
        ("Film.2020.2160p.UHD.BluRay.Dolby.Vision.HDR.x265-GRP", ("DV", "HDR")),
        ("Film.2020.2160p.UHD.BluRay.REMUX.HDR10+.HEVC.DTS-HD.MA.5.1-GRP", ("HDR10+",)),
        ("Film.2020.2160p.UHD.BluRay.HLG.x265-GRP", ("HLG",)),
        ("Film.2020.2160p.UHD.BluRay.REMUX.HEVC.DTS-HD.MA.5.1.HDR-GRP", ("HDR",)),
        ("HDR.Story.2020.1080p.BluRay.x264-GRP", ()),
        ("Film.2020.1080p.BluRay.x264-GRP", ()),
    ],
)
def test_dynamic_range_follows_the_naming_grammar(name: str, expected: tuple[str, ...]) -> None:
    assert dynamic_range_of(name) == expected


def test_the_ncore_name_spells_hdr10plus_from_the_hungarian_tag() -> None:
    name = "Film.2020.2160p.UHD.BluRay.REMUX.DV.HDR10Plus.HEVC.TrueHD.7.1-GRP"
    assert _film_name("Film", name, remux=True) == "Film 2160p UHD BluRay REMUX DV HDR10+"


def test_the_aither_comparison_is_not_shown_twice(tmp_path: Path) -> None:
    aither = _Context(tmp_path, "aither")
    comparison = aither.payload.parent / "comparison"
    block = "[comparison=Source, Encode][img]https://x/1.png[/img][/comparison]"
    (comparison / "comparison.bbcode").write_text(block, encoding="utf-8")
    (comparison / "comparison-aither.bbcode").write_text(block, encoding="utf-8")
    clear = aither.ready_to_publish()

    description = aither.publisher.upload_plan(clear.id)["fields"]["description"]

    assert description.count("[comparison=") == 1


def test_the_aither_comparison_is_added_when_missing(tmp_path: Path) -> None:
    aither = _Context(tmp_path, "aither")
    comparison = aither.payload.parent / "comparison"
    (comparison / "comparison-aither.bbcode").write_text(
        "[comparison=Source, Encode][img]https://x/2.png[/img][/comparison]", encoding="utf-8"
    )
    clear = aither.ready_to_publish()

    description = aither.publisher.upload_plan(clear.id)["fields"]["description"]

    assert "[img]https://x/1.png[/img]" in description and "[comparison=" in description


def test_an_imgw_tag_is_not_a_picture(tmp_path: Path) -> None:
    aither = _Context(tmp_path, "aither")
    (aither.payload.parent / "comparison" / "comparison.bbcode").write_text("[imgw]x[/imgw]", encoding="utf-8")
    clear = aither.ready_to_publish()

    problems = aither.publisher.upload_plan(clear.id)["problems"]

    assert any("no pictures" in item for item in problems)


def test_the_ncore_techinfo_is_cleaned_like_the_aither_mediainfo(context: _Context) -> None:
    clear = context.ready_to_publish()
    original = context.runner.capture

    def capture(argv: list[str], *, timeout: float = 30, check: bool = True) -> Any:
        if argv[0] == "mediainfo":
            text = (
                f"General\nComplete name : {argv[-1]}\n"
                "Title : /home/taki/My Movies/Film.mkv\n"
                "Comment : password=hunter2\n"
                "Format : Matroska\n"
            )
            return subprocess.CompletedProcess(argv, 0, stdout=text, stderr="")
        return original(argv, timeout=timeout, check=check)

    context.runner.capture = capture  # type: ignore[method-assign]

    context.publisher.upload(clear.id, context.ncore_request(clear))

    techinfo = context.ncore.uploads[0][1]["techinfo_fajl"][1].decode()
    assert f"Complete name : {context.payload.name}" in techinfo
    assert "Title : <redacted-path>" in techinfo
    assert "/home/taki" not in techinfo and "My Movies" not in techinfo
    assert "hunter2" not in techinfo
    assert "Format : Matroska" in techinfo
