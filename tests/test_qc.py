from __future__ import annotations

import struct
import zlib
from decimal import Decimal
from pathlib import Path

import pytest

from bdencode.audio import effective_audio_policy
from bdencode.qc.artifacts import inspect_png
from bdencode.qc.audio import (
    AudioProbe,
    analysis_command,
    audio_probe_command,
    compare_audio_probes,
    parse_audio_probe,
    pcm_hash_command,
    plan_spectrum_windows,
    spectrum_command,
    spectrum_stitch_command,
    verify_audio_output,
)
from bdencode.qc.video import (
    CropMargins,
    FrameProbeInterval,
    FrameRecord,
    FrameSelectionError,
    VapourSynthInfo,
    annotate_comparison_png_command,
    extract_png_command,
    extract_png_at_timestamp_command,
    extract_y4m_at_timestamp_command,
    ffprobe_frame_origin_command,
    ffprobe_sampled_frame_command,
    native_yuv_metric_command,
    parse_cropdetect,
    parse_ffmpeg_metric_stats,
    parse_ffprobe_frame_origin,
    align_shifted_source_frames_to_encoded,
    parse_sampled_ffprobe_frames,
    select_frame_pairs_reducing_i,
    parse_vspipe_info,
    plan_sample_intervals,
    recommended_comparison_pair_count,
    select_frame_pairs,
    standalone_vmaf_command,
)
from bdencode.vmaf_runner import streamed_vmaf_command


def _frames(types: str) -> list[FrameRecord]:
    return [
        FrameRecord(index, Decimal(index) / 24, kind)
        for index, kind in enumerate(types)
    ]


def test_frame_pairs_keep_identical_presentation_index() -> None:
    encoded = _frames("IPBBIPBBIPBBIPBB")
    reference = _frames("IIBPIIBPIIBPIIBP")
    pairs = select_frame_pairs(encoded, reference, per_type=2)
    assert {pair.category for pair in pairs} == {"I", "P", "B"}
    assert len(pairs) == 6
    assert all(pair.encoded_pts_seconds == pair.reference_pts_seconds for pair in pairs)
    assert any(not pair.dual_type_match for pair in pairs)


def test_dual_type_never_substitutes_a_different_frame() -> None:
    encoded = _frames("IPBBIPBBIPBB")
    reference = _frames("IIIIIIIIIIII")
    with pytest.raises(FrameSelectionError, match="mandatory P"):
        select_frame_pairs(encoded, reference, per_type=1, dual_type_match=True)


def test_missing_b_frames_is_hard_failure() -> None:
    frames = _frames("IPPPIPPP")
    with pytest.raises(FrameSelectionError, match="mandatory B"):
        select_frame_pairs(frames, frames, per_type=1)


def test_total_pair_selection_keeps_mandatory_ipb_and_spends_extras_on_pb() -> None:
    encoded = _frames("IPBBPBBIPBBPBBIPBBPBBIPBBPBB")
    pairs = select_frame_pairs(
        encoded,
        encoded,
        total_pairs=5,
        timeline_frames=len(encoded),
        dual_type_match=True,
    )
    assert len(pairs) == 5
    assert {
        category: sum(pair.category == category for pair in pairs) for category in "IPB"
    } == {
        "I": 1,
        "P": 2,
        "B": 2,
    }
    assert all(pair.dual_type_match for pair in pairs)
    assert len({pair.presentation_index for pair in pairs}) == 5


def test_sample_interval_plan_is_distributed_and_hard_bounded() -> None:
    info = VapourSynthInfo(frames=158_750, fps_numerator=24_000, fps_denominator=1001)
    intervals = plan_sample_intervals(info)
    assert intervals[0].start_seconds == 0
    assert len(intervals) == 25
    assert sum(item.duration_seconds for item in intervals) <= Decimal("54")
    assert all(item.end_seconds <= info.duration_seconds for item in intervals)
    assert any(
        item.start_seconds > info.duration_seconds * Decimal("0.8")
        for item in intervals
    )
    assert all(
        left.end_seconds <= right.start_seconds
        for left, right in zip(intervals, intervals[1:])
    )


def test_short_sample_interval_plan_merges_overlaps_without_exceeding_clip() -> None:
    info = VapourSynthInfo(frames=200, fps_numerator=25, fps_denominator=1)
    intervals = plan_sample_intervals(info)
    assert intervals == (FrameProbeInterval(Decimal(0), Decimal(8)),)


def test_sampled_ffprobe_command_never_requests_an_unbounded_scan() -> None:
    intervals = (
        FrameProbeInterval(Decimal(0), Decimal(6)),
        FrameProbeInterval(Decimal("120.5"), Decimal(3)),
    )
    command = ffprobe_sampled_frame_command(
        Path("encode.mkv"), intervals, pts_origin=Decimal("7")
    )
    assert command[command.index("-read_intervals") + 1] == "7%13,115.5%130.5"
    assert "-show_frames" in command
    assert command[-1] == "encode.mkv"


