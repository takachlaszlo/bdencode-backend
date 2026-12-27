from __future__ import annotations

from bdencode.media.bluray import BluRayScanner, ContentKind, PlaylistCandidate, PlaylistSegment


def playlist(playlist_id: str, clips: list[str], seconds: float, recommended: bool = True) -> PlaylistCandidate:
    return PlaylistCandidate(
        playlist_id=playlist_id, duration_seconds=seconds, recommended=recommended,
        segments=tuple(PlaylistSegment(clip, 0.0, 10.0) for clip in clips),
    )


def recommended(*playlists: PlaylistCandidate, content: ContentKind = ContentKind.FILM) -> list[str]:
    result = BluRayScanner._annotate_structure(list(playlists), content)
    return [item.playlist_id for item in result if item.recommended]


def test_a_loop_of_two_clips_is_not_the_film() -> None:
    film = playlist("00001", ["00305"], 6090, recommended=False)
    loop = playlist("00021", ["00304"] + ["00295"] * 199, 16015)
    assert recommended(film, loop) == ["00001"]
    assert recommended(film, loop, content=ContentKind.SERIES) == ["00001"]


def test_a_branching_film_and_a_disc_of_only_loops_keep_their_recommendation() -> None:
    branching = playlist("00800", [f"{n:05d}" for n in range(30)], 7000, recommended=False)
    assert recommended(branching) == ["00800"]
    assert recommended(playlist("00001", ["00001"] * 100, 3000, recommended=False)) == ["00001"]
