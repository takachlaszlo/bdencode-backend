"""Quoting a value, such as a file name, for an FFmpeg filter graph option."""

from __future__ import annotations

from os import PathLike
from pathlib import PurePath

# Characters av_get_token() treats specially when it reads one option value
# (``key=value:key=value``); whitespace only matters at the ends, but escaping
# it everywhere is harmless.
_OPTION_SPECIAL = frozenset("\\':") | frozenset(" \t\r\n")
# ...and when it reads a filter's whole argument string.
_GRAPH_SPECIAL = frozenset("[],;")


def filter_option_value(value: str | PathLike[str]) -> str:
    """``value`` written so that a filter option receives it unchanged.

    FFmpeg unescapes a filter's arguments twice: the graph parser reads the
    filter's whole argument string (stopping at ``[ ] , ;``), then the option
    parser reads each value (stopping at ``:``).  Both honour ``\\`` and
    ``'…'``.  So escape for the option level first, then quote the result for
    the graph level, a ``'`` inside the quotes written as ``'\\''``.  The
    result is a complete token: do not put it inside further quotes.
    """

    # FFmpeg takes forward slashes on Windows too; a backslash would need escaping.
    text = PurePath(value).as_posix() if isinstance(value, PurePath) else str(value)
    if not any(char in _OPTION_SPECIAL or char in _GRAPH_SPECIAL for char in text):
        # Nothing to protect: keep ordinary paths readable in logs and argv.
        return text
    option ="".join(f"\\{char}" if char in _OPTION_SPECIAL else char for char in text)
    return "'" + option.replace("'", "'\\''") + "'"


def _unescape(text: str) -> str:
    out: list[str] = []
    quoted = False
    index = 0
    while index < len(text):
        char = text[index]
        if char == "'":
            quoted = not quoted
        elif char == "\\" and not quoted and index + 1 < len(text):
            index += 1
            out.append(text[index])
        else:
            out.append(char)
        index += 1
    return "".join(out)


def parse_filter_option_value(token: str) -> str:
    """The value FFmpeg reads back from :func:`filter_option_value` (both levels)."""

    return _unescape(_unescape(token))


__all__ = ["filter_option_value", "parse_filter_option_value"]
