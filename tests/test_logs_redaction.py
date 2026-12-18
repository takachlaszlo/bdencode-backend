"""Authorization headers lose their credential whatever the scheme."""

from __future__ import annotations

import pytest

from bdencode.logs import sanitize_text


@pytest.mark.parametrize(
    "line",
    [
        "Authorization: Bearer abc.def",
        "Authorization: Basic dXNlcjpodW50ZXIy",
        "authorization=Token abc.def",
        "Authorization: Digest abc.def",
        "Authorization: abc.def",
    ],
)
def test_the_authorization_credential_is_redacted(line: str) -> None:
    cleaned = sanitize_text(line, public=False)

    assert "abc.def" not in cleaned and "dXNlcjpodW50ZXIy" not in cleaned
    assert cleaned.endswith("<redacted>")
