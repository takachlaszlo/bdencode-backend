from __future__ import annotations

import json
import os
from typing import Any

import bdencode.worker as worker_module
from bdencode.models import JobState
from bdencode.queue import JobQueue
from bdencode.worker import JobPaths

from test_worker import (  # noqa: F401
    FakeRunner,
    _enqueue,
    _is_integrity_decode,
    _prepare_encoding,
    _selection,
    context,
)


def _line(t: float, width: int, height: int, x: int, y: int) -> str:
    return (
        f"[Parsed_cropdetect_0 @ 0x1] x1:{x} x2:{x + width - 1} y1:{y} "
        f"y2:{y + height - 1} w:{width} h:{height} x:{x} y:{y} pts:{int(t * 1000)} "
        f"t:{t:.6f} limit:0.094000 crop={width}:{height}:{x}:{y}"
    )


def _crop_scans(runner) -> list[tuple[str, ...]]:
    return [
        tuple(os.fspath(item) for item in command)
        for command in runner.commands
        if any("cropdetect=" in os.fspath(item) for item in command)
        and not _is_integrity_decode(command)
    ]


def _ready_job(context):
    database, _settings, scan, _scanner, _runner, worker = context
    job = _enqueue(database, scan.source)
    claimed = JobQueue(database).claim_next()
    assert claimed is not None
    worker.process_one_stage(claimed)
    return job, database.set_selection(job.id, _selection())


def _write_crop_logs(runner, *, keyframes: str, full: str) -> None:
    """Fake cropdetect output: ``keyframes`` for the keyframe scan, ``full`` otherwise."""

    real_run = runner.run

    def run(*args: Any, **kwargs: Any) -> None:
        real_run(*args, **kwargs)
        command = tuple(os.fspath(item) for item in args[0])
        stderr_path = kwargs.get("stderr_path")
        if stderr_path is None or not any("cropdetect=" in item for item in command):
            return
        runner._write(stderr_path, keyframes if "-skip_frame" in command else full)

    runner.run = run  # type: ignore[method-assign]


def test_preparation_scans_only_the_keyframes(context) -> None:
    _database, settings, _scan, _scanner, runner, _worker = context
    job, _encoding = _prepare_encoding(context)
    paths = JobPaths.create(settings, job.id)

    (scan,) = _crop_scans(runner)
    assert scan[scan.index("-skip_frame") + 1] == "nokey"
    report = json.loads((paths.analysis / "crop-policy.json").read_text("utf-8"))
    assert report["status"] == "passed"
    assert report["scan"] == "keyframes"
    assert (paths.logs / "crop-detect-keyframes.log").is_file()


def _real_runner_path(context, monkeypatch, *, gpu: bool) -> None:
    """Let the fake runner take the real-runner path (GPU probe and parallel scans)."""

    _database, _settings, _scan, _scanner, runner, _worker = context
    monkeypatch.setattr(worker_module, "CommandRunner", FakeRunner)
    monkeypatch.setattr(worker_module, "cuda_decode_available", lambda: gpu)
    monkeypatch.setattr(worker_module, "CROP_SCAN_SEGMENTS", 4)
    runner.set_interrupt_requested = lambda _callback: runner  # type: ignore[attr-defined]
    real_run = runner.run

    def run(argv, **kwargs):
        kwargs.pop("interrupt_requested", None)
        kwargs.pop("progress_probe", None)
        return real_run(argv, **kwargs)

    runner.run = run  # type: ignore[method-assign]


def test_with_a_gpu_the_keyframes_are_decoded_there_in_one_pass(context, monkeypatch) -> None:
    _database, _settings, _scan, _scanner, runner, _worker = context
    _real_runner_path(context, monkeypatch, gpu=True)

    _prepare_encoding(context)

    (scan,) = _crop_scans(runner)
    assert scan[scan.index("-hwaccel") + 1] == "cuda"
    assert "-skip_frame" in scan and "-ss" not in scan


