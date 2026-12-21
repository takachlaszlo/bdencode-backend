from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from bdencode import doctor
from bdencode.ai_recommendation import AIRecommendationResponse
from bdencode.api import create_app
from bdencode.config import Settings
from bdencode.db import Database, NotFoundError


def make_client(tmp_path) -> TestClient:
    return TestClient(create_app(Database(tmp_path / "api.sqlite3")))


def test_runtime_capabilities_is_fresh_and_does_not_prepare_paths(
    tmp_path, monkeypatch
):
    data_root = tmp_path / "unprepared-encode"
    source_root = tmp_path / "unprepared-storage"
    settings = Settings(
        data_root=data_root,
        source_roots=(source_root,),
    ).validate()
    database_root = tmp_path / "unprepared-state"
    database = Database(database_root / "api.sqlite3")
    calls = 0
    expected_tools = (*doctor.MANDATORY_TOOLS, *doctor.RECOMMENDED_TOOLS)

    def capability_report(names):
        nonlocal calls
        calls += 1
        assert tuple(names) == expected_tools
        return {
            "host": {
                "hostname": "test-host",
                "platform": "test-platform",
                "machine": "test-machine",
                "python": "3.test",
                "logical_cpus": 8,
            },
            "tools": {
                name: {
                    "name": name,
                    "path": f"/tools/{name}",
                    "version": f"test-call-{calls}",
                    "sha256": "0" * 64,
                    "available": True,
                }
                for name in names
            },
            "ffmpeg": {
                "encoders": sorted(doctor.MANDATORY_FFMPEG_ENCODERS),
                "filters": sorted(doctor.MANDATORY_FFMPEG_FILTERS),
                "protocols": sorted(doctor.MANDATORY_FFMPEG_PROTOCOLS),
                "bitstream_filters": sorted(doctor.MANDATORY_FFMPEG_BITSTREAM_FILTERS),
            },
        }

    monkeypatch.setattr(doctor, "capability_snapshot", capability_report)
    # The API probes the tools itself and keeps the result for ten minutes.
    import bdencode.api as api_module

    monkeypatch.setattr(api_module, "capability_snapshot", capability_report)
    monkeypatch.setattr(
        doctor,
        "_vapoursynth_plugins",
        lambda: {
            "ok": True,
            "plugins": {name: True for name in ("bs", "bwdif", "vivtc", "resize")},
            "error": None,
        },
    )
    monkeypatch.setattr(
        doctor,
        "_credential_status",
        lambda _name, **_consumer: {
            "configured": True,
            "encrypted_at_rest": True,
            "permissions_ok": True,
            "ready_for_consumer": True,
        },
    )
    monkeypatch.setattr(doctor, "_service_active", lambda _service: True)

    with TestClient(create_app(database, settings=settings)) as client:
        first = client.get("/api/v1/runtime-capabilities")
        second = client.get("/api/v1/runtime-capabilities")

    assert first.status_code == 200
    assert second.status_code == 200
    # One probe (warm-up at start) serves both reads; the rest is read fresh.
    assert calls == 1
    first_report = first.json()
    second_report = second.json()
    data_status = first_report["paths"]["data"]
    assert data_status["path"] == str(data_root)
    assert data_status["exists"] is False
    assert data_status["readable"] is False
    assert data_status["root_writable"] is False
    assert data_status["writable"] is False
    assert data_status["ok"] is False
    assert set(data_status["required_writable_paths"]) == {
        "state",
        "jobs",
        "completed",
        "release_kits",
        "cache",
        "updates",
    }
    assert first_report["vapoursynth"]["ok"] is True
    assert isinstance(first_report["warnings"], list)
    assert first_report["database"]["schema_version"] is None
    assert "database is not initialized" in first_report["warnings"]
    # Without the FFmpeg filter the standalone VMAF CLI runs: information,
    # not a warning, so it stays out of ``warnings``.
    assert doctor.LIBVMAF_STANDALONE_NOTICE not in first_report["warnings"]
    assert {"severity": "info", "message": doctor.LIBVMAF_STANDALONE_NOTICE} in first_report[
        "notices"
    ]
    assert {
        "severity": "warning",
        "message": "database is not initialized",
    } in first_report["notices"]
    assert [
        item["message"]
        for item in first_report["notices"]
        if item["severity"] == "warning"
    ] == first_report["warnings"]
    assert set(first_report["tools"]) == set(expected_tools)
    assert "tsMuxeR" not in first_report["tools"]
    assert "whisper-cli" not in first_report["tools"]
    assert first_report["tools"]["ffmpeg"]["version"] == "test-call-1"
    assert second_report["tools"]["ffmpeg"]["version"] == "test-call-1"
    assert not data_root.exists()
    assert not source_root.exists()
    assert not database_root.exists()


