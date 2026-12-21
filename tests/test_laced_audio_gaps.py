from __future__ import annotations

import pytest

from bdencode.qc.integrity import parse_packet_timeline


def _timeline(times: list[str | None]) -> dict:
    return {
        "packets": [
            {"size": "10"} if time is None else {"pts_time": time, "dts_time": time, "size": "10"}
            for time in times
        ]
    }


def test_an_untimed_audio_packet_is_interpolated_only_when_allowed() -> None:
    document = _timeline(["0.000", None, "0.002"])
    with pytest.raises(ValueError):
        parse_packet_timeline(document)
    filled = parse_packet_timeline(document, allow_laced_gaps=True)
    assert filled == parse_packet_timeline(_timeline(["0.000", "0.001", "0.002"]))


def test_a_missing_edge_timestamp_is_refused() -> None:
    with pytest.raises(ValueError):
        parse_packet_timeline(_timeline([None, "0.001", "0.002"]), allow_laced_gaps=True)
