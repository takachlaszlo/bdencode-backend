"""Worker fixes from the 4.3.14 review: failure paths, links, probes, samples."""

from __future__ import annotations

import errno
import hashlib
import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

import bdencode.worker as worker_module
from bdencode.external import spec as external_spec
from bdencode.job_statistics import encode_seconds
from bdencode.maintenance import safe_tree_usage
from bdencode.models import JobControlState, JobState
from bdencode.process import ProcessInterrupted
from bdencode.queue import JobQueue
from bdencode.vapoursynth import Crop
from bdencode.worker import JobPaths, ReviewRequired, _BackgroundRun

from test_worker import (  # noqa: F401
    _FakeUploadClient,
    _advance_to_uploading,
    _enqueue,
    context,
)


# -- 1. a failed background integrity check is a failure, not an interruption --


def _failed_background_run(error: BaseException) -> _BackgroundRun:
    def fail(_cancelled):
        raise error

    run = _BackgroundRun(fail, name="test-check")
    run._thread.join()
    return run


def test_a_failed_background_check_replaces_the_interruption_it_caused() -> None:
    run = _failed_background_run(OSError(errno.EIO, "Input/output error"))
    assert run.failed()

    with pytest.raises(OSError) as raised:
        try:
            raise ProcessInterrupted()
        except ProcessInterrupted:
            worker_module._raise_background_check_error(run.cancel(), sys.exc_info()[1])
    assert raised.value.errno == errno.EIO


def test_an_operator_interruption_stays_an_interruption() -> None:
    # The check stopped because it was cancelled: nothing replaces the interruption.
    run = _failed_background_run(ProcessInterrupted())
    worker_module._raise_background_check_error(run.cancel(), ProcessInterrupted())
    # An encoder's own failure is kept rather than the check's.
    run = _failed_background_run(OSError(errno.EIO, "eio"))
    worker_module._raise_background_check_error(run.cancel(), RuntimeError("x265 failed"))
    with pytest.raises(ReviewRequired):
        worker_module._raise_background_check_error(
            ReviewRequired("corrupt source"), RuntimeError("x265 failed")
        )


def test_the_check_error_ends_the_job_failed_instead_of_encoding(context) -> None:
    database, _settings, scan, _scanner, _runner, worker = context

    def encode_stopped_by_check(_job):
        # What _encode now raises after the background check failed with EIO.
        raise OSError(errno.EIO, "Input/output error")

    worker.process_one_stage = encode_stopped_by_check
    _enqueue(database, scan.source)
    claimed = JobQueue(database).claim_next()

    result = worker.process_job(claimed)

    assert result.state is JobState.FAILED
    assert "Input/output error" in (result.error or "")


# -- 3. WRK-04: a pause pressed during the stage does not crash the worker --


def test_pause_requested_while_failing_pauses_instead_of_raising(context) -> None:
    database, _settings, scan, _scanner, _runner, worker = context
    _enqueue(database, scan.source)
    claimed = JobQueue(database).claim_next()
    real_fail = worker.queue.fail

    def fail_after_pause(job_id, **kwargs):
        # The operator's pause lands between the worker's check and its write.
        worker.queue.request_pause(job_id)
        return real_fail(job_id, **kwargs)

    def broken(_job):
        raise RuntimeError("stage broke")

    worker.queue.fail = fail_after_pause
    worker.process_one_stage = broken

    result = worker.process_job(claimed)

    assert result.control_state is JobControlState.PAUSED
    assert result.state is JobState.SCANNING
    deferred = [
        item
        for item in database.list_events(job_id=claimed.id, limit=1000)
        if item.kind == "worker.outcome-deferred"
    ]
    assert len(deferred) == 1 and "stage broke" in (deferred[0].message or "")


def test_pause_requested_inside_a_review_stage_pauses_instead_of_raising(context) -> None:
    database, _settings, scan, _scanner, _runner, worker = context
    _enqueue(database, scan.source)
    claimed = JobQueue(database).claim_next()

    def needs_review(job):
        worker.queue.request_pause(job.id)
        raise ReviewRequired("the operator must look at this")

    worker.process_one_stage = needs_review

    result = worker.process_job(claimed)

    assert result.control_state is JobControlState.PAUSED
    assert result.state is JobState.SCANNING
    assert any(
        item.kind == "worker.outcome-deferred"
        and "the operator must look at this" in (item.message or "")
        for item in database.list_events(job_id=claimed.id, limit=1000)
    )


# -- 4. links inside a job directory --


