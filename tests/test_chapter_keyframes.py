"""Tracker jobs get an IDR frame at every chapter start."""

from __future__ import annotations

from pathlib import Path

from bdencode.encode import encode_pipeline_commands
from bdencode.media import recommended_profile
from bdencode.media.bluray import PlaylistCandidate
from bdencode.worker import chapter_keyframe_seconds


def test_chapter_starts_skip_the_first_frame_and_the_last_second() -> None:
    playlist = PlaylistCandidate("00800", 600.0, chapters=(0.0, 0.2, 120.04166, 300.5, 599.5, 120.04166))
    assert chapter_keyframe_seconds(playlist) == (120.042, 300.5)


def test_forced_idr_frames_are_requested_only_when_asked() -> None:
    settings = recommended_profile("x265")
    plain = encode_pipeline_commands(Path("title.vpy"), Path("out.hevc"), settings)[1]
    assert "-force_key_frames" not in plain
    forced = encode_pipeline_commands(Path("title.vpy"), Path("out.hevc"), settings, keyframe_seconds=(120.042, 300.5))[1]
    position = forced.index("-force_key_frames")
    assert forced[position + 1 : position + 4] == ["120.042,300.500", "-forced-idr", "1"]
    assert forced[-1] == "out.hevc"


def test_forced_keyframe_times_do_not_round_past_their_frame() -> None:
    # Frame 25 at 24000/1001 is 1.042708 s; "1.043" made FFmpeg 7.1 key frame 26.
    settings = recommended_profile("x265")
    frame_25 = 25 * 1001 / 24000
    forced = encode_pipeline_commands(
        Path("title.vpy"),
        Path("out.hevc"),
        settings,
        keyframe_seconds=(round(frame_25, 3), 120.042),
        frame_rate="24000/1001",
    )[1]
    first, second = forced[forced.index("-force_key_frames") + 1].split(",")
    assert 24 * 1001 / 24000 < float(first) <= frame_25
    assert first == "1.042"
    # 120.042 s is nearest frame 2878 (120.0366 s): its time, never past it.
    assert 2877 * 1001 / 24000 < float(second) <= 2878 * 1001 / 24000
    assert second == "120.036"
    # An exact rate keeps exact millisecond times unchanged.
    exact = encode_pipeline_commands(
        Path("title.vpy"), Path("out.hevc"), settings,
        keyframe_seconds=(300.52,), frame_rate=25,
    )[1]
    assert exact[exact.index("-force_key_frames") + 1] == "300.520"
