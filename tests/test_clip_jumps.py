"""Clips whose clocks jump by less than FFmpeg's 10 s limit (Svengali 2013)."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

from bdencode.encode import ReferenceRemuxPlan, reference_remux_command
from bdencode.media.bluray import PlaylistSegment, clip_jump_args
from bdencode.qc.integrity import parse_video_end, timeline_holes
from bdencode.worker import PipelineWorker, ReviewRequired

SVENGALI = (
    PlaylistSegment("50357", 11.650667, 37.676667),
    PlaylistSegment("50358", 11.650667, 19.533533, 26.026),
    PlaylistSegment("00023", 11.650667, 5543.176667, 33.908867),
)


def _joined(jump: float) -> tuple[PlaylistSegment, ...]:
    return (PlaylistSegment("1", 600.0, 700.0), PlaylistSegment("2", 700.0 + jump, 900.0, 100.0))


def test_a_short_first_clip_lowers_the_limit() -> None:
    assert clip_jump_args(SVENGALI) == ("-dts_delta_threshold", "3.94")


@pytest.mark.parametrize("jump", (0.0, 0.1, -60.0, 60.0))
def test_other_joins_keep_ffmpegs_own_limit(jump: float) -> None:
    assert clip_jump_args(_joined(jump)) == ()
    assert clip_jump_args(()) == ()


def test_the_remux_command_carries_it_before_the_input() -> None:
    plan = ReferenceRemuxPlan(Path("/disc"), "00800", Path("/out.mkv"), segments=SVENGALI)
    command = reference_remux_command(plan)
    assert command.index("-dts_delta_threshold") < command.index("-i")
    plain = reference_remux_command(ReferenceRemuxPlan(Path("/disc"), "00800", Path("/out.mkv")))
    assert "-dts_delta_threshold" not in plain


def test_the_end_tag_and_the_holes_are_read() -> None:
    document = {"streams": [{"tags": {"DURATION": "01:32:53.350000000"}}]}
    assert parse_video_end(json.dumps(document)) == pytest.approx(5573.35)
    assert parse_video_end('{"streams": [{}]}') is None
    # B-frames come out of order; only the pause is a hole.
    assert timeline_holes("0.0\n0.125\n0.042,\n0.083\n8.0\n8.042\n") == [(0.125, 7.875)]


class _Runner:
    def __init__(self, end: str, times: str) -> None:
        self.end, self.times, self.runs = end, times, 0

    def run(self, command: list[str], *, stdout_path: Path, **_kwargs: object) -> None:
        self.runs += 1
        tagged = "stream_tags=DURATION" in command
        document = json.dumps({"streams": [{"tags": {"DURATION": self.end}}]})
        stdout_path.write_text(document if tagged else self.times, encoding="utf-8")


def _verify(tmp_path: Path, runner: _Runner, *, is_mkv: bool = False) -> None:
    worker = object.__new__(PipelineWorker)
    worker._runner = lambda _paths: runner  # type: ignore[method-assign]
    paths = SimpleNamespace(analysis=tmp_path, work=tmp_path, logs=tmp_path, reference=tmp_path / "r.mkv")
    worker._verify_reference_timeline(
        paths, SimpleNamespace(is_mkv=is_mkv), SimpleNamespace(duration_seconds=Decimal("5565.434867"))
    )


def test_a_hole_in_the_reference_stops_the_job(tmp_path: Path) -> None:
    runner = _Runner("01:32:53.350000000", "33.9\n33.941\n41.865\n41.907\n")
    with pytest.raises(ReviewRequired, match="7.9 s at 33.9 s") as caught:
        _verify(tmp_path, runner)
    assert caught.value.details["code"] == "reference_timeline_hole"


def test_a_matching_reference_is_not_read_through(tmp_path: Path) -> None:
    runner = _Runner("01:32:45.470000000", "")
    _verify(tmp_path, runner)
    assert runner.runs == 1


def test_a_longer_reference_without_a_hole_goes_on(tmp_path: Path) -> None:
    _verify(tmp_path, _Runner("01:32:47.000000000", "0\n0.042\n0.083\n"))


def test_an_mkv_source_has_no_clips(tmp_path: Path) -> None:
    runner = _Runner("01:32:53.350000000", "")
    _verify(tmp_path, runner, is_mkv=True)
    assert runner.runs == 0