def test_without_a_gpu_the_cpu_scans_time_ranges_side_by_side(context, monkeypatch) -> None:
    _database, settings, _scan, _scanner, runner, _worker = context
    _real_runner_path(context, monkeypatch, gpu=False)

    job, _encoding = _prepare_encoding(context)

    scans = _crop_scans(runner)
    assert len(scans) == 4
    assert all("-hwaccel" not in scan and "-skip_frame" in scan for scan in scans)
    starts = sorted(float(scan[scan.index("-ss") + 1]) for scan in scans)
    assert starts[0] == 0 and len(set(starts)) == 4
    paths = JobPaths.create(settings, job.id)
    # The ranges' logs become one log; the parts are removed.
    combined = (paths.logs / "crop-detect-keyframes.log").read_text("utf-8")
    assert combined.count("crop=") == 4 * 30
    assert not list(paths.logs.glob("crop-detect-keyframes-*.log"))


def test_a_short_title_gets_at_least_a_minute_per_range(context, monkeypatch) -> None:
    _database, settings, _scan, _scanner, runner, worker = context
    _real_runner_path(context, monkeypatch, gpu=False)
    job, _encoding = _prepare_encoding(context)
    paths = JobPaths.create(settings, job.id)
    before = len(_crop_scans(runner))

    worker._run_keyframe_crop_scan(paths, paths.logs / "short-title.log", 150.0)

    assert len(_crop_scans(runner)[before:]) == 2


def test_too_few_keyframes_fall_back_to_scanning_every_frame(context) -> None:
    _database, settings, _scan, _scanner, runner, worker = context
    job, ready = _ready_job(context)
    sparse = "".join(_line(t * 10, 1920, 804, 0, 138) + "\n" for t in range(5))
    dense = "".join(_line(t, 1920, 804, 0, 138) + "\n" for t in range(60))
    _write_crop_logs(runner, keyframes=sparse, full=dense)
    paths = JobPaths.create(settings, job.id)

    worker._prepare(ready, paths, advance=False)

    keyframe_scan, full_scan = _crop_scans(runner)
    assert "-skip_frame" in keyframe_scan
    assert "-skip_frame" not in full_scan
    report = json.loads((paths.analysis / "crop-policy.json").read_text("utf-8"))
    assert report["scan"] == "full"
    assert report["decision"]["requested"]["top"] == 138


def _border_lines(*counts: tuple[int, int, int]) -> list[str]:
    """Per-frame lines at 24 fps: (frames, top border, bottom border)."""

    lines: list[str] = []
    for frames, top, bottom in counts:
        for _ in range(frames):
            lines.append(_line(len(lines) / 24, 1920, 1080 - top - bottom, 0, top))
    return lines


def _document(lines: list[str]) -> str:
    return "\n".join(lines) + "\n"


def test_the_automatic_crop_follows_a_stable_border_and_the_full_decode_checks_it(
    context,
) -> None:
    database, settings, _scan, _scanner, runner, worker = context
    job, ready = _ready_job(context)
    _write_crop_logs(
        runner,
        keyframes=_document(_border_lines((20, 22, 22), (15, 20, 22), (15, 20, 20))),
        full=_document(_border_lines((400, 22, 22), (9, 20, 22), (400, 22, 22))),
    )
    paths = JobPaths.create(settings, job.id)

    encoding = worker.process_one_stage(ready)

    assert encoding.state is JobState.ENCODING
    report = json.loads((paths.analysis / "crop-policy.json").read_text("utf-8"))
    assert report["decision"]["requested"] == {"left": 0, "top": 22, "right": 0, "bottom": 22}
    assert report["decision"]["release_safe"]["top"] == 20
    assert report["tightened_edges"] == ["top", "bottom"]

    result = worker.process_one_stage(encoding)

    assert result.state is JobState.MUXING
    verification = json.loads(
        (paths.analysis / "crop-verification.json").read_text("utf-8")
    )
    assert verification["status"] == "passed"
    assert verification["tight_edges"][0]["frames_past"] == 9
    (event,) = [
        item for item in database.list_events(job_id=job.id) if item.kind == "worker.crop-tight-reach"
    ]
    assert "9 of the 809 frames" in (event.message or "")


