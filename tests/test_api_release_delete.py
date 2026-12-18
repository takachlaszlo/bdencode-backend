from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from bdencode.api import create_app
from test_operations_api import _completed_job, _metadata


def test_completed_release_delete_discards_the_seeding_stage(tmp_path: Path) -> None:
    settings, database, job_id, payload, digest = _completed_job(tmp_path)
    with TestClient(create_app(database, settings=settings)) as client:
        prepared = client.post(
            f"/api/v1/jobs/{job_id}/release-preparations",
            json={"profile_id": "example", "metadata": _metadata(payload.stem)},
        ).json()
        seeding = settings.seeding_root
        stage = seeding / prepared["id"]
        stage.mkdir(parents=True)
        (stage / payload.name).write_bytes(b"link")
        torrents = seeding / ".torrents"
        torrents.mkdir(parents=True, exist_ok=True)
        local = torrents / f"{prepared['id']}.torrent"
        site = torrents / f"{prepared['id']}.site.torrent"
        pictures = torrents / f"{prepared['id']}.pictures"
        local.write_bytes(b"d4:infod")
        site.write_bytes(b"passkey")
        pictures.mkdir()
        (pictures / "screen1.jpg").write_bytes(b"jpg")
        other = seeding / "someone-else"
        other.mkdir()

        removed = client.request(
            "DELETE",
            f"/api/v1/jobs/{job_id}/release",
            json={
                "confirmation": payload.stem,
                "expected_sha256": digest,
                "force_if_seeded": True,
                "preparation_versions": {prepared["id"]: prepared["version"]},
            },
        )
        assert removed.status_code == 204

    assert not payload.parent.exists()
    assert not stage.exists()
    assert not local.exists() and not site.exists() and not pictures.exists()
    assert other.is_dir()