def test_opening_origin_probe_is_bounded_and_accepts_nonzero_or_negative_pts() -> None:
    command = ffprobe_frame_origin_command(Path("encode.mkv"))
    assert command[command.index("-read_intervals") + 1] == "%+#24"
    assert parse_ffprobe_frame_origin(
        {
            "frames": [
                {"media_type": "audio", "best_effort_timestamp_time": "-1"},
                {"media_type": "video", "best_effort_timestamp_time": "0.040"},
                {"media_type": "video", "best_effort_timestamp_time": "0.082"},
            ]
        }
    ) == Decimal("0.040")
    assert parse_ffprobe_frame_origin(
        {"frames": [{"media_type": "video", "pts_time": "-0.250"}]}
    ) == Decimal("-0.250")


def test_ffprobe_sampled_frame_command_supports_packet_count_bound() -> None:
    intervals = [FrameProbeInterval(Decimal(100), Decimal(10))]
    command = ffprobe_sampled_frame_command(
        Path("reference.mkv"),
        intervals,
        pts_origin=Decimal("0.042"),
        decode_preroll_seconds=Decimal(0),
        max_fps=Decimal("24"),
    )
    assert command[command.index("-read_intervals") + 1] == "100.042%+#264"


def test_sampled_frame_parser_recovers_global_indexes_and_deduplicates() -> None:
    info = VapourSynthInfo(frames=1000, fps_numerator=25, fps_denominator=1)
    document = {
        "frames": [
            {
                "media_type": "video",
                "best_effort_timestamp_time": "7.000",
                "pict_type": "I",
                "key_frame": 1,
            },
            {
                "media_type": "video",
                "best_effort_timestamp_time": "7.040",
                "pict_type": "P",
            },
            {
                "media_type": "video",
                "best_effort_timestamp_time": "11.000",
                "pict_type": "B",
            },
            # Seeking adjacent intervals may report the same decoded frame.
            {
                "media_type": "video",
                "pts_time": "11.000",
                "pict_type": "B",
            },
        ]
    }
    frames = parse_sampled_ffprobe_frames(document, info, pts_origin=Decimal("7.000"))
    assert [item.presentation_index for item in frames] == [0, 1, 100]
    assert [item.pts_seconds for item in frames] == [
        Decimal(0),
        Decimal("0.04"),
        Decimal(4),
    ]
    assert frames[-1].seek_pts_seconds == Decimal("11.000")


def test_sampled_frame_parser_rejects_non_cfr_alignment() -> None:
    info = VapourSynthInfo(frames=1000, fps_numerator=25, fps_denominator=1)
    document = {
        "frames": [
            {"best_effort_timestamp_time": "7.000", "pict_type": "I"},
            {"best_effort_timestamp_time": "11.015", "pict_type": "P"},
        ]
    }
    with pytest.raises(FrameSelectionError, match="does not align"):
        parse_sampled_ffprobe_frames(document, info, pts_origin=Decimal("7.000"))


def test_sampled_frame_parser_refuses_to_rebase_a_missing_opening_sample() -> None:
    info = VapourSynthInfo(frames=1000, fps_numerator=25, fps_denominator=1)
    document = {
        "frames": [
            {"best_effort_timestamp_time": "11.000", "pict_type": "P"},
        ]
    }
    with pytest.raises(FrameSelectionError, match="opening video frame"):
        parse_sampled_ffprobe_frames(document, info, pts_origin=Decimal("7.000"))


def test_sampled_frame_parser_accepts_constant_post_join_subframe_shift() -> None:
    info = VapourSynthInfo(frames=20000, fps_numerator=24000, fps_denominator=1001)
    origin = Decimal("0.042")
    frame_duration = Decimal(1001) / Decimal(24000)
    # Match the real Svengali 2013 case: two joins at 26.026s and 33.909s
    # shifted post-join container PTS by ~-21.04 ms (just past half a frame).
    shift = Decimal("-0.021042")
    frames: list[dict[str, str]] = [
        {"best_effort_timestamp_time": f"{origin + i * frame_duration:.3f}", "pict_type": "I" if i == 0 else "P"}
        for i in range(5)
    ]
    for base_index in (5009, 10000):
        for offset in range(5):
            idx = base_index + offset
            pts = origin + shift + idx * frame_duration
            frames.append(
                {
                    "best_effort_timestamp_time": f"{pts:.3f}",
                    "pict_type": "I" if offset == 0 else "P",
                }
            )
    parsed = parse_sampled_ffprobe_frames(
        {"frames": frames},
        info,
        pts_origin=origin,
        clip_join_seconds=(Decimal("26.026"), Decimal("33.908867")),
    )
    assert parsed[0].presentation_index == 0
    # Without the encoded I-frame check, -21.04 ms wraps to +20.67 ms (-1 frame).
    assert parsed[5].presentation_index == 5008
    # Encoding has I-frames at the true indexes 5009, 10000 (plus extra I-frames).
    encoded = [
        FrameRecord(presentation_index=idx, pts_seconds=info.pts_for_frame(idx), pict_type="I")
        for idx in (0, 5009, 10000, 12000, 15000)
    ]
    # Add one more post-join I-frame so best score strictly exceeds the threshold.
    frames.append(
        {
            "best_effort_timestamp_time": f"{origin + shift + 12000 * frame_duration:.3f}",
            "pict_type": "I",
        }
    )
    parsed = parse_sampled_ffprobe_frames(
        {"frames": frames},
        info,
        pts_origin=origin,
        clip_join_seconds=(Decimal("26.026"), Decimal("33.908867")),
    )
    aligned, delta = align_shifted_source_frames_to_encoded(
        parsed,
        encoded,
        info,
        pts_origin=origin,
        first_join_seconds=Decimal("26.026"),
    )
    assert delta == 1
    assert aligned[0].presentation_index == 0
    assert aligned[5].presentation_index == 5009
    assert aligned[10].presentation_index == 10000
    assert aligned[-1].presentation_index == 12000