def scan_result(
    *,
    warnings: list[str] | None = None,
    incomplete_color: bool = False,
) -> dict[str, object]:
    return {
        "source": "/storage/Film",
        "disc_kind": "bd",
        "content_kind": "film",
        "playlists": [
            {
                "playlist_id": "00001",
                "duration_seconds": 7200.0,
                "chapters": [],
                "segments": [],
                "streams": [
                    {
                        "id": "video:4113",
                        "index": 0,
                        "pid": 4113,
                        "kind": "video",
                        "codec": "h264",
                        "roles": [],
                        "video": {
                            "codec": "avc",
                            "width": 1920,
                            "height": 1080,
                            "frame_rate": "24000/1001",
                            "field_order": "progressive",
                            "bit_depth": 8,
                            "pixel_format": "yuv420p",
                            "color_primaries": None if incomplete_color else "bt709",
                            "color_transfer": None if incomplete_color else "bt709",
                            "color_matrix": None if incomplete_color else "bt709",
                            "color_range": None if incomplete_color else "limited",
                            "chroma_location": "left",
                        },
                    }
                ],
                "angle_count": 1,
            }
        ],
        "capabilities": {},
        "fingerprint": "scan-fingerprint",
        "warnings": warnings or [],
    }


def awaiting_selection_job(
    client: TestClient,
    *,
    warnings: list[str] | None = None,
    incomplete_color: bool = False,
):
    job = client.post(
        "/api/v1/jobs", json={"source_path": "/storage/Film", "name": "Film"}
    ).json()
    client.post("/api/v1/jobs/claim-next")
    scan = client.post("/api/v1/scans", json={"job_id": job["id"]}).json()
    response = client.patch(
        f"/api/v1/scans/{scan['id']}",
        json={
            "status": "AWAITING_SELECTION",
            "result": scan_result(warnings=warnings, incomplete_color=incomplete_color),
        },
    )
    assert response.status_code == 200
    return client.get(f"/api/v1/jobs/{job['id']}").json()


def valid_selection() -> dict[str, object]:
    return {
        "playlist_id": "1.mpls",
        "angle": 1,
        "output_name": "Film.1080p.BluRay.x264.mkv",
        "video": {
            "detail_level": "advanced",
            "temporal_filter": "progressive",
            "crop": {"left": 0, "top": 138, "right": 0, "bottom": 138},
            "settings": {"crf": 17.5, "preset": "slow"},
        },
        "tracks": [],
        "upload_images": False,
    }


def test_ai_recommendation_uses_selected_scan_playlist_and_requires_confirmation(
    tmp_path,
):
    class FakeRecommender:
        context = None

        def status(self):
            return {
                "provider": "openai",
                "configured": True,
                "model": "gpt-test",
                "structured_output": True,
                "requires_operator_confirmation": True,
            }

        def recommend(self, context, provider=None):
            self.context = context
            return AIRecommendationResponse(
                model="gpt-test",
                settings={"encoder": "x264", "crf": 16.5, "preset": "slower"},
                temporal_filter="progressive",
                summary="Magas minőségű filmes javaslat.",
                rationale=["A scan progresszív 1080p forrást mutat."],
                warnings=["A célméret CRF mellett csak tájékoztató."],
                confidence=0.9,
            )

    recommender = FakeRecommender()
    with TestClient(
        create_app(
            Database(tmp_path / "ai-api.sqlite3"),
            ai_recommender=recommender,
        )
    ) as client:
        job = awaiting_selection_job(client)
        status = client.get("/api/v1/ai-recommendation/status")
        response = client.post(
            f"/api/v1/jobs/{job['id']}/ai-recommendation",
            json={
                "playlist_id": "00001",
                "detail_level": "advanced",
                "quality_priority": "maximum",
                "target_size_gib": 12.5,
                "genre": "film noir",
                "prompt": "A filmszemcse maradjon meg.",
            },
        )

    assert status.status_code == 200
    assert status.json()["configured"] is True
    assert response.status_code == 200
    payload = response.json()
    assert payload["settings"]["crf"] == 16.5
    assert payload["requires_operator_confirmation"] is True
    assert recommender.context.encoder.value == "x264"
    assert recommender.context.detail_level.value == "advanced"
    assert recommender.context.scan_facts["video"]["width"] == 1920
    assert "source" not in recommender.context.scan_facts


