"""qBittorrent: reviving an earlier try, honest seeding states and the address rules."""

from __future__ import annotations

import httpx
import pytest

from bdencode.qbittorrent import QbittorrentClient, QbittorrentError, validate_url
from bdencode.tracker_settings import TrackerSettings

HASH = "a" * 40


class _Qbit:
    def __init__(self, states: list[tuple[str, float]], *, version: int = 5) -> None:
        self.states = states
        self.version = version
        self.calls: list[str] = []
        self.force_status = 200

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/api/v2/")
        self.calls.append(path)
        if path == "app/version":
            return httpx.Response(200, text=f"v{self.version}.0.0")
        if path == "torrents/start" and self.version < 5:
            return httpx.Response(404)
        if path == "torrents/resume" and self.version >= 5:
            return httpx.Response(404)
        if path in {"torrents/start", "torrents/resume", "torrents/recheck"}:
            return httpx.Response(200)
        if path == "torrents/setForceStart":
            return httpx.Response(self.force_status)
        if path == "torrents/info":
            state, progress = self.states.pop(0) if len(self.states) > 1 else self.states[0]
            return httpx.Response(200, json=[{"state": state, "progress": progress}])
        return httpx.Response(404)


def _client(fake: _Qbit) -> QbittorrentClient:
    clock = iter(range(0, 100000, 10))
    return QbittorrentClient(
        "http://192.168.1.168:8080",
        client=httpx.Client(transport=httpx.MockTransport(fake)),
        sleep=lambda _seconds: None,
        monotonic=lambda: float(next(clock)),
    )


@pytest.mark.parametrize(("version", "start"), [(5, "torrents/start"), (4, "torrents/resume")])
@pytest.mark.parametrize("state", ["missingFiles", "error"])
def test_a_failed_earlier_try_is_rechecked_and_started(version: int, start: str, state: str) -> None:
    fake = _Qbit([(state, 0.0)], version=version)

    _client(fake).add(b"torrent", info_hash=HASH, save_path="/x")

    assert "torrents/add" not in fake.calls
    assert fake.calls.index("torrents/recheck") < fake.calls.index(start)


def test_a_stopped_earlier_try_is_started_without_a_recheck() -> None:
    fake = _Qbit([("stoppedUP", 1.0)])

    _client(fake).add(b"torrent", info_hash=HASH, save_path="/x")

    assert "torrents/recheck" not in fake.calls
    assert "torrents/start" in fake.calls


def test_a_seeding_earlier_try_is_left_alone() -> None:
    fake = _Qbit([("stalledUP", 1.0)])

    _client(fake).add(b"torrent", info_hash=HASH, save_path="/x")

    assert not {"torrents/add", "torrents/recheck", "torrents/start"} & set(fake.calls)


def test_a_torrent_that_stays_stopped_after_forcing_is_not_seeding() -> None:
    fake = _Qbit([("pausedUP", 1.0)], version=4)

    with pytest.raises(QbittorrentError, match="pausedUP"):
        _client(fake).wait_until_seeding(HASH, wait_seconds=60)

    assert "torrents/resume" in fake.calls
    assert fake.calls.count("torrents/setForceStart") == 1


def test_a_stopped_torrent_seeds_once_forced() -> None:
    fake = _Qbit([("stoppedUP", 1.0), ("forcedUP", 1.0)])

    result = _client(fake).wait_until_seeding(HASH)

    assert result.state == "forcedUP"
    assert "torrents/start" in fake.calls


def test_a_refused_force_start_is_an_error() -> None:
    fake = _Qbit([("queuedUP", 1.0)])
    fake.force_status = 403

    with pytest.raises(QbittorrentError, match="HTTP 403"):
        _client(fake).wait_until_seeding(HASH)


@pytest.mark.parametrize(
    "good",
    ["http://192.168.1.168:8080", "http://10.0.0.5:8080", "http://127.0.0.1:8080", "https://nas.lan", "http://[::1]:8080"],
)
def test_lan_addresses_stay_allowed(good: str) -> None:
    assert validate_url(good) == good


@pytest.mark.parametrize(
    "bad",
    [
        "http://x:99999",
        "http://x:abc",
        "http://x:0",
        "http://169.254.169.254",
        "http://169.254.1.1:8080",
        "http://[fe80::1]:8080",
        "http://224.0.0.1:8080",
        "http://[ff02::1]",
        "http://0.0.0.0:8080",
        "http://[::]:8080",
    ],
)
def test_unusable_addresses_are_refused(bad: str) -> None:
    with pytest.raises(ValueError):
        validate_url(bad)
    with pytest.raises(ValueError):
        TrackerSettings(qbittorrent_url=bad)
