"""A laced Matroska TrueHD track can hold a packet without any timestamp."""

from __future__ import annotations

from decimal import Decimal

import pytest

from bdencode.qc.audio import parse_audio_probe


def _document(times: list[str | None]) -> dict:
    return {
        "packets": [
            {"stream_index": 1} if time is None else {"stream_index": 1, "pts_time": time}
            for time in times
        ],
        "streams": [
            {
                "index": 1,
                "codec_type": "audio",
                "codec_name": "truehd",
                "sample_rate": "48000",
                "channels": 8,
                "nb_read_packets": str(len(times)),
            }
        ],
    }


def test_an_untimed_packet_inside_the_track_does_not_change_the_result() -> None:
    timed = parse_audio_probe(_document(["0.000", "0.001", "0.002", "0.003"]))
    laced = parse_audio_probe(_document(["0.000", None, "0.002", "0.003"]))
    assert laced.duration == timed.duration == Decimal("0.004")


@pytest.mark.parametrize(
    "times",
    [
        [None, "0.001", "0.002"],
        ["0.000", "0.001", None],
        ["0.000", *[None] * 17, "0.018", "0.019"],
    ],
)
def test_a_missing_edge_or_long_run_is_still_refused(times: list[str | None]) -> None:
    with pytest.raises(ValueError):
        parse_audio_probe(_document(times))