@pytest.mark.skipif(os.name == "nt", reason="needs POSIX symlinks")
def test_links_inside_a_job_tree_are_neither_followed_nor_refused(tmp_path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "VTS_01_1.VOB").write_bytes(b"v" * 1000)
    job = tmp_path / "job"
    dvd = job / "work" / "external" / "ext1" / "dvd"
    dvd.mkdir(parents=True)
    (dvd / "VTS_01_1.VOB").symlink_to(outside / "VTS_01_1.VOB")
    wine = job / "work" / "wine" / "dosdevices"
    wine.mkdir(parents=True)
    (wine / "z:").symlink_to("/")
    (job / "work" / "own.bin").write_bytes(b"x" * 7)

    assert safe_tree_usage(job) == (7, 1)

    worker_module.PipelineWorker._remove_external_links(job / "work" / "external" / "ext1")
    assert list(dvd.iterdir()) == []
    assert (outside / "VTS_01_1.VOB").read_bytes() == b"v" * 1000


def test_a_failed_demux_removes_the_wine_prefix(context, monkeypatch) -> None:
    _database, settings, _scan, _scanner, _runner, worker = context
    paths = JobPaths.create(settings, "job-wine")
    (paths.work / "wine" / "drive_c").mkdir(parents=True)

    def eac3to_fails(_job, _paths):
        raise RuntimeError("eac3to failed")

    monkeypatch.setattr(worker, "_remux_demux_in_prefix", eac3to_fails)
    with pytest.raises(RuntimeError):
        worker._remux_demux(SimpleNamespace(id="job-wine"), paths)
    assert not (paths.work / "wine").exists()


# -- 5. WRK-05: a changed external subtitle makes the fit stale --