def test_health_capabilities_and_job_flow(tmp_path):
    with make_client(tmp_path) as client:
        capabilities = client.get("/api/v1/capabilities")
        assert capabilities.status_code == 200
        assert capabilities.json()["backend_version"] == "4.3.15"
        assert capabilities.json()["constraints"]["max_active_jobs"] == 1
        assert capabilities.json()["output_video_codecs"] == ["x264", "x265"]
        assert capabilities.json()["audio_actions"] == [
            "copy",
            "flac",
            "flac16",
            "ac3",
            "eac3",
            "dts",
            "omit",
        ]
        assert (
            capabilities.json()["constraints"]["audio_transcode_presets"]["dts"][
                "bitrate_kbps"
            ]
            == 1536
        )

        first = client.post(
            "/api/v1/jobs",
            json={"source_path": "/storage/Film/BDMV", "name": "Film"},
        )
        second = client.post(
            "/api/v1/jobs",
            json={"source_path": "/storage/Concert/BDMV", "name": "Concert"},
        )
        assert first.status_code == second.status_code == 201

        health = client.get("/api/v1/health").json()
        assert health["queued_jobs"] == 2
        assert health["ready_jobs"] == 0
        assert health["active_job_id"] is None
        assert health["preparing_job_id"] is None

        claimed = client.post("/api/v1/jobs/claim-next").json()
        job = claimed["job"]
        assert job["state"] == "SCANNING"
        blocked = client.post("/api/v1/jobs/claim-next").json()
        assert blocked["job"] is None
        assert blocked["blocked_by"]["id"] == job["id"]

        health = client.get("/api/v1/health").json()
        assert health["active_job_id"] is None
        assert health["preparing_job_id"] == job["id"]

        invalid = client.post(
            f"/api/v1/jobs/{job['id']}/transition", json={"state": "ENCODING"}
        )
        assert invalid.status_code == 409
        assert invalid.json()["current_state"] == "SCANNING"


def test_progress_endpoint_honors_expected_state_and_event_control(tmp_path):
    with make_client(tmp_path) as client:
        job = client.post(
            "/api/v1/jobs",
            json={"source_path": "/storage/Film", "name": "Progress Film"},
        ).json()
        client.post("/api/v1/jobs/claim-next")
        for state in ("READY", "ENCODING"):
            response = client.post(
                f"/api/v1/jobs/{job['id']}/transition", json={"state": state}
            )
            assert response.status_code == 200
        before = len(
            client.get("/api/v1/events", params={"job_id": job["id"]}).json()["items"]
        )

        updated = client.post(
            f"/api/v1/jobs/{job['id']}/progress",
            json={
                "progress": 0.5,
                "message": "Encoding video: 55.6%",
                "expected_state": "ENCODING",
                "emit_event": False,
            },
        )
        assert updated.status_code == 200
        assert updated.json()["progress"] == 0.5
        after = len(
            client.get("/api/v1/events", params={"job_id": job["id"]}).json()["items"]
        )
        assert after == before

        client.post(f"/api/v1/jobs/{job['id']}/transition", json={"state": "MUXING"})
        late = client.post(
            f"/api/v1/jobs/{job['id']}/progress",
            json={"progress": 0.9, "expected_state": "ENCODING"},
        )
        assert late.status_code == 409
        assert late.json()["current_state"] == "MUXING"


def test_failed_job_retry_endpoint_restores_provenance_stage(tmp_path):
    with make_client(tmp_path) as client:
        job = client.post(
            "/api/v1/jobs",
            json={"source_path": "/storage/Film", "name": "Retry Film"},
        ).json()
        client.post("/api/v1/jobs/claim-next")
        for state in ("READY", "ENCODING", "MUXING"):
            response = client.post(
                f"/api/v1/jobs/{job['id']}/transition", json={"state": state}
            )
            assert response.status_code == 200
        failed = client.post(
            f"/api/v1/jobs/{job['id']}/transition",
            json={"state": "FAILED", "message": "mkvmerge failed"},
        ).json()

        stale = client.post(
            f"/api/v1/jobs/{job['id']}/retry",
            json={"expected_version": failed["version"] + 1},
        )
        assert stale.status_code == 409
        assert "expected" in stale.json()["detail"]

        response = client.post(f"/api/v1/jobs/{job['id']}/retry")

        assert response.status_code == 200
        retried = response.json()
        assert retried["state"] == "MUXING"
        assert retried["resume_state"] is None
        assert retried["error"] is None
        assert retried["progress"] == 0.78
        assert retried["finished_at"] is None
        assert retried["version"] == failed["version"] + 1
        assert retried["status_message"] == "retrying failed MUXING stage"
        events = client.get("/api/v1/events", params={"job_id": job["id"]}).json()[
            "items"
        ]
        assert events[-1]["kind"] == "job.retry"
        assert events[-1]["state_from"] == "FAILED"
        assert events[-1]["state_to"] == "MUXING"

        repeated = client.post(f"/api/v1/jobs/{job['id']}/retry")
        assert repeated.status_code == 409
        assert repeated.json()["current_state"] == "MUXING"