def test_sampled_frame_parser_rejects_drifting_post_join_windows() -> None:
    info = VapourSynthInfo(frames=20000, fps_numerator=24000, fps_denominator=1001)
    origin = Decimal("0.042")
    frame_duration = Decimal(1001) / Decimal(24000)
    frames = [
        {"best_effort_timestamp_time": f"{origin + i * frame_duration:.3f}", "pict_type": "I" if i == 0 else "P"}
        for i in range(4)
    ]
    # Window 1 shifted by -10 ms, window 2 shifted by -18 ms -> drift, must fail.
    for idx in range(5000, 5004):
        frames.append(
            {"best_effort_timestamp_time": f"{origin + Decimal('-0.010') + idx * frame_duration:.3f}", "pict_type": "P"}
        )
    for idx in range(10000, 10004):
        frames.append(
            {"best_effort_timestamp_time": f"{origin + Decimal('-0.018') + idx * frame_duration:.3f}", "pict_type": "P"}
        )
    with pytest.raises(FrameSelectionError, match="does not align"):
        parse_sampled_ffprobe_frames(
            {"frames": frames},
            info,
            pts_origin=origin,
            clip_join_seconds=(Decimal("26.026"),),
        )


def test_sampled_frame_parser_rejects_pre_join_shift_even_with_joins() -> None:
    info = VapourSynthInfo(frames=20000, fps_numerator=24000, fps_denominator=1001)
    origin = Decimal("0.042")
    frame_duration = Decimal(1001) / Decimal(24000)
    frames = [
        {"best_effort_timestamp_time": f"{origin:.3f}", "pict_type": "I"},
        {"best_effort_timestamp_time": f"{origin + Decimal('0.015') + 100 * frame_duration:.3f}", "pict_type": "P"},
    ]
    with pytest.raises(FrameSelectionError, match="does not align"):
        parse_sampled_ffprobe_frames(
            {"frames": frames},
            info,
            pts_origin=origin,
            clip_join_seconds=(Decimal("26.026"),),
        )


def test_vapoursynth_reference_pts_comes_from_real_clip_info() -> None:
    info = parse_vspipe_info("Width: 1920\nFrames: 240\nFPS: 24000/1001 (23.976 fps)\n")
    assert info.frames == 240
    assert info.pts_for_frame(24) == Decimal("1.001")


def test_audio_structure_comparison() -> None:
    source = AudioProbe(
        "truehd", 48000, 8, "7.1", 480000, Decimal("0"), Decimal("10"), 24
    )
    encoded = AudioProbe(
        "flac", 48000, 8, "7.1", 480000, Decimal("0"), Decimal("10"), 24
    )
    result = compare_audio_probes(source, encoded)
    assert result.structurally_lossless
    command = spectrum_command(
        Path("input.flac"),
        0,
        Path("spectrum.png"),
        start_seconds=Decimal("300"),
        duration_seconds=Decimal("287.882"),
        height=94,
    )
    filter_value = command[command.index("-filter_complex") + 1]
    assert filter_value.startswith("[0:a:0]showspectrumpic=")
    assert filter_value.endswith(",format=rgb48be[spectrum]")
    assert "s=3840x94" in filter_value
    assert "legend=0" in filter_value
    assert "orientation=horizontal" in filter_value
    assert command[command.index("-map") + 1] == "[spectrum]"
    assert command[command.index("-c:v") + 1] == "png"
    assert command[command.index("-pix_fmt") + 1] == "rgb48be"
    assert command[command.index("-ss") + 1] == "300"
    assert command[command.index("-t") + 1] == "287.882"
    assert "-an" in command
    assert "-lavfi" not in command
    assert command[-1] == "spectrum.png"


