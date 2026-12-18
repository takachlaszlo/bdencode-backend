"""nCore: our own spaced names count as exact, and only ncore.pro cookies are kept."""

from __future__ import annotations

import json

import httpx
import pytest

from bdencode.trackers import ncore

DOTTED = "Film.2020.2160p.UHD.BluRay.REMUX.DV.HDR.HEVC.TrueHD.7.1-GRP"
SPACED = "Film 2160p UHD BluRay REMUX DV HDR"


def _client(listing: dict[str, list[dict[str, str]]], searched: list[str]) -> ncore.NcoreClient:
    def handler(request: httpx.Request) -> httpx.Response:
        text = request.url.params["mire"]
        searched.append(text)
        hits = listing.get(text, [])
        return httpx.Response(
            200,
            content=json.dumps({"results": hits, "total_results": str(len(hits)), "perpage": "50"}),
            headers={"content-type": "application/json"},
        )

    http = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)
    return ncore.NcoreClient("nick=a; pass=b", client=http, sleep=lambda _seconds: None)


def test_the_spaced_film_name_is_searched_and_marked_exact() -> None:
    searched: list[str] = []
    client = _client({SPACED: [{"torrent_id": "9", "release_name": "Film  2160p UHD BluRay REMUX DV HDR"}]}, searched)

    matches = client.search(imdb_id=None, release_name=DOTTED, also_named=(SPACED,))

    assert searched == [DOTTED, SPACED]
    assert [(item.name, item.exact) for item in matches] == [("Film  2160p UHD BluRay REMUX DV HDR", True)]
    assert matches[0].url.endswith("id=9")


def test_without_the_spaced_name_our_upload_is_not_exact() -> None:
    client = _client({DOTTED: [{"torrent_id": "9", "release_name": SPACED}]}, [])

    matches = client.search(imdb_id=None, release_name=DOTTED)

    assert [item.exact for item in matches] == [False]


def test_a_name_given_twice_is_searched_once() -> None:
    searched: list[str] = []
    _client({}, searched).search(imdb_id=None, release_name=SPACED, also_named=(SPACED.upper(), ""))

    assert searched == [SPACED]


@pytest.mark.parametrize(
    ("domain", "kept"),
    [
        (".ncore.pro", True),
        ("ncore.pro", True),
        ("www.ncore.pro", True),
        ("evilncore.pro", False),
        (".evilncore.pro", False),
        ("ncore.pro.example", False),
    ],
)
def test_only_ncore_pro_cookies_are_kept(domain: str, kept: bool) -> None:
    text = (
        f"{domain}\tTRUE\t/\tTRUE\t0\tnick\tvalue1\n"
        ".other.example\tTRUE\t/\tTRUE\t0\tforeign\tvalue3\n"
    )
    if kept:
        assert ncore.parse_cookie_export(text) == "nick=value1"
    else:
        with pytest.raises(ValueError):
            ncore.parse_cookie_export(text)
