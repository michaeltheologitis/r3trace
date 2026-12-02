"""The README's headings that the paper links to."""

from pathlib import Path

import pytest

README = Path(__file__).parent.parent / "README.md"


@pytest.mark.parametrize(
    ("heading", "anchor"),
    [
        ("### Mac (Apple silicon)", "#mac-apple-silicon"),
        ("### Windows (10, 11)", "#windows-10-11"),
    ],
)
def test_the_headings_the_paper_links_to_keep_their_words(heading, anchor):
    lines = README.read_text(encoding="utf-8").splitlines()

    assert lines.count(heading) == 1, (
        f"the paper links to {anchor}, which is this heading"
    )
