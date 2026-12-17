"""Read ffprobe's packet and frame lists without holding them in memory.

A TrueHD track has 1200 access units a second, 8.6 million in two hours.  As
parsed JSON such a list takes about 10 GB; here one row is in memory at a time.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping

# ffprobe indents by four: the list is a member of the document, its rows lie
# one level deeper.  A row may go on over several lines (FFmpeg 5.1 writes a
# frame's side data under it), but only its first line starts like this.
_ROW_START = " " * 8 + "{"
_LIST_ENDS = ("    ]", "    ],")


class ProbeRowsError(ValueError):
    """The probe's output is not a usable JSON document."""


def _opening(key: str) -> str:
    return f'    "{key}": ['


def _rows(lines: Iterable[str]) -> Iterator[str]:
    """The text of each row, up to the end of the list."""

    row: list[str] = []
    for line in lines:
        if line.rstrip("\r\n") in _LIST_ENDS:
            break
        if line.startswith(_ROW_START) and row:
            yield "".join(row)
            row = []
        if line.strip():
            row.append(line)
    if row:
        yield "".join(row)


class ProbeRows:
    """The rows of one ffprobe list; every iteration reads the file again."""

    __slots__ = ("_path", "_key", "_count")

    def __init__(self, path: Path, key: str, count: int) -> None:
        self._path = path
        self._key = key
        self._count = count

    def __len__(self) -> int:
        return self._count

    def __iter__(self) -> Iterator[Any]:
        opening = _opening(self._key)
        seen = 0
        with self._path.open(encoding="utf-8") as handle:
            for line in handle:
                if line.rstrip("\r\n") == opening:
                    break
            for text in _rows(handle):
                try:
                    row = json.loads(text.rstrip().removesuffix(","))
                except json.JSONDecodeError as exc:
                    raise ProbeRowsError(f"{self._path.name} holds a broken row") from exc
                seen += 1
                yield row
        if seen != self._count:
            raise ProbeRowsError(f"{self._path.name} changed while it was read")


def is_row_list(value: object) -> bool:
    return isinstance(value, (list, ProbeRows))


def load_probe(document: Path | str | bytes | Mapping[str, Any], key: str) -> Any:
    """The probe document; the ``key`` list of a file comes as :class:`ProbeRows`.

    A file laid out unlike ffprobe's, and a document that is already in memory,
    is parsed whole.
    """

    if isinstance(document, (str, bytes)):
        return json.loads(document)
    if not isinstance(document, Path):
        return document
    opening = _opening(key)
    rest: list[str] = []
    count = 0
    inside = found = False
    with document.open(encoding="utf-8") as handle:
        for line in handle:
            if not inside:
                rest.append(line)
                if not found and line.rstrip("\r\n") == opening:
                    inside = found = True
            elif line.rstrip("\r\n") in _LIST_ENDS:
                inside = False
                rest.append(line)
            elif line.startswith(_ROW_START):
                count += 1
    if not found:
        return json.loads(document.read_text(encoding="utf-8"))
    # A file cut inside the list has no closing bracket here: it does not parse.
    parsed = json.loads("".join(rest))
    parsed[key] = ProbeRows(document, key, count)
    return parsed


__all__ = ["ProbeRows", "ProbeRowsError", "is_row_list", "load_probe"]