def test_external_fit_notices_a_changed_or_swapped_subtitle(context) -> None:
    _database, settings, scan, _scanner, _runner, worker = context
    subtitle = scan.source / "film.hu.srt"
    subtitle.write_text("1\n00:00:01,000 --> 00:00:02,000\nSzia\n", encoding="utf-8")
    other = scan.source / "film.en.srt"
    other.write_text("1\n00:00:01,000 --> 00:00:02,000\nHi\n", encoding="utf-8")
    paths = JobPaths.create(settings, "job-fit")
    review_path = paths.work / "external" / "ext1" / "review.json"
    review_path.parent.mkdir(parents=True)
    review_path.write_text(
        worker_module.json.dumps(
            {
                "map_sha256": "m" * 64,
                "tracks": [],
                "subtitles": [
                    {
                        "file": "subtitle-00.srt",
                        "path": str(subtitle),
                        "source_sha256": hashlib.sha256(subtitle.read_bytes()).hexdigest(),
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    def selection(path: Path) -> SimpleNamespace:
        return SimpleNamespace(
            external_sources=(
                external_spec.ExternalSource(
                    id="ext1",
                    path=str(scan.source),
                    subtitles=(external_spec.ExternalSubtitle(path=str(path), language="hu"),),
                    approved_map_sha256="m" * 64,
                ),
            )
        )

    assert worker._external_fit_is_current(paths, selection(subtitle))
    assert not worker._external_fit_is_current(paths, selection(other))
    subtitle.write_text("1\n00:00:01,000 --> 00:00:02,000\nMás\n", encoding="utf-8")
    assert not worker._external_fit_is_current(paths, selection(subtitle))


# -- 7. a failed probe is an error, not an empty track list --


def test_a_failed_mkvmerge_identify_raises_a_clear_error(monkeypatch, tmp_path) -> None:
    def failing(argv, **_kwargs):
        return subprocess.CompletedProcess(argv, 2, stdout="", stderr="Error: cannot open")

    monkeypatch.setattr(worker_module.subprocess, "run", failing)
    with pytest.raises(RuntimeError, match="exit code 2.*cannot open"):
        worker_module._identify_tracks(tmp_path / "reference.mkv")

    def warned(argv, **_kwargs):
        return subprocess.CompletedProcess(argv, 1, stdout='{"tracks": [{"id": 0}]}', stderr="")

    monkeypatch.setattr(worker_module.subprocess, "run", warned)
    assert worker_module._identify_tracks(tmp_path / "reference.mkv") == [{"id": 0}]


# -- 8. the nCore sample's UHD length follows the picture, not the codec --


def _playlist(width: int, height: int) -> SimpleNamespace:
    return SimpleNamespace(
        video_streams=(SimpleNamespace(video=SimpleNamespace(width=width, height=height)),)
    )


def test_uhd_sample_follows_the_output_picture_size() -> None:
    assert worker_module._is_uhd_output(_playlist(3840, 2160), Crop())
    # A scope UHD title cropped to 3840x1600 is still UHD.
    assert worker_module._is_uhd_output(_playlist(3840, 2160), Crop(top=280, bottom=280))
    # x265 at 1080p is not.
    assert not worker_module._is_uhd_output(_playlist(1920, 1080), Crop())
    assert not worker_module._is_uhd_output(SimpleNamespace(video_streams=()), Crop())


# -- 9. a subtitle packet before the clip's in point is not the title's first --


def test_first_subtitle_ignores_packets_before_the_in_point(context, monkeypatch) -> None:
    _database, settings, _scan, _scanner, _runner, worker = context
    paths = JobPaths.create(settings, "job-subs")
    qc_root = paths.work / "qc"
    qc_root.mkdir(parents=True)
    firsts = {"00001": Decimal(5), "00002": Decimal(3)}

    class Runner:
        def run(self, _argv, *, stdout_path, **_kwargs):
            stdout_path.write_text("{}", encoding="utf-8")

    worker._runners[str(paths.root)] = Runner()
    monkeypatch.setattr(worker_module.multi_clip, "clip_ordinal", lambda *_args: 0)
    current: list[str] = []
    monkeypatch.setattr(
        worker_module, "parse_first_packet_time", lambda _document: firsts[current[-1]]
    )

    def clip_streams(clip_id):
        current.append(clip_id)
        return Path(f"{clip_id}.m2ts"), {}

    playlist = SimpleNamespace(
        segments=(
            SimpleNamespace(clip_id="00001", in_time_seconds=10, out_time_seconds=100),
            SimpleNamespace(clip_id="00002", in_time_seconds=0, out_time_seconds=50),
        )
    )
    stream = SimpleNamespace(pid=4608, codec="hdmv_pgs_subtitle")

    first = worker._remux_first_subtitle_in_clips(paths, playlist, stream, clip_streams, qc_root)

    assert first == Decimal(93)


# -- 10. a retry into ENCODING counts as encode time --


def test_encode_seconds_counts_the_interval_after_a_retry_event() -> None:
    class E:
        def __init__(self, id, kind, when, to=None):
            self.id, self.kind, self.created_at, self.state_to = id, kind, when, to

    t0 = datetime(2026, 1, 1, tzinfo=UTC)
    minute = timedelta(minutes=1)
    events = [
        E(1, "job.state", t0, JobState.ENCODING),
        E(2, "job.state", t0 + 30 * minute, JobState.FAILED),
        E(3, "job.retry", t0 + 40 * minute, JobState.ENCODING),
        E(4, "job.state", t0 + 100 * minute, JobState.MUXING),
    ]
    assert encode_seconds(events) == (30 + 60) * 60


# -- 12. a full disk while copying the release is not an image upload error --


def test_a_full_disk_during_publish_is_not_called_an_image_upload_failure(
    context, monkeypatch
) -> None:
    worker, uploading, _paths = _advance_to_uploading(
        context, (lambda: _FakeUploadClient("imgbb"),)
    )

    def disk_full(_job, _paths):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(worker, "_upload_and_finalize", disk_full)

    result = worker.process_job(uploading)

    assert result.state is JobState.UPLOAD_FAILED
    assert "disk space" in (result.status_message or "")
    assert "image upload" not in (result.status_message or "")


# -- media follow-ups: stats paths and the encode's frame rate --


def test_sample_metric_stats_paths_are_quoted_for_the_filter_graph(tmp_path) -> None:
    from bdencode.ffmpeg_filter import filter_option_value

    odd = tmp_path / "it's [x]:1" / "ssim.log"
    plain = tmp_path / "psnr.log"
    command = worker_module.PipelineWorker._sample_metric_pipeline(
        tmp_path / "r.png", tmp_path / "e.png", odd, plain
    )[0]
    graph = command[command.index("-filter_complex") + 1]
    assert f"ssim=stats_file={filter_option_value(odd)}[ssimout]" in graph
    assert f"psnr=stats_file={filter_option_value(plain)}[psnrout]" in graph
    if os.name == "posix":
        # An ordinary path stays readable (a Windows drive letter's colon needs quoting).
        assert f"psnr=stats_file={plain}[psnrout]" in graph


def test_the_encode_gets_the_scripts_output_frame_rate() -> None:
    from bdencode.vapoursynth import TemporalFilter

    playlist = SimpleNamespace(
        video_streams=(SimpleNamespace(video=SimpleNamespace(frame_rate="30000/1001")),)
    )
    assert worker_module._encode_frame_rate(playlist, TemporalFilter.PROGRESSIVE) == "30000/1001"
    assert worker_module._encode_frame_rate(playlist, TemporalFilter.IVTC_TFF) == "24000/1001"
    assert worker_module._encode_frame_rate(SimpleNamespace(video_streams=()), TemporalFilter.PROGRESSIVE) is None