def test_failed_job_retry_endpoint_reports_active_blocker(tmp_path):
    with make_client(tmp_path) as client:
        failed_job = client.post(
            "/api/v1/jobs",
            json={"source_path": "/storage/Failed", "name": "Failed"},
        ).json()
        client.post("/api/v1/jobs/claim-next")
        for state in ("READY", "ENCODING", "MUXING", "FAILED"):
            response = client.post(
                f"/api/v1/jobs/{failed_job['id']}/transition",
                json={"state": state},
            )
            assert response.status_code == 200
        blocker = client.post(
            "/api/v1/jobs",
            json={"source_path": "/storage/Blocker", "name": "Blocker"},
        ).json()
        claimed = client.post("/api/v1/jobs/claim-next").json()["job"]
        assert claimed["id"] == blocker["id"]
        for state in ("READY", "ENCODING"):
            response = client.post(
                f"/api/v1/jobs/{blocker['id']}/transition",
                json={"state": state},
            )
            assert response.status_code == 200

        response = client.post(f"/api/v1/jobs/{failed_job['id']}/retry")

        assert response.status_code == 409
        problem = response.json()
        assert problem["active_job"]["id"] == blocker["id"]
        unchanged = client.get(f"/api/v1/jobs/{failed_job['id']}").json()
        assert unchanged["state"] == "FAILED"


def test_failed_job_retry_endpoint_rejects_unsafe_failure_stage(tmp_path):
    with make_client(tmp_path) as client:
        job = client.post("/api/v1/jobs", json={"source_path": "/storage/Film"}).json()
        client.post("/api/v1/jobs/claim-next")
        failed = client.post(
            f"/api/v1/jobs/{job['id']}/transition",
            json={"state": "FAILED", "message": "scan failed"},
        )
        assert failed.status_code == 200

        response = client.post(f"/api/v1/jobs/{job['id']}/retry")

        assert response.status_code == 409
        assert response.json()["current_state"] == "FAILED"
        assert "not safely retryable" in response.json()["detail"]


def test_cancelled_restart_and_permanent_delete_remove_entire_workspace(tmp_path):
    source_root = tmp_path / "storage"
    source = source_root / "Film"
    source.mkdir(parents=True)
    settings = Settings(
        data_root=tmp_path / "encode",
        source_roots=(source_root,),
    ).validate()
    settings.create_directories()
    database = Database(settings.resolved_database_path)

    with TestClient(create_app(database, settings=settings)) as client:
        job = client.post(
            "/api/v1/jobs", json={"source_path": str(source), "name": "Film"}
        ).json()
        cancelled = client.delete(f"/api/v1/jobs/{job['id']}").json()
        restarted = client.post(
            f"/api/v1/jobs/{job['id']}/restart",
            json={"expected_version": cancelled["version"]},
        )
        assert restarted.status_code == 200
        assert restarted.json()["state"] == "QUEUED"

        cancelled_again = client.delete(f"/api/v1/jobs/{job['id']}").json()
        workspace = settings.job_root(job["id"])
        (workspace / "work" / "cache").mkdir(parents=True)
        (workspace / "logs").mkdir()
        (workspace / "work" / "cache" / "partial.bin").write_bytes(b"temporary")
        (workspace / "logs" / "encode.log").write_text("log", encoding="utf-8")

        stale = client.delete(
            f"/api/v1/jobs/{job['id']}/purge",
            params={"expected_version": cancelled_again["version"] + 1},
        )
        assert stale.status_code == 409
        assert workspace.exists()

        deleted = client.delete(
            f"/api/v1/jobs/{job['id']}/purge",
            params={"expected_version": cancelled_again["version"]},
        )
        assert deleted.status_code == 204
        assert not workspace.exists()
        with pytest.raises(NotFoundError):
            database.get_job(job["id"])