def _packet_audio_probe_document(
    duration: Decimal, *, container_duration: Decimal = Decimal("100")
) -> dict[str, object]:
    packet_duration = Decimal("0.032")
    return {
        "streams": [
            {
                "index": 1,
                "codec_type": "audio",
                "codec_name": "ac3",
                "sample_rate": "48000",
                "channels": 6,
                "channel_layout": "5.1(side)",
                "start_time": "0",
                "duration": str(duration),
                "nb_read_packets": "2",
            }
        ],
        "packets": [
            {
                "stream_index": 1,
                "pts_time": "0",
                "duration_time": str(packet_duration),
            },
            {
                "stream_index": 1,
                "pts_time": str(duration - packet_duration),
                "duration_time": str(packet_duration),
            },
        ],
        "format": {"duration": str(container_duration)},
    }


def test_audio_probe_uses_complete_track_packet_tail_not_container_duration() -> None:
    source = parse_audio_probe(_packet_audio_probe_document(Decimal("100")))
    truncated = parse_audio_probe(_packet_audio_probe_document(Decimal("90")))

    assert source.duration == Decimal("100.000")
    assert truncated.duration == Decimal("90.000")
    assert truncated.duration_evidence == "complete_packet_tail"
    assert truncated.packet_count == 2
    policy = effective_audio_policy(
        "copy",
        source_codec="ac3",
        source_channels=6,
        source_sample_rate=48_000,
    )
    verification = verify_audio_output(
        source, truncated, policy, decoded_pcm_sha256_match=True
    )
    assert verification.duration_within_tolerance is False
    assert verification.passed is False


def test_audio_probe_accepts_matching_full_track_packet_tail() -> None:
    source = parse_audio_probe(_packet_audio_probe_document(Decimal("100")))
    encode = parse_audio_probe(_packet_audio_probe_document(Decimal("100")))
    policy = effective_audio_policy(
        "copy",
        source_codec="ac3",
        source_channels=6,
        source_sample_rate=48_000,
    )

    verification = verify_audio_output(
        source, encode, policy, decoded_pcm_sha256_match=True
    )

    assert verification.duration_within_tolerance is True
    assert verification.passed is True


def test_audio_probe_starts_at_the_first_packet_not_the_container_start() -> None:
    """Taffin 1988: the audio's first packet is at 11.011 s, but ffprobe's
    start_time of a stream whose first packet lies past the probe window is
    the container's start (0); taking it read as an 11 s delay."""

    document = _packet_audio_probe_document(Decimal("100"))
    for packet in document["packets"]:  # type: ignore[union-attr]
        packet["pts_time"] = str(Decimal(packet["pts_time"]) + Decimal("11.011"))

    probe = parse_audio_probe(document)

    assert probe.start_time == Decimal("11.011")
    assert probe.duration == Decimal("100.000")


def test_join_overlaps_widen_only_the_duration_tolerance() -> None:
    """A 512-sample overlap at a clip join makes the source timeline 10.7 ms
    longer than the end-to-end encode (Taffin 1988: 10.3 ms measured)."""

    source = parse_audio_probe(_packet_audio_probe_document(Decimal("100.0103")))
    encode = parse_audio_probe(_packet_audio_probe_document(Decimal("100")))
    policy = effective_audio_policy(
        "copy", source_codec="ac3", source_channels=6, source_sample_rate=48_000
    )

    strict = verify_audio_output(source, encode, policy, decoded_pcm_sha256_match=True)
    excused = verify_audio_output(
        source,
        encode,
        policy,
        decoded_pcm_sha256_match=True,
        join_slack_seconds=Decimal(512) / Decimal(48_000),
    )

    assert strict.duration_within_tolerance is False
    assert excused.duration_within_tolerance is True
    assert excused.passed is True


def test_audio_probe_missing_track_duration_evidence_fails_closed() -> None:
    missing = parse_audio_probe(
        {
            "streams": [
                {
                    "codec_type": "audio",
                    "codec_name": "ac3",
                    "sample_rate": "48000",
                    "channels": 6,
                    "channel_layout": "5.1(side)",
                    "start_time": "0",
                }
            ],
            "format": {"duration": "100"},
        }
    )
    complete = parse_audio_probe(_packet_audio_probe_document(Decimal("100")))
    policy = effective_audio_policy(
        "copy",
        source_codec="ac3",
        source_channels=6,
        source_sample_rate=48_000,
    )

    verification = verify_audio_output(
        complete, missing, policy, decoded_pcm_sha256_match=True
    )

    assert missing.duration is None
    assert missing.duration_evidence is None
    assert verification.duration_within_tolerance is False
    assert verification.passed is False


def test_audio_probe_rejects_incomplete_packet_tail_evidence() -> None:
    document = _packet_audio_probe_document(Decimal("100"))
    streams = document["streams"]
    assert isinstance(streams, list)
    stream = streams[0]
    assert isinstance(stream, dict)
    stream["nb_read_packets"] = "3"

    with pytest.raises(ValueError, match="packet count mismatch"):
        parse_audio_probe(document)


