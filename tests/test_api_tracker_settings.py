"""A new qBittorrent address never inherits the password stored for the old one."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from bdencode.api import create_app
from bdencode.config import Settings
from bdencode.db import Database
from bdencode.tracker_settings import QBITTORRENT_PASSWORD, TrackerSettings, save_settings, settings_path

OLD = "http://192.168.1.168:8080"


@pytest.fixture
def setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[TestClient, Path, Settings]:
    source = tmp_path / "source"
    source.mkdir()
    settings = Settings(data_root=tmp_path / "data", source_roots=(source,)).validate()
    settings.create_directories()
    database = Database(settings.resolved_database_path)
    database.initialize()
    credentials = tmp_path / "creds"
    credentials.mkdir()
    (credentials / f"{QBITTORRENT_PASSWORD}.cred").write_bytes(b"encrypted")
    requests = tmp_path / "requests"
    requests.mkdir()
    monkeypatch.setenv("BDENCODE_CREDENTIAL_DIR", str(credentials))
    monkeypatch.setenv("BDENCODE_CREDENTIAL_REQUEST_DIR", str(requests))
    monkeypatch.delenv("RUNTIME_DIRECTORY", raising=False)
    save_settings(settings_path(settings.state_root), TrackerSettings(qbittorrent_url=OLD, qbittorrent_username="u"))
    return TestClient(create_app(database, settings=settings)), requests, settings


def _requests(directory: Path) -> list[dict[str, object]]:
    return [json.loads(path.read_text(encoding="utf-8")) for path in sorted(directory.iterdir())]


def _put(client: TestClient, url: str, **extra: str):
    return client.put(
        "/api/v1/system/tracker-settings",
        json={"schema_version": 1, "qbittorrent_url": url, "qbittorrent_username": "u", **extra},
    )


@pytest.mark.parametrize("url", ["http://192.168.1.169:8080", "https://192.168.1.168:8080", "http://192.168.1.168:9090"])
def test_a_new_host_clears_the_stored_password(setup, url: str) -> None:
    client, requests, _settings = setup

    assert _put(client, url).status_code == 200

    assert [(item["credential"], item["action"]) for item in _requests(requests)] == [(QBITTORRENT_PASSWORD, "delete")]


def test_the_same_host_keeps_the_password(setup) -> None:
    client, requests, _settings = setup

    assert _put(client, OLD + "/").status_code == 200

    assert _requests(requests) == []


def test_a_password_sent_with_the_new_host_replaces_the_old_one(setup) -> None:
    client, requests, settings = setup

    assert _put(client, "http://10.0.0.2:8080", qbittorrent_password="new-pw").status_code == 200

    sent = _requests(requests)
    assert [(item["credential"], item["action"], item.get("value")) for item in sent] == [
        (QBITTORRENT_PASSWORD, "set", "new-pw")
    ]
    assert "new-pw" not in settings_path(settings.state_root).read_text(encoding="utf-8")


def test_without_the_helper_the_address_is_not_changed(setup, monkeypatch: pytest.MonkeyPatch) -> None:
    client, _requests_dir, settings = setup
    monkeypatch.delenv("BDENCODE_CREDENTIAL_REQUEST_DIR")

    assert _put(client, "http://10.0.0.2:8080").status_code >= 400

    assert json.loads(settings_path(settings.state_root).read_text(encoding="utf-8"))["qbittorrent_url"] == OLD


def _stored(settings: Settings) -> TrackerSettings:
    from bdencode.tracker_settings import load_settings

    return load_settings(settings_path(settings.state_root))


def test_the_old_password_is_withheld_from_a_new_host_at_once(setup) -> None:
    """The helper deletes it only after a restart; until then it is not used."""

    client, _requests_dir, settings = setup
    assert _stored(settings).password_allowed()  # a file from before the binding
    assert _put(client, "http://192.168.1.169:8080").status_code == 200
    assert not _stored(settings).password_allowed()
    # Saving the same new address again does not lift the block.
    assert _put(client, "http://192.168.1.169:8080").status_code == 200
    assert not _stored(settings).password_allowed()
    # A password given for the new address does.
    response = client.put("/api/v1/system/tracker-credentials/qbittorrent", json={"value": "secret"})
    assert response.status_code == 202
    assert _stored(settings).password_allowed()


def test_a_password_sent_with_the_address_is_bound_to_it(setup) -> None:
    client, _requests_dir, settings = setup
    assert _put(client, "http://192.168.1.170:8080", qbittorrent_password="pw").status_code == 200
    stored = _stored(settings)
    assert stored.qbittorrent_password_for == "http://192.168.1.170:8080"
    assert stored.password_allowed()