def test_scan_selection_artifact_and_event_endpoints(tmp_path):
    with make_client(tmp_path) as client:
        job = client.post(
            "/api/v1/jobs", json={"source_path": "/storage/Series/BDMV"}
        ).json()
        client.post("/api/v1/jobs/claim-next")

        scan = client.post("/api/v1/scans", json={"job_id": job["id"]})
        assert scan.status_code == 201
        scan = scan.json()
        updated = client.patch(
            f"/api/v1/scans/{scan['id']}",
            json={
                "status": "AWAITING_SELECTION",
                "result": {"episodes": ["00001.mpls", "00002.mpls"]},
            },
        )
        assert updated.status_code == 200
        assert (
            client.get(f"/api/v1/jobs/{job['id']}").json()["state"]
            == "AWAITING_SELECTION"
        )

        selected = client.post(
            f"/api/v1/jobs/{job['id']}/selection",
            json={"selection": {"playlists": ["00001.mpls", "00002.mpls"]}},
        )
        assert selected.status_code == 200
        assert selected.json()["state"] == "READY"

        artifact = client.post(
            "/api/v1/artifacts",
            json={
                "job_id": job["id"],
                "scan_id": scan["id"],
                "kind": "SPECTROGRAM",
                "name": "audio-source.png",
                "path": "/home/accofil/encode/jobs/id/comparison/audio-source.png",
                "mime_type": "image/png",
                "sha256": "b" * 64,
            },
        )
        assert artifact.status_code == 201
        listed = client.get("/api/v1/artifacts", params={"job_id": job["id"]}).json()
        assert listed["items"][0]["kind"] == "SPECTROGRAM"

        custom_event = client.post(
            "/api/v1/events",
            json={"job_id": job["id"], "kind": "worker.note", "payload": {"pid": 42}},
        )
        assert custom_event.status_code == 201
        events = client.get("/api/v1/events", params={"job_id": job["id"]}).json()
        assert events["after_id"] == events["items"][-1]["id"]
        assert any(item["kind"] == "worker.note" for item in events["items"])


def test_unknown_resources_return_404(tmp_path):
    with make_client(tmp_path) as client:
        response = client.get("/api/v1/jobs/does-not-exist")
        assert response.status_code == 404


def test_png_artifact_content_is_inline_for_comparison_viewer(tmp_path):
    png = tmp_path / "comparison.png"
    png.write_bytes(b"not-a-real-png-but-the-api-does-not-decode-artifacts")

    with make_client(tmp_path) as client:
        job = client.post(
            "/api/v1/jobs", json={"source_path": "/storage/Film", "name": "Film"}
        ).json()
        artifact = client.post(
            "/api/v1/artifacts",
            json={
                "job_id": job["id"],
                "kind": "VIDEO_COMPARISON",
                "name": png.name,
                "path": str(png),
                "mime_type": "image/png",
            },
        ).json()

        response = client.get(f"/api/v1/artifacts/{artifact['id']}/content")

        assert response.status_code == 200
        assert response.content == png.read_bytes()
        assert response.headers["content-disposition"].startswith("inline;")
        assert response.headers["x-content-type-options"] == "nosniff"


def test_selection_validation_returns_effective_plan_without_mutating_job(tmp_path):
    with make_client(tmp_path) as client:
        job = awaiting_selection_job(client, warnings=["scanner advisory"])
        events_before = client.get(
            "/api/v1/events", params={"job_id": job["id"]}
        ).json()

        response = client.post(
            f"/api/v1/jobs/{job['id']}/selection/validate",
            json={
                "selection": valid_selection(),
                "expected_version": job["version"],
            },
        )

        assert response.status_code == 200
        preview = response.json()
        assert preview["valid"] is True
        assert preview["playlist_id"] == "00001"
        assert preview["encoder"] == "x264"
        assert preview["settings"]["crf"] == 17.5
        assert preview["settings"]["color"] == {
            "primaries": "bt709",
            "transfer": "bt709",
            "matrix": "bt709",
            "range": "limited",
            "chroma_location": "left",
        }
        assert preview["crop"] == {"left": 0, "top": 138, "right": 0, "bottom": 138}
        assert preview["temporal_filter"] == "progressive"
        assert preview["ffmpeg_video_args"][:2] == ["-c:v", "libx264"]
        assert preview["advisory_warnings"] == ["scanner advisory"]

        unchanged = client.get(f"/api/v1/jobs/{job['id']}").json()
        assert unchanged["state"] == "AWAITING_SELECTION"
        assert unchanged["selection"] is None
        assert unchanged["version"] == job["version"]
        events_after = client.get("/api/v1/events", params={"job_id": job["id"]}).json()
        assert events_after == events_before