def test_audio_probe_command_collects_track_specific_packet_tail() -> None:
    command = audio_probe_command(Path("input.mkv"))
    entries = command[command.index("-show_entries") + 1]
    assert "-count_packets" in command
    assert "-show_packets" in command
    assert "nb_read_packets" in entries
    assert "packet=stream_index,pts_time,dts_time,duration_time" in entries
    assert ":format=" not in entries


def test_spectrum_windows_cover_long_tracks_without_unbounded_buffers() -> None:
    duration = Decimal("6621.288")
    windows = plan_spectrum_windows(duration)
    assert len(windows) == 23
    assert windows[0].start_seconds == 0
    assert windows[-1].start_seconds + windows[-1].duration_seconds == duration
    assert all(window.duration_seconds <= 300 for window in windows)
    assert all(
        left.start_seconds + left.duration_seconds == right.start_seconds
        for left, right in zip(windows, windows[1:])
    )
    assert sum(window.height for window in windows) == 2160
    assert (
        max(window.height for window in windows)
        - min(window.height for window in windows)
        <= 1
    )
    seconds_per_pixel = duration / Decimal(2160)
    assert all(
        abs((window.duration_seconds / Decimal(window.height)) - seconds_per_pixel)
        < Decimal("1e-20")
        for window in windows
    )


def test_spectrum_stitch_maps_only_the_composed_png() -> None:
    inputs = tuple(Path(f"window-{index:02d}.png") for index in range(3))
    command = spectrum_stitch_command(inputs, Path("spectrum.png"))
    filter_value = command[command.index("-filter_complex") + 1]
    assert filter_value.startswith("[0:v:0][1:v:0][2:v:0]vstack=inputs=3")
    assert command[command.index("-map") + 1] == "[spectrum]"
    assert command[command.index("-c:v") + 1] == "png"
    assert command[-1] == "spectrum.png"


def test_spectrum_command_refuses_an_unbounded_full_track() -> None:
    with pytest.raises(ValueError, match="between 0 and 300"):
        spectrum_command(
            Path("input.flac"),
            0,
            Path("spectrum.png"),
            start_seconds=Decimal(0),
            duration_seconds=Decimal("301"),
        )


def test_pcm_integrity_uses_payload_hash_not_frame_packetization() -> None:
    command = pcm_hash_command(Path("input.flac"), 0)
    assert command[command.index("-f") + 1] == "hash"
    assert command[command.index("-hash") + 1] == "sha256"
    assert "framemd5" not in command


def test_ac3_decode_policy_is_applied_before_input_for_all_pcm_qc_commands() -> None:
    commands = (
        pcm_hash_command(Path("input.ac3"), 0, input_codec="AC-3"),
        analysis_command(
            Path("input.ec3"),
            0,
            Path("analysis.log"),
            input_codec="E-AC-3",
        ),
        spectrum_command(
            Path("input.ec3"),
            0,
            Path("spectrum.png"),
            start_seconds=Decimal(0),
            duration_seconds=Decimal(10),
            input_codec="eac3 secondary",
        ),
    )

    for command in commands:
        option = command.index("-drc_scale")
        assert command[option + 1] == "0"
        assert option < command.index("-i")


def test_non_ac3_pcm_qc_inputs_do_not_receive_decoder_drc_option() -> None:
    commands = (
        pcm_hash_command(Path("input.flac"), input_codec="flac"),
        analysis_command(
            Path("input.thd"), 0, Path("analysis.log"), input_codec="truehd"
        ),
        spectrum_command(
            Path("input.dts"),
            0,
            Path("spectrum.png"),
            start_seconds=Decimal(0),
            duration_seconds=Decimal(10),
            input_codec="dts",
        ),
    )

    assert all("-drc_scale" not in command for command in commands)


def _png(path: Path, bit_depth: int) -> None:
    signature = b"\x89PNG\r\n\x1a\n"
    data = struct.pack(">IIBBBBB", 1, 1, bit_depth, 2, 0, 0, 0)
    chunk = (
        struct.pack(">I", len(data))
        + b"IHDR"
        + data
        + struct.pack(">I", zlib.crc32(b"IHDR" + data))
    )
    path.write_bytes(signature + chunk)


def test_png_high_bit_depth_policy(tmp_path: Path) -> None:
    path = tmp_path / "native.png"
    _png(path, 16)
    assert inspect_png(path, require_high_bit_depth=True).high_bit_depth
    _png(path, 8)
    with pytest.raises(ValueError, match="higher than 8-bit"):
        inspect_png(path, require_high_bit_depth=True)