def test_a_tightened_crop_that_fails_stops_the_job_and_the_restart_keeps_the_widest_canvas(
    context,
) -> None:
    _database, settings, _scan, _scanner, runner, worker = context
    job, ready = _ready_job(context)
    _write_crop_logs(
        runner,
        keyframes=_document(_border_lines((20, 22, 22), (15, 20, 22), (15, 20, 20))),
        # Still mostly 22, so the rescan would pick it again without the failure.
        full=_document(_border_lines((60, 22, 22), (40, 20, 20))),
    )
    paths = JobPaths.create(settings, job.id)
    encoding = worker.process_one_stage(ready)
    assert encoding.state is JobState.ENCODING

    result = worker.process_job(encoding)

    assert result.state is JobState.NEEDS_REVIEW
    assert "shows picture past it" in (result.status_message or "") + (result.error or "")
    verification = json.loads(
        (paths.analysis / "crop-verification.json").read_text("utf-8")
    )
    assert verification["status"] == "needs_review"
    assert [item["failed"] for item in verification["tight_edges"]] == [True, True]
    assert not (paths.stages / "crop-policy.json").exists()

    worker._prepare(ready, paths, advance=False)

    assert "-skip_frame" not in _crop_scans(runner)[-1]
    report = json.loads((paths.analysis / "crop-policy.json").read_text("utf-8"))
    assert report["scan"] == "full"
    assert report["evidence"]["crop"]["top"] == 22
    assert report["decision"]["requested"] == {"left": 0, "top": 20, "right": 0, "bottom": 20}
    assert report["tightened_edges"] == []


def test_a_variable_aspect_profile_keeps_the_widest_canvas_within_the_margin(context) -> None:
    _database, settings, _scan, _scanner, runner, worker = context
    job, ready = _ready_job(context)
    # A narrow opening, then the film at 22 with a bright frame at 20.
    opening = [_line(t, 1920, 800, 0, 140) for t in range(2)]
    film = [_line(1000 + t, 1920, 1036, 0, 22) for t in range(60)]
    wider = [_line(2000 + t, 1920, 1040, 0, 20) for t in range(40)]
    log = _document(opening + film + wider)
    _write_crop_logs(runner, keyframes=log, full=log)
    paths = JobPaths.create(settings, job.id)

    worker._prepare(ready, paths, advance=False)

    report = json.loads((paths.analysis / "crop-policy.json").read_text("utf-8"))
    assert report["aspect_profile"]["variable"] is True
    assert report["evidence"]["crop"]["top"] == 22
    assert report["decision"]["requested"] == {"left": 0, "top": 20, "right": 0, "bottom": 20}
    assert report["tightened_edges"] == []


def test_a_manual_crop_is_not_judged_as_a_tightened_automatic_one(context) -> None:
    database, settings, scan, _scanner, runner, worker = context
    job = _enqueue(database, scan.source)
    claimed = JobQueue(database).claim_next()
    assert claimed is not None
    worker.process_one_stage(claimed)
    selection = _selection()
    selection["video"]["crop"] = {"left": 0, "top": 22, "right": 0, "bottom": 22}
    ready = database.set_selection(job.id, selection)
    _write_crop_logs(
        runner,
        keyframes=_document(_border_lines((20, 22, 22), (15, 20, 22), (15, 20, 20))),
        full=_document(_border_lines((60, 22, 22), (40, 20, 20))),
    )
    paths = JobPaths.create(settings, job.id)
    encoding = worker.process_one_stage(ready)
    assert encoding.state is JobState.ENCODING

    result = worker.process_one_stage(encoding)

    assert result.state is JobState.MUXING
    report = json.loads((paths.analysis / "crop-policy.json").read_text("utf-8"))
    assert report["selection_mode"] == "manual"
    verification = json.loads(
        (paths.analysis / "crop-verification.json").read_text("utf-8")
    )
    assert "tight_edges" not in verification