def test_selection_validation_reports_automatic_crf_search(tmp_path):
    with make_client(tmp_path) as client:
        job = awaiting_selection_job(client, warnings=[])
        selection = valid_selection()
        selection["video"]["auto_crf"] = {"enabled": True, "target_vmaf": 94.5}

        response = client.post(
            f"/api/v1/jobs/{job['id']}/selection/validate",
            json={"selection": selection, "expected_version": job["version"]},
        )

        assert response.status_code == 200
        warnings = response.json()["advisory_warnings"]
        assert any("Automatic CRF search" in item and "94.5" in item for item in warnings)

        selection["video"]["auto_crf"]["target_vmaf"] = 40
        rejected = client.post(
            f"/api/v1/jobs/{job['id']}/selection/validate",
            json={"selection": selection, "expected_version": job["version"]},
        )
        assert rejected.status_code in {400, 422}
        assert "automatic CRF" in rejected.text

        capabilities = client.get("/api/v1/capabilities").json()["constraints"]
        assert capabilities["auto_crf"] is True
        assert capabilities["auto_crf_defaults"]["target_vmaf"] == 95.0


def test_selection_validation_rejects_invalid_selection_without_mutation(tmp_path):
    with make_client(tmp_path) as client:
        job = awaiting_selection_job(client)
        selection = valid_selection()
        selection["video"]["crop"]["top"] = 137

        response = client.post(
            f"/api/v1/jobs/{job['id']}/selection/validate",
            json={"selection": selection},
        )

        assert response.status_code == 422
        assert "crop" in response.json()["detail"]
        unchanged = client.get(f"/api/v1/jobs/{job['id']}").json()
        assert unchanged["state"] == "AWAITING_SELECTION"
        assert unchanged["selection"] is None
        assert unchanged["version"] == job["version"]


def test_selection_validation_explains_and_accepts_color_confirmation(tmp_path):
    with make_client(tmp_path) as client:
        job = awaiting_selection_job(client, incomplete_color=True)
        selection = valid_selection()

        response = client.post(
            f"/api/v1/jobs/{job['id']}/selection/validate",
            json={"selection": selection},
        )

        assert response.status_code == 422
        problem = response.json()
        assert problem["code"] == "source_color_confirmation_required"
        assert problem["context"]["playlist_id"] == "00001"
        assert problem["context"]["missing_fields"] == [
            "primaries",
            "transfer",
            "matrix",
            "range",
        ]
        assert problem["context"]["blocking_fields"] == [
            "primaries",
            "transfer",
            "matrix",
        ]
        assert problem["context"]["confirmation_field"] == (
            "selection.video.settings.color"
        )
        assert problem["context"]["safe_defaults"] == {"range": "limited"}
        assert problem["context"]["suggested"] == {
            "primaries": "bt709",
            "transfer": "bt709",
            "matrix": "bt709",
            "range": "limited",
            "chroma_location": "left",
        }

        selection["video"]["settings"]["color"] = problem["context"]["suggested"]
        confirmed = client.post(
            f"/api/v1/jobs/{job['id']}/selection/validate",
            json={"selection": selection},
        )

        assert confirmed.status_code == 200
        assert confirmed.json()["settings"]["color"] == problem["context"]["suggested"]


def test_selection_validation_requires_successful_scan(tmp_path):
    with make_client(tmp_path) as client:
        job = client.post("/api/v1/jobs", json={"source_path": "/storage/Film"}).json()
        claimed = client.post("/api/v1/jobs/claim-next").json()["job"]
        client.post("/api/v1/scans", json={"job_id": job["id"]})
        awaiting = client.post(
            f"/api/v1/jobs/{job['id']}/transition",
            json={"state": "AWAITING_SELECTION"},
        )
        assert claimed["state"] == "SCANNING"
        assert awaiting.status_code == 200

        response = client.post(
            f"/api/v1/jobs/{job['id']}/selection/validate",
            json={"selection": valid_selection()},
        )

        assert response.status_code == 409
        assert response.json()["current_state"] == "AWAITING_SELECTION"
        assert "no successful scan" in response.json()["detail"]