@pytest.mark.parametrize(
    ("source_hdr10", "hdr_native", "expected_matrix"),
    [(True, True, "m=bt2020nc"), (False, True, "m=bt709")],
)
def test_native_png_conversion_keeps_yuv_matrix_until_rgb_format(
    source_hdr10: bool, hdr_native: bool, expected_matrix: str
) -> None:
    command = extract_png_command(
        Path("input.mkv"),
        10,
        Path("frame.png"),
        source_hdr10=source_hdr10,
        hdr_native=hdr_native,
    )
    filters = command[command.index("-vf") + 1]
    assert expected_matrix in filters
    assert "m=gbr" not in filters
    assert "format=gbrp16le" in filters


def test_timestamp_png_extraction_seeks_before_input_without_global_frame_scan() -> (
    None
):
    command = extract_png_at_timestamp_command(
        Path("encode.mkv"),
        Decimal("3301.256"),
        Path("frame.png"),
        hdr_native=True,
    )
    assert command.index("-ss") < command.index("-i")
    assert command.index("-seek_timestamp") < command.index("-ss")
    assert command[command.index("-seek_timestamp") + 1] == "1"
    assert command[command.index("-ss") + 1] == "3289.256"
    assert "-accurate_seek" in command
    assert command[command.index("-i") + 2 : command.index("-map")] == ["-ss", "12"]
    filters = command[command.index("-vf") + 1]
    assert "select=" not in filters
    assert "format=gbrp16le" in filters
    assert command[command.index("-frames:v") + 1] == "1"
    assert command[command.index("-fps_mode") + 1] == "passthrough"
    assert command[command.index("-update") + 1] == "1"
    assert "-vsync" not in command
    assert command[-1] == "frame.png"


def test_release_grade_pair_plan_is_balanced_distributed_and_not_clustered() -> None:
    frames = _frames("IPB" * 800)
    pairs = select_frame_pairs(
        frames,
        frames,
        total_pairs=recommended_comparison_pair_count(24),
        timeline_frames=len(frames),
        dual_type_match=True,
    )
    assert len(pairs) == 24
    assert {
        category: sum(pair.category == category for pair in pairs) for category in "IPB"
    } == {"I": 8, "P": 8, "B": 8}
    indexes = [pair.presentation_index for pair in pairs]
    assert indexes == sorted(indexes)
    assert all(right - left >= 25 for left, right in zip(indexes, indexes[1:]))
    assert indexes[0] > len(frames) * 0.02
    assert indexes[-1] < len(frames) * 0.98


def test_too_few_coinciding_i_frames_reduce_the_i_share_not_the_pair_count() -> None:
    # A long-GOP encode: an I-frame only every 400 frames; the source has an
    # I-frame there too only three times, so eight dual-type I pairs cannot exist.
    length = 2400
    encoded_types = ["P" if index % 3 == 1 else "B" for index in range(length)]
    source_types = list(encoded_types)
    for index in range(0, length, 400):
        encoded_types[index] = "I"
    for index in (400, 1200, 2000):
        source_types[index] = "I"
    encoded = _frames("".join(encoded_types))
    source = _frames("".join(source_types))

    with pytest.raises(FrameSelectionError, match="I frame"):
        select_frame_pairs(encoded, source, total_pairs=24, timeline_frames=length, dual_type_match=True)

    pairs, adjusted = select_frame_pairs_reducing_i(
        encoded, source, total_pairs=24, timeline_frames=length, dual_type_match=True
    )
    assert len(pairs) == 24
    assert adjusted is not None and adjusted["I"] <= 3 and sum(adjusted.values()) == 24
    counts = {category: sum(pair.category == category for pair in pairs) for category in "IPB"}
    assert counts == adjusted
    assert all(pair.dual_type_match for pair in pairs)


def test_scarce_i_frames_are_placed_before_the_plentiful_p_and_b() -> None:
    # The I Want Your Sex 4K job (3.11.3): short sample windows, an I-frame
    # on both sides in only eight of them. Placed in timeline order, each I
    # sat next to an already chosen P or B and the plan failed with eight
    # usable I-frames there.
    length = 120_000
    windows = [k * 4_800 for k in range(25)]
    sampled = [start + offset for start in windows for offset in range(48)]
    i_windows = {windows[k] for k in (1, 4, 7, 10, 13, 16, 19, 22)}
    encoded, source = [], []
    for index in sampled:
        kind = "I" if index in i_windows else ("P" if index % 3 == 1 else "B")
        pts = Decimal(index) / Decimal(24)
        encoded.append(FrameRecord(presentation_index=index, pts_seconds=pts, pict_type=kind))
        source.append(FrameRecord(presentation_index=index, pts_seconds=pts, pict_type=kind))

    pairs, adjusted = select_frame_pairs_reducing_i(
        encoded, source, total_pairs=24, timeline_frames=length, dual_type_match=True
    )

    assert adjusted is None
    assert {category: sum(pair.category == category for pair in pairs) for category in "IPB"} == {
        "I": 8, "P": 8, "B": 8,
    }
    indexes = sorted(pair.presentation_index for pair in pairs)
    assert min(right - left for left, right in zip(indexes, indexes[1:])) >= length // 96