def test_the_full_decode_beside_the_encode_verifies_the_crop(context) -> None:
    _database, settings, _scan, _scanner, runner, worker = context
    job, encoding = _prepare_encoding(context)

    result = worker.process_one_stage(encoding)

    assert result.state is JobState.MUXING
    paths = JobPaths.create(settings, job.id)
    (integrity,) = [
        tuple(os.fspath(item) for item in command)
        for command in runner.commands
        if _is_integrity_decode(command)
    ]
    assert integrity[integrity.index("-vf") + 1].startswith("cropdetect=")
    verification = json.loads(
        (paths.analysis / "crop-verification.json").read_text("utf-8")
    )
    assert verification["status"] == "passed"
    assert verification["observations"] == 30


def test_a_crop_that_cuts_a_short_wider_shot_stops_the_job_and_rescans_every_frame(
    context,
) -> None:
    _database, settings, _scan, _scanner, runner, worker = context
    job, ready = _ready_job(context)
    letterbox = [_line(t, 1920, 804, 0, 138) for t in range(30)]
    # Half a second of full-frame picture between two keyframes: only a full
    # decode sees it.
    full_frame = [_line(30 + t / 24, 1920, 1080, 0, 0) for t in range(12)]
    _write_crop_logs(
        runner,
        keyframes="\n".join(letterbox) + "\n",
        full="\n".join(letterbox + full_frame) + "\n",
    )
    paths = JobPaths.create(settings, job.id)
    encoding = worker.process_one_stage(ready)
    assert encoding.state is JobState.ENCODING
    chosen = json.loads((paths.analysis / "crop-policy.json").read_text("utf-8"))
    assert chosen["decision"]["requested"]["top"] == 138

    result = worker.process_job(encoding)

    assert result.state is JobState.NEEDS_REVIEW
    assert "crop verification" in (result.status_message or "") + (result.error or "")
    verification = json.loads(
        (paths.analysis / "crop-verification.json").read_text("utf-8")
    )
    assert verification["status"] == "needs_review"
    assert verification["first_cut_seconds"] == 30.0
    assert not (paths.stages / "crop-policy.json").exists()

    # A restart prepares again: every frame is scanned and nothing is cut.
    worker._prepare(ready, paths, advance=False)

    assert "-skip_frame" not in _crop_scans(runner)[-1]
    report = json.loads((paths.analysis / "crop-policy.json").read_text("utf-8"))
    assert report["scan"] == "full"
    assert report["decision"]["requested"] == {
        "left": 0,
        "top": 0,
        "right": 0,
        "bottom": 0,
    }


def test_a_restart_after_a_cut_picture_prepares_again_by_itself(context) -> None:
    """The old preparation counted as current, so the restart stopped on the withdrawn crop."""

    database, settings, _scan, _scanner, runner, worker = context
    job, ready = _ready_job(context)
    letterbox = [_line(t, 1920, 804, 0, 138) for t in range(30)]
    full_frame = [_line(30 + t / 24, 1920, 1080, 0, 0) for t in range(12)]
    _write_crop_logs(
        runner,
        keyframes=_document(letterbox),
        full=_document(letterbox + full_frame),
    )
    paths = JobPaths.create(settings, job.id)
    stopped = worker.process_job(worker.process_one_stage(ready))
    assert stopped.state is JobState.NEEDS_REVIEW

    database.request_cancel(job.id)
    if database.get_job(job.id).state is not JobState.CANCELLED:
        worker.process_one_stage(database.get_job(job.id))
    assert database.restart_cancelled_job(job.id).state is JobState.READY
    claimed = JobQueue(database).claim_next_ready()
    assert claimed is not None and claimed.state is JobState.ENCODING

    result = worker.process_one_stage(claimed)

    assert result.state is JobState.MUXING
    report = json.loads((paths.analysis / "crop-policy.json").read_text("utf-8"))
    assert report["scan"] == "full"
    assert set(report["decision"]["requested"].values()) == {0}