def test_restart_can_reopen_the_saved_settings_for_changes(tmp_path):
    database = Database(tmp_path / "reconfigure.sqlite3")
    with TestClient(create_app(database)) as client:
        job = awaiting_selection_job(client)
        database.set_selection(job["id"], {"playlist_id": "00001", "tracks": []})
        cancelled = client.delete(f"/api/v1/jobs/{job['id']}").json()
        assert cancelled["state"] == "CANCELLED"

        reopened = client.post(
            f"/api/v1/jobs/{job['id']}/restart",
            json={"expected_version": cancelled["version"], "reconfigure": True},
        )

    assert reopened.status_code == 200
    body = reopened.json()
    assert body["state"] == "AWAITING_SELECTION"
    assert body["selection"]["playlist_id"] == "00001"


def test_the_system_page_probes_the_installed_tools_only_once(tmp_path, monkeypatch):
    """The probe starts every tool and hashes its binary: slow disks need the cache."""

    import bdencode.api as api_module

    calls: list[int] = []
    real = api_module.capability_snapshot

    def counted(names=None):
        calls.append(1)
        return real(names)

    monkeypatch.setattr(api_module, "capability_snapshot", counted)
    source = tmp_path / "source"
    source.mkdir()
    settings = Settings(data_root=tmp_path / "data", source_roots=(source,)).validate()
    settings.create_directories()
    client = TestClient(create_app(Database(tmp_path / "state.sqlite3"), settings=settings))

    first = client.get("/api/v1/runtime-capabilities")
    second = client.get("/api/v1/runtime-capabilities")

    assert first.status_code == second.status_code == 200
    assert first.json()["tools"] == second.json()["tools"]
    # The warm-up at start and the requests share one probe.
    assert len(calls) == 1


def test_health_reports_the_worker_and_the_free_disk_space(tmp_path, monkeypatch):
    """A stopped worker or a nearly full disk must show on the page, not as a stuck job."""

    import bdencode.api as api_module

    calls: list[str] = []

    def stopped(service: str) -> bool:
        calls.append(service)
        return False

    monkeypatch.setattr(api_module, "_service_active", stopped)
    source = tmp_path / "source"
    source.mkdir()
    settings = Settings(data_root=tmp_path / "data", source_roots=(source,)).validate()
    settings.create_directories()
    client = TestClient(create_app(Database(tmp_path / "state.sqlite3"), settings=settings))

    first = client.get("/api/v1/health").json()
    second = client.get("/api/v1/health").json()

    assert first["worker_active"] is False and second["worker_active"] is False
    assert calls == ["bdencode-worker.service"]  # the page polls often: systemd is asked once
    assert first["disk_total_bytes"] >= first["disk_free_bytes"] > 0


def _remux_job(client: TestClient):
    job = client.post(
        "/api/v1/jobs", json={"source_path": "/storage/Film", "name": "Film"}
    ).json()
    client.post("/api/v1/jobs/claim-next")
    scan = client.post("/api/v1/scans", json={"job_id": job["id"]}).json()
    result = scan_result()
    result["playlists"][0]["streams"].append(
        {
            "id": "audio:4352",
            "index": 1,
            "pid": 4352,
            "kind": "audio",
            "codec": "dts",
            "codec_profile": "DTS-HD MA",
            "channels": 6,
            "sample_rate": 48000,
            "bit_depth": 24,
            "roles": [],
        }
    )
    response = client.patch(
        f"/api/v1/scans/{scan['id']}",
        json={"status": "AWAITING_SELECTION", "result": result},
    )
    assert response.status_code == 200
    return client.get(f"/api/v1/jobs/{job['id']}").json()


def _remux_selection() -> dict[str, object]:
    return {
        "schema_version": 2,
        "mode": "remux",
        "playlist_id": "00001",
        "angle": 1,
        "output_name": "Film.2020.1080p.BluRay.REMUX.AVC.DTS-HD.MA.5.1-TAG",
        "tracks": [{"stream_id": "audio:4352", "action": "copy", "language": "eng"}],
        "upload_images": False,
        "tracker_profile": "aither",
    }


