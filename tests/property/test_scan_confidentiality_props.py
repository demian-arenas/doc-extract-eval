"""Property tests for the confidentiality scanner's n-gram matching."""

from __future__ import annotations

from collections.abc import Callable

from hypothesis import given
from hypothesis import strategies as st

from tools import scan_confidentiality as scan

SALT = "11" * 16
TERM_TOKENS = ("zorblax", "quantum")
DENYLIST = scan.Denylist(SALT, {scan.ngram_hash(SALT, " ".join(TERM_TOKENS)): "test_category"})

filler_word = st.text(alphabet="abcdefghijklmnopqrstuvwxy0123456789", min_size=1, max_size=8)
separator = st.sampled_from([" ", "  ", "\t", "-", ", ", "\n", " | ", "_", "."])
casing = st.sampled_from([str.lower, str.upper, str.title])


def join(words: list[str], seps: list[str]) -> str:
    out = []
    for i, word in enumerate(words):
        out.append(word)
        out.append(seps[i % len(seps)])
    return "".join(out)


@given(
    before=st.lists(filler_word, max_size=12),
    after=st.lists(filler_word, max_size=12),
    seps=st.lists(separator, min_size=1, max_size=5),
    inner=separator,
    case=casing,
)
def test_term_is_found_on_its_first_line_wherever_it_sits(
    before: list[str], after: list[str], seps: list[str], inner: str, case: Callable[[str], str]
) -> None:
    prefix = join(before, seps)
    term = case(TERM_TOKENS[0]) + inner + case(TERM_TOKENS[1])
    text = prefix + " " + term + " " + join(after, seps)
    expected_line = (prefix + " ").count("\n") + 1

    assert (expected_line, "test_category") in scan.scan_text(text, DENYLIST)


@given(words=st.lists(filler_word, max_size=40), seps=st.lists(separator, min_size=1, max_size=5))
def test_text_without_the_term_tokens_never_hits(words: list[str], seps: list[str]) -> None:
    # The filler alphabet lacks "z", so no filler token can equal a term token.
    assert scan.scan_text(join(words, seps), DENYLIST) == []