def test_enough_i_frames_keep_the_requested_split() -> None:
    frames = _frames("IPB" * 800)
    pairs, adjusted = select_frame_pairs_reducing_i(
        frames, frames, total_pairs=24, timeline_frames=len(frames), dual_type_match=True
    )
    assert adjusted is None
    assert len(pairs) == 24


def test_no_coinciding_i_frame_still_needs_review() -> None:
    encoded = _frames("I" + "PB" * 600)
    source = _frames("P" + "PB" * 600)
    with pytest.raises(FrameSelectionError):
        select_frame_pairs_reducing_i(
            encoded, source, total_pairs=24, timeline_frames=len(encoded), dual_type_match=True
        )


def test_release_grade_pair_count_has_explicit_bounds() -> None:
    with pytest.raises(ValueError, match="between 20 and 50"):
        recommended_comparison_pair_count(5)
    with pytest.raises(ValueError, match="between 20 and 50"):
        recommended_comparison_pair_count(51)


def test_native_yuv_metrics_crop_active_picture_and_keep_per_plane_stats() -> None:
    crop = CropMargins(left=220, right=220)
    command = native_yuv_metric_command(
        Path("reference.y4m"),
        Path("encode.y4m"),
        Path("sample.ssim.log"),
        Path("sample.psnr.log"),
        crop=crop,
    )
    filters = command[command.index("-filter_complex") + 1]
    assert filters.count("crop=iw-440:ih-0:220:0") == 2
    assert "gbr" not in filters and "rgb" not in filters
    assert "ssim=stats_file=" in filters and "psnr=stats_file=" in filters

    values = parse_ffmpeg_metric_stats("n:1 Y:0.991 U:0.998 V:0.997 All:0.993 (20.0)\n")
    assert values["Y"] == pytest.approx(0.991)
    assert values["U"] == pytest.approx(0.998)
    assert values["V"] == pytest.approx(0.997)
    assert values["All"] == pytest.approx(0.993)


def test_metric_stats_keep_non_finite_values_as_text() -> None:
    # Identical planes make FFmpeg print ``psnr_*:inf``.  A float infinity
    # would be averaged as a number and serialised as the non-standard
    # ``Infinity`` JSON token, so it has to stay textual like NaN does.
    values = parse_ffmpeg_metric_stats(
        "n:1 mse_avg:0.00 psnr_avg:inf psnr_y:inf psnr_u:inf psnr_v:nan\n"
    )
    assert values["psnr_avg"] == "inf"
    assert values["psnr_y"] == "inf"
    assert values["psnr_v"] == "nan"
    assert values["mse_avg"] == 0.0
    assert parse_ffmpeg_metric_stats("n:1 All:1.000000 (inf)\n")["All"] == 1.0


def test_cropdetect_modal_result_and_native_y4m_extraction() -> None:
    crop = parse_cropdetect(
        "\n".join(
            [
                "frame=1 crop=1480:1080:220:0",
                "frame=2 crop=1478:1080:222:0",
                "frame=3 crop=1480:1080:220:0",
                "frame=4 crop=1480:1080:220:0",
            ]
        ),
        source_width=1920,
        source_height=1080,
    )
    assert crop == CropMargins(left=220, top=0, right=220, bottom=0)
    command = extract_y4m_at_timestamp_command(
        Path("encode.mkv"),
        Decimal("120"),
        Path("frame.y4m"),
        crop=crop,
    )
    assert command[command.index("-ss") + 1] == "108"
    assert command[command.index("-vf") + 1] == "crop=iw-440:ih-0:220:0"
    assert command[command.index("-f") + 1] == "yuv4mpegpipe"
    assert command[-1] == "frame.y4m"


def test_all_single_png_commands_use_non_sequence_image2_options() -> None:
    commands = (
        extract_png_command(Path("input.mkv"), 1, Path("native.png"), hdr_native=True),
        annotate_comparison_png_command(
            Path("native.png"),
            Path("proof.png"),
            image_role="ENCODE",
            presentation_index=1,
            pict_type="P",
        ),
    )
    for command in commands:
        assert "-vsync" not in command
        assert command[command.index("-fps_mode") + 1] == "passthrough"
        assert command[command.index("-update") + 1] == "1"


@pytest.mark.parametrize(
    ("image_role", "pict_type"),
    [("SOURCE", "I"), ("ENCODE", "P"), ("ENCODE", "B")],
)
def test_comparison_png_annotation_has_lossless_external_metadata_header(
    image_role: str, pict_type: str
) -> None:
    command = annotate_comparison_png_command(
        Path("clean.png"),
        Path("comparison.png"),
        image_role=image_role,  # type: ignore[arg-type]
        presentation_index=1234,
        pict_type=pict_type,
    )

    filters = command[command.index("-vf") + 1]
    assert "pad=iw:ih+max(40\\,ih/16)" in filters
    assert "fontsize=max(10\\,min(h/34\\,w/44))" in filters
    assert (
        f"text='{image_role} | 0-BASED INDEX 000001234 | {pict_type}-FRAME'" in filters
    )
    assert "format=rgb48be" in filters
    assert command[command.index("-pix_fmt") + 1] == "rgb48be"
    assert command[command.index("-c:v") + 1] == "png"
    # Per-row filter choice: smaller published PNGs, still lossless.
    assert command[command.index("-pred") + 1] == "mixed"
    assert command[-1] == "comparison.png"