def test_a_remux_selection_validates_without_encoder_settings(tmp_path, monkeypatch):
    import bdencode.api as api_module

    monkeypatch.setattr(
        api_module,
        "remux_support",
        lambda: {"available": True, "eac3to": True, "wine": True, "uhd": False},
    )
    with make_client(tmp_path) as client:
        job = _remux_job(client)
        response = client.post(
            f"/api/v1/jobs/{job['id']}/selection/validate",
            json={"selection": _remux_selection(), "expected_version": job["version"]},
        )

        assert response.status_code == 200, response.text
        preview = response.json()
        assert preview["mode"] == "remux"
        assert preview["encoder"] == "remux"
        assert preview["settings"] == {}
        assert preview["ffmpeg_video_args"] == []
        capabilities = client.get("/api/v1/capabilities").json()["constraints"]
        assert capabilities["remux"]["available"] is True

        wrong = _remux_selection()
        wrong["output_name"] = "Film.2020.1080p.BluRay.DTS-HD.MA.5.1.x264-TAG"
        advised = client.post(
            f"/api/v1/jobs/{job['id']}/selection/validate",
            json={"selection": wrong, "expected_version": job["version"]},
        )
        # 4.2.1: a name off the rules is advice, not a refusal.
        assert advised.status_code == 200, advised.text
        warnings = advised.json()["advisory_warnings"]
        assert any("clean remux name" in item for item in warnings)


def test_a_host_without_eac3to_cannot_validate_a_remux(tmp_path, monkeypatch):
    import bdencode.api as api_module

    monkeypatch.setattr(
        api_module,
        "remux_support",
        lambda: {"available": False, "eac3to": False, "wine": False, "uhd": False},
    )
    with make_client(tmp_path) as client:
        job = _remux_job(client)
        response = client.post(
            f"/api/v1/jobs/{job['id']}/selection/validate",
            json={"selection": _remux_selection(), "expected_version": job["version"]},
        )

        assert response.status_code in {400, 409, 422}
        assert "remux_unavailable" in response.text


def _completed_job_with_selection(database: Database, client: TestClient) -> dict:
    job = awaiting_selection_job(client)
    database.set_selection(job["id"], {"playlist_id": "00001", "tracks": []})
    with database._write() as connection:
        connection.execute(
            "UPDATE jobs SET state = 'COMPLETED', settings_json = ? WHERE id = ?",
            (json.dumps({"purpose": "encode", "detail_level": "advanced"}), job["id"]),
        )
    return client.get(f"/api/v1/jobs/{job['id']}").json()


def test_a_finished_job_loads_again_as_a_new_job_with_its_settings(tmp_path):
    database = Database(tmp_path / "reload.sqlite3")
    with TestClient(create_app(database)) as client:
        finished = _completed_job_with_selection(database, client)

        response = client.post(
            f"/api/v1/jobs/{finished['id']}/reload",
            json={"mode": "same", "expected_version": finished["version"]},
        )
        unchanged = client.get(f"/api/v1/jobs/{finished['id']}").json()

    assert response.status_code == 201
    body = response.json()
    assert body["id"] != finished["id"]
    assert body["state"] == "QUEUED"
    assert body["source_path"] == finished["source_path"]
    assert body["name"] == finished["name"]
    assert body["selection"] is None
    assert body["settings"]["detail_level"] == "advanced"
    reload = body["settings"]["reload"]
    assert reload["mode"] == "same"
    assert reload["from_job_id"] == finished["id"]
    assert reload["selection"]["playlist_id"] == "00001"
    # No measurements to evaluate here: no suggestion, and none applied.
    assert reload["suggestions"] == []
    assert reload["evaluation"] is None
    assert unchanged["state"] == "COMPLETED"
    assert unchanged["version"] == finished["version"]


def test_a_clean_reload_keeps_only_what_identifies_the_job(tmp_path):
    database = Database(tmp_path / "reload-clean.sqlite3")
    with TestClient(create_app(database)) as client:
        finished = _completed_job_with_selection(database, client)

        response = client.post(
            f"/api/v1/jobs/{finished['id']}/reload", json={"mode": "clean"}
        )

    assert response.status_code == 201
    settings = response.json()["settings"]
    assert settings == {
        "purpose": "encode",
        "reload": {
            "from_job_id": finished["id"],
            "from_name": finished["name"],
            "mode": "clean",
        },
    }


def test_only_a_finished_job_can_be_loaded_again(tmp_path):
    database = Database(tmp_path / "reload-state.sqlite3")
    with TestClient(create_app(database)) as client:
        job = awaiting_selection_job(client)
        refused = client.post(f"/api/v1/jobs/{job['id']}/reload", json={"mode": "same"})
        finished = _completed_job_with_selection(database, client)
        stale = client.post(
            f"/api/v1/jobs/{finished['id']}/reload",
            json={"mode": "same", "expected_version": finished["version"] + 1},
        )
        unknown_mode = client.post(
            f"/api/v1/jobs/{finished['id']}/reload", json={"mode": "tweak"}
        )

    assert refused.status_code == 409
    assert stale.status_code == 409
    assert unknown_mode.status_code == 422
