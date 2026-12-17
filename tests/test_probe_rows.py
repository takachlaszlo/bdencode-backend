"""Long ffprobe lists are read row by row, with the same result as a whole parse."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict
from decimal import Decimal
from pathlib import Path

import pytest

from bdencode.qc.audio import parse_audio_frame_continuity, parse_audio_probe
from bdencode.qc.integrity import compare_packet_timelines, parse_packet_timeline
from bdencode.qc.probe_rows import ProbeRows, load_probe


def _compact(path: Path, key: str, rows: list[dict], stream: dict) -> Path:
    body = ",\n".join("        " + json.dumps(row) for row in rows)
    path.write_text(
        f'{{\n    "{key}": [\n{body}\n    ],\n    "programs": [\n\n    ],\n'
        f'    "streams": [\n        {json.dumps(stream)}\n    ]\n}}\n',
        encoding="utf-8",
    )
    return path


def _packets(count: int) -> list[dict]:
    return [
        {"pts_time": f"{0.037 + index / 1200:.6f}", "dts_time": "N/A", "size": str(200 + index % 7)}
        for index in range(count)
    ]


def test_a_compact_file_is_read_row_by_row(tmp_path: Path) -> None:
    rows = _packets(500)
    path = _compact(tmp_path / "p.json", "packets", rows, {"index": 1})
    loaded = load_probe(path, "packets")
    assert isinstance(loaded["packets"], ProbeRows)
    assert len(loaded["packets"]) == 500
    assert list(loaded["packets"]) == rows == list(loaded["packets"])
    assert loaded["streams"] == [{"index": 1}]


def test_rows_over_several_lines_are_read_one_by_one(tmp_path: Path) -> None:
    """FFmpeg 5.1 writes a frame's side data on lines of their own."""

    path = tmp_path / "f.json"
    path.write_text(
        """{
    "frames": [
        { "pts_time": "0.000000", "nb_samples": 40,
            "side_data_list": [
                { "side_data_type": "AVMatrixEncoding" },
                { "side_data_type": "Metadata relevant to a downmix procedure" }
            ] },
        { "pts_time": "0.000833", "nb_samples": 40,
            "side_data_list": [
                { "side_data_type": "AVMatrixEncoding" }
            ] }
    ],
    "streams": [
        { "index": 1 }
    ]
}
""",
        encoding="utf-8",
    )
    whole = json.loads(path.read_text(encoding="utf-8"))
    loaded = load_probe(path, "frames")
    assert isinstance(loaded["frames"], ProbeRows)
    assert list(loaded["frames"]) == whole["frames"]
    assert loaded["streams"] == whole["streams"]


def test_the_indented_layout_is_read_too(tmp_path: Path) -> None:
    path = tmp_path / "p.json"
    path.write_text(json.dumps({"packets": _packets(3)}, indent=4), encoding="utf-8")
    assert list(load_probe(path, "packets")["packets"]) == _packets(3)


def test_another_layout_is_parsed_whole(tmp_path: Path) -> None:
    path = tmp_path / "p.json"
    path.write_text(json.dumps({"packets": _packets(3)}), encoding="utf-8")
    assert load_probe(path, "packets")["packets"] == _packets(3)


def test_a_cut_file_is_refused(tmp_path: Path) -> None:
    path = _compact(tmp_path / "p.json", "packets", _packets(50), {"index": 1})
    text = path.read_text(encoding="utf-8")
    path.write_text(text[: text.index("    ]")], encoding="utf-8")
    with pytest.raises(ValueError, match="not valid JSON"):
        parse_packet_timeline(path)


def test_the_timeline_is_the_same_from_file_and_memory(tmp_path: Path) -> None:
    rows = _packets(300) + [{"pts_time": "0.0005", "dts_time": "-0.0105", "duration_time": "0.0015", "size": "9"}]
    from_file = parse_packet_timeline(_compact(tmp_path / "p.json", "packets", rows, {}))
    from_memory = parse_packet_timeline({"packets": rows})
    assert from_file == from_memory
    assert from_file.entries[-1].dts_ms == -11
    assert from_file.entries[-1].duration_ms == 2
    canonical = json.dumps([asdict(item) for item in from_file.entries], sort_keys=True, separators=(",", ":"))
    assert from_file.canonical_sha256 == hashlib.sha256(canonical.encode()).hexdigest()


def test_the_mismatches_are_counted_but_only_ten_are_named() -> None:
    left = parse_packet_timeline({"packets": _packets(40)})
    right = parse_packet_timeline({"packets": [{**row, "size": "1"} for row in _packets(60)]})
    verdict = compare_packet_timelines(left, right)
    assert not verdict.passed
    assert verdict.mismatch_count == 60
    assert verdict.first_mismatch_indexes == tuple(range(10))


def test_the_audio_parsers_take_a_file(tmp_path: Path) -> None:
    stream = {
        "index": 1, "codec_type": "audio", "codec_name": "truehd", "sample_rate": "48000",
        "channels": 8, "time_base": "1/1000", "nb_read_packets": "1200", "nb_read_frames": "1200",
    }
    packets = [{"stream_index": 1, "pts_time": f"{index / 1200:.6f}"} for index in range(1200)]
    probe = parse_audio_probe(_compact(tmp_path / "p.json", "packets", packets, stream))
    assert probe == parse_audio_probe({"packets": packets, "streams": [stream]})
    assert probe.duration is not None and abs(probe.duration - 1) < Decimal("0.00001")

    frames = [
        {"media_type": "audio", "stream_index": 1, "pts_time": f"{index / 1200:.6f}", "nb_samples": 40}
        for index in range(1200)
    ]
    walk = parse_audio_frame_continuity(_compact(tmp_path / "f.json", "frames", frames, stream))
    assert walk == parse_audio_frame_continuity({"frames": frames, "streams": [stream]})
    assert (walk.frame_count, walk.gap_count, walk.total_samples) == (1200, 0, 48000)
