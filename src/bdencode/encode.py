"""Command construction for reference remux and x264/x265 encoding."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Any, Mapping, Sequence

from bdencode.audio import audio_decode_input_args, audio_encode_args
from bdencode.media.bluray import PlaylistSegment, bluray_analyze_args, clip_jump_args
from bdencode.media.profiles import EncoderSettings, parse_frame_rate


@dataclass(frozen=True, slots=True)
class PcmBlurayAudio:
    """One Blu-ray PCM stream that needs a Matroska-compatible representation."""

    ordinal: int
    bit_depth: int

    def __post_init__(self) -> None:
        if self.ordinal < 0:
            raise ValueError("audio stream ordinal must be non-negative")
        if self.bit_depth not in {16, 20, 24}:
            raise ValueError("Blu-ray PCM bit depth must be 16, 20 or 24")

    @property
    def ffmpeg_codec(self) -> str:
        # FFmpeg has no packed 20-bit PCM encoder. pcm_s24le preserves all 20
        # significant bits without loss; 16-bit material must not be padded.
        return "pcm_s16le" if self.bit_depth == 16 else "pcm_s24le"


@dataclass(frozen=True, slots=True)
class ReferenceRemuxPlan:
    disc_root: Path
    playlist_id: str
    output_path: Path
    angle: int = 1
    pcm_bluray_audio: tuple[PcmBlurayAudio, ...] = ()
    segments: tuple[PlaylistSegment, ...] = ()

    def __post_init__(self) -> None:
        if not self.playlist_id.isdigit():
            raise ValueError("playlist_id must be numeric")
        if self.angle < 1:
            raise ValueError("angle must be at least one")
        ordinals = tuple(item.ordinal for item in self.pcm_bluray_audio)
        if tuple(sorted(set(ordinals))) != ordinals:
            raise ValueError("audio stream ordinals must be sorted and unique")


# How far the streams may run apart before the muxer writes what it holds. With 0
# it waits for a packet of every stream: a forced subtitle whose first caption
# comes in the 29th minute (Runner 2026, UHD) kept over 17 GB in memory.
REMUX_INTERLEAVE_MICROSECONDS = 10_000_000


def reference_remux_command(
    plan: ReferenceRemuxPlan, *, ffmpeg: str = "ffmpeg"
) -> list[str]:
    """Materialize the selected libbluray timeline without changing media data."""
    command = [
        ffmpeg,
        "-hide_banner",
        "-nostdin",
        "-v",
        "info",
        *bluray_analyze_args(),
        *clip_jump_args(plan.segments),
        "-playlist",
        str(int(plan.playlist_id)),
        "-angle",
        # FFmpeg counts the angles from 0; the selection counts from 1.
        str(plan.angle - 1),
        "-i",
        f"bluray:{plan.disc_root.as_posix()}",
        "-ignore_unknown",
        "-map",
        "0",
        "-map_metadata",
        "-1",
        "-map_chapters",
        "0",
        "-c",
        "copy",
    ]
    # Matroska cannot carry FFmpeg's pcm_bluray codec directly. Convert only
    # those audio streams to an equivalent lossless, container-native PCM
    # representation; video, subtitles, and other audio codecs stay bit-exact.
    for stream in plan.pcm_bluray_audio:
        command.extend((f"-c:a:{stream.ordinal}", stream.ffmpeg_codec))
    command.extend(
        [
            "-avoid_negative_ts",
            "make_zero",
            "-max_interleave_delta",
            str(REMUX_INTERLEAVE_MICROSECONDS),
            "-y",
            str(plan.output_path),
        ]
    )
    return command


def _keyframe_time(seconds: float, frame_rate: str | int | float | Fraction | None) -> str:
    """One ``-force_key_frames`` time, at or just below its frame's timestamp.

    FFmpeg 7 forces the first frame whose timestamp is not below the given
    time, so a millisecond value rounded up past the frame (1.043 for frame 25
    at 1.042708 s, 23.976 fps) moves the IDR one frame late.  Snap to the
    nearest frame and round its exact time down instead."""

    if frame_rate is None:
        return f"{seconds:.3f}"
    rate = parse_frame_rate(frame_rate)
    frame = math.floor(Fraction(str(seconds)) * rate + Fraction(1, 2))
    milliseconds = math.floor(Fraction(frame) / rate * 1000)
    return f"{milliseconds // 1000}.{milliseconds % 1000:03d}"


def encode_pipeline_commands(
    script_path: Path,
    output_path: Path,
    settings: EncoderSettings,
    *,
    metadata: Mapping[str, Any] | None = None,
    extra_video_params: Mapping[str, str | int | float] | None = None,
    keyframe_seconds: Sequence[float] = (),
    frame_rate: str | int | float | Fraction | None = None,
    vspipe: str = "vspipe",
    ffmpeg: str = "ffmpeg",
) -> list[list[str]]:
    """``keyframe_seconds``: force IDR frames there (chapter starts), so a
    player jumping to a chapter lands on a clean picture.  ``frame_rate``
    (the script's output rate) snaps each time onto its frame."""

    if settings.bframes < 1:
        raise ValueError("B-frames are mandatory because I/P/B comparison is required")
    vs_command = [vspipe, "--container", "y4m", str(script_path), "-"]
    encode_command = [
        ffmpeg,
        "-hide_banner",
        "-nostdin",
        "-nostats",
        "-stats_period",
        "2",
        "-progress",
        "pipe:2",
        "-v",
        "info",
        "-f",
        "yuv4mpegpipe",
        # The Y4M from vspipe has no colour properties; without describing the
        # input here, the scaler FFmpeg inserts converts the picture to the
        # matrix requested for the output.
        *settings.ffmpeg_color_input_args(),
        "-i",
        "pipe:0",
        "-map",
        "0:v:0",
        "-an",
        *settings.ffmpeg_video_args(extra_video_params),
        "-map_metadata",
        "-1",
    ]
    if metadata:
        for key, value in sorted(metadata.items()):
            if not key.replace("_", "").isalnum():
                raise ValueError(f"unsafe metadata key: {key}")
            encode_command.extend(
                (
                    "-metadata",
                    f"{key}={json.dumps(value, sort_keys=True) if not isinstance(value, str) else value}",
                )
            )
    if keyframe_seconds:
        encode_command.extend(
            (
                "-force_key_frames",
                ",".join(
                    _keyframe_time(value, frame_rate) for value in keyframe_seconds
                ),
                "-forced-idr",
                "1",
            )
        )
    encode_command.extend(("-y", str(output_path)))
    return [vs_command, encode_command]


def audio_track_command(
    reference_path: Path,
    stream_ordinal: int,
    output_path: Path,
    *,
    action: str,
    source_codec: str = "unknown",
    source_profile: str | None = None,
    source_channels: int | None = None,
    source_sample_rate: int | None = None,
    source_bit_depth: int | None = None,
    ffmpeg: str = "ffmpeg",
) -> list[str]:
    if stream_ordinal < 0:
        raise ValueError("stream_ordinal cannot be negative")
    decoder_args = audio_decode_input_args(source_codec)
    codec_args = audio_encode_args(
        action,
        source_codec=source_codec,
        source_profile=source_profile,
        source_channels=source_channels,
        source_sample_rate=source_sample_rate,
        source_bit_depth=source_bit_depth,
    )
    return [
        ffmpeg,
        "-hide_banner",
        "-nostdin",
        "-v",
        "info",
        "-xerror",
        "-err_detect",
        "explode",
        "-copyts",
        *decoder_args,
        "-i",
        str(reference_path),
        "-map",
        f"0:a:{stream_ordinal}",
        "-vn",
        "-sn",
        "-dn",
        *codec_args,
        "-map_metadata",
        "-1",
        "-map_chapters",
        "-1",
        "-f",
        "matroska",
        "-y",
        str(output_path),
    ]


def subtitle_track_command(
    reference_path: Path,
    stream_ordinal: int,
    output_path: Path,
    *,
    ffmpeg: str = "ffmpeg",
) -> list[str]:
    if stream_ordinal < 0:
        raise ValueError("stream_ordinal cannot be negative")
    return [
        ffmpeg,
        "-hide_banner",
        "-nostdin",
        "-v",
        "info",
        "-xerror",
        "-err_detect",
        "explode",
        "-copyts",
        "-i",
        str(reference_path),
        "-map",
        f"0:s:{stream_ordinal}",
        "-vn",
        "-an",
        "-dn",
        "-c:s",
        "copy",
        "-map_metadata",
        "-1",
        "-map_chapters",
        "-1",
        "-f",
        "matroska",
        "-y",
        str(output_path),
    ]
