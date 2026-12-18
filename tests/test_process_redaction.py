"""Command lines shown in logs never carry a passkey, a cookie or a header secret."""

from __future__ import annotations

import pytest

from bdencode.process import redact_argv


@pytest.mark.parametrize(
    ("argv", "secret"),
    [
        (["curl", "--passkey", "0123abcd"], "0123abcd"),
        (["curl", "--passkey=0123abcd"], "0123abcd"),
        (["curl", "--cookie", "nick=a; pass=b"], "pass=b"),
        (["curl", "--header=Authorization: Bearer xyz"], "xyz"),
        (["curl", "--header=Cookie: nick=a"], "nick=a"),
        (["tool", "--opt=token=xyz"], "xyz"),
    ],
)
def test_secrets_are_hidden(argv: list[str], secret: str) -> None:
    assert secret not in " ".join(redact_argv(argv))


@pytest.mark.parametrize(
    "argv",
    [
        ["mkvmerge", "--title=The Secret Life of Pets"],
        ["mkvmerge", "--header=Accept: text/plain"],
        ["mkvmerge", "--output", "/data/out.mkv"],
    ],
)
def test_harmless_arguments_stay(argv: list[str]) -> None:
    assert redact_argv(argv) == argv
