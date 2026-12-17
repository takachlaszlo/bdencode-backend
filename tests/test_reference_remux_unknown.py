from pathlib import Path

from bdencode.encode import (
    ReferenceRemuxPlan,
    reference_remux_command,
)


def test_reference_remux_ignores_unknown_input_streams(
    tmp_path: Path,
) -> None:
    plan = ReferenceRemuxPlan(
        disc_root=tmp_path / "disc",
        playlist_id="00803",
        output_path=tmp_path / "reference.mkv",
        angle=1,
    )

    command = reference_remux_command(plan)

    assert "-ignore_unknown" in command
    assert command.index("-ignore_unknown") < command.index("-map")
    assert command[command.index("-map") + 1] == "0"
    assert "-copy_unknown" not in command


def test_the_first_angle_is_number_zero_for_ffmpeg(tmp_path: Path) -> None:
    """``-angle 1`` read the second angle of every multi-angle disc (4.3.11 and older)."""

    def angle_argument(angle: int) -> str:
        command = reference_remux_command(
            ReferenceRemuxPlan(
                disc_root=tmp_path / "disc",
                playlist_id="00803",
                output_path=tmp_path / "reference.mkv",
                angle=angle,
            )
        )
        return command[command.index("-angle") + 1]

    assert angle_argument(1) == "0"
    assert angle_argument(2) == "1"