def test_transformed_source_annotation_does_not_claim_a_native_picture_type() -> None:
    command = annotate_comparison_png_command(
        Path("clean.png"),
        Path("comparison.png"),
        image_role="SOURCE",
        presentation_index=42,
        pict_type="B",
        matched_to_type=True,
    )

    filters = command[command.index("-vf") + 1]
    assert "SOURCE | 0-BASED INDEX 000000042 | MATCHED TO B-FRAME" in filters

    with pytest.raises(ValueError, match="only for SOURCE"):
        annotate_comparison_png_command(
            Path("clean.png"),
            Path("comparison.png"),
            image_role="ENCODE",
            presentation_index=42,
            pict_type="B",
            matched_to_type=True,
        )


def test_official_vmaf_cli_plan_uses_y4m_sidecars() -> None:
    command = standalone_vmaf_command(
        Path("reference.y4m"), Path("encode.y4m"), Path("vmaf.json")
    )
    assert command[0] == "vmaf"
    assert "--json" in command
    assert "float_ms_ssim" in command


def test_vmaf_only_plan_drops_the_slow_extra_features() -> None:
    command = standalone_vmaf_command(
        Path("reference.y4m"),
        Path("encode.y4m"),
        Path("vmaf.json"),
        threads=8,
        features=(),
    )
    assert "--feature" not in command
    assert command[command.index("--threads") + 1] == "8"
    assert command[command.index("--model") + 1] == "version=vmaf_v0.6.1"
    with pytest.raises(ValueError, match="cannot be negative"):
        standalone_vmaf_command(
            Path("a.y4m"), Path("b.y4m"), Path("c.json"), threads=-1
        )


def test_streamed_vmaf_wrapper_records_hdr_mode() -> None:
    command = streamed_vmaf_command(
        Path("reference.vpy"),
        Path("encode.mkv"),
        Path("vmaf.json"),
        hdr10=True,
        model_4k=True,
    )
    assert command[0] == "bdencode-vmaf"
    assert "--hdr10" in command
    assert command[command.index("--model") + 1] == "vmaf_4k_v0.6.1"


def test_streamed_vmaf_wrapper_adds_the_speed_options_only_when_asked() -> None:
    plain = streamed_vmaf_command(
        Path("reference.vpy"), Path("encode.mkv"), Path("vmaf.json"), hdr10=False
    )
    assert plain == [
        "bdencode-vmaf",
        "--script",
        "reference.vpy",
        "--encoded",
        "encode.mkv",
        "--output",
        "vmaf.json",
    ]

    fast = streamed_vmaf_command(
        Path("reference.vpy"),
        Path("encode.mkv"),
        Path("vmaf.json"),
        hdr10=False,
        threads=8,
        vmaf_only=True,
        fifo_root=Path("cache/vmaf"),
    )
    assert fast[: len(plain)] == plain
    assert fast[len(plain) :] == [
        "--threads",
        "8",
        "--vmaf-only",
        "--fifo-root",
        str(Path("cache/vmaf")),
    ]
    with pytest.raises(ValueError, match="cannot be negative"):
        streamed_vmaf_command(
            Path("a.vpy"), Path("b.mkv"), Path("c.json"), hdr10=False, threads=-2
        )


@pytest.mark.parametrize(
    "stream",
    [
        {"codec_type": "audio", "channels": 2},
        {"codec_type": "audio", "sample_rate": "48000"},
        {"codec_type": "audio", "sample_rate": None, "channels": 2},
        {"codec_type": "audio", "sample_rate": "48000", "channels": "stereo"},
    ],
)
def test_audio_probe_missing_stream_fields_raise_a_reviewable_value_error(
    stream: dict[str, object],
) -> None:
    with pytest.raises(ValueError, match="sample_rate and channels"):
        parse_audio_probe({"streams": [stream]})


def test_tracker_jobs_select_an_explicit_b_heavy_split() -> None:
    from bdencode.qc.video import tracker_type_counts

    frames = _frames("IPBB" * 600)
    pairs = select_frame_pairs(
        frames,
        frames,
        total_pairs=24,
        timeline_frames=len(frames),
        dual_type_match=True,
        type_counts=tracker_type_counts(24),
    )
    counts = {category: sum(pair.category == category for pair in pairs) for category in "IPB"}
    assert counts == {"I": 6, "P": 6, "B": 12}
    with pytest.raises(ValueError, match="positive count for each of I, P and B"):
        select_frame_pairs(frames, frames, type_counts={"B": 12})
