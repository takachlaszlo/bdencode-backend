"""The group of a remux name follows the hyphen that is not part of VC-1, MPEG-2 or DTS-X."""

from __future__ import annotations

import pytest

from bdencode.release_naming import parse_remux_name


@pytest.mark.parametrize(
    ("name", "codec", "group", "last_token"),
    [
        ("Film.1999.1080p.BluRay.REMUX.DTS-HD.MA.5.1.VC-1-GRP", "VC-1", "GRP", "1"),
        ("Film.1999.1080p.BluRay.REMUX.DTS-HD.MA.2.0.MPEG-2-GRP", "MPEG-2", "GRP", "0"),
        ("Film.1999.1080p.BluRay.REMUX.DTS-HD.MA.5.1.VC-1", "VC-1", None, "1"),
        ("Film.2020.2160p.UHD.BluRay.REMUX.HEVC.DTS-X-GRP", "HEVC", "GRP", "DTS-X"),
        ("Film.2020.2160p.UHD.BluRay.REMUX.HEVC.DTS-X.7.1-GRP", "HEVC", "GRP", "7.1"),
        # A group may hold a hyphen of its own.
        ("Film.2020.1080p.BluRay.REMUX.AVC.DTS-HD.MA.5.1-D-Z0N3", "AVC", "D-Z0N3", "5.1"),
        ("Film.2020.1080p.BluRay.REMUX.DTS-HD.MA.5.1.AVC-GRP", "AVC", "GRP", "5.1"),
    ],
)
def test_the_group_is_split_after_hyphenated_tokens(
    name: str, codec: str, group: str | None, last_token: str
) -> None:
    parsed = parse_remux_name(name)

    assert parsed is not None
    assert parsed.codec == codec
    assert parsed.group == group
    assert parsed.tokens[-1].endswith(last_token)


def test_a_name_ending_in_a_bare_hyphen_is_refused() -> None:
    assert parse_remux_name("Film.2020.1080p.BluRay.REMUX.AVC.DTS-HD.MA.5.1-") is None
