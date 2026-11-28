"""Text normalization and sentence segmentation (SPEC §4.3)."""

from __future__ import annotations

from hypothesis import given
from hypothesis import strategies as st

from doc_extract_eval.domain.text import normalize_text, segment_sentences

raw_texts = st.text(alphabet="ab A1.;!?-*\n\r\t é́", max_size=120)


@given(raw_texts)
def test_normalization_is_idempotent_and_line_feed_only(raw: str) -> None:
    text = normalize_text(raw)
    assert "\r" not in text
    assert normalize_text(text) == text


@given(raw_texts)
def test_sentences_are_ordered_disjoint_trimmed_and_non_empty(raw: str) -> None:
    text = normalize_text(raw)
    spans = segment_sentences("a.txt", text)
    previous_end = 0
    for span in spans:
        assert previous_end <= span.start < span.end <= len(text)
        body = text[span.start : span.end]
        assert body == body.strip()
        assert "\n\n" not in body
        previous_end = span.end


@given(raw_texts)
def test_segmentation_only_drops_whitespace_and_bullet_markers(raw: str) -> None:
    text = normalize_text(raw)
    spans = segment_sentences("a.txt", text)
    kept = "".join(text[s.start : s.end] for s in spans)
    dropped = list(text)
    for span in spans:
        dropped[span.start : span.end] = [""] * (span.end - span.start)
    for char in "".join(dropped):
        assert char.isspace() or char in "-*+•0123456789.)"
    assert sum(not c.isspace() for c in kept) + sum(
        not c.isspace() for c in "".join(dropped)
    ) == sum(not c.isspace() for c in text)


@given(raw_texts)
def test_segmentation_is_deterministic_and_relabels_only_the_doc(raw: str) -> None:
    text = normalize_text(raw)
    first = segment_sentences("a.txt", text)
    second = segment_sentences("b.md", text)
    assert [(s.start, s.end) for s in first] == [(s.start, s.end) for s in second]
    assert all(s.doc_id == "b.md" for s in second)


def sentences(text: str) -> list[str]:
    return [text[s.start : s.end] for s in segment_sentences("a.txt", text)]


def test_abbreviations_and_decimals_do_not_split() -> None:
    assert sentences("Pos. 4 – new quantity 120.") == ["Pos. 4 – new quantity 120."]
    assert sentences("Unit price changes to 12.50 per EA.") == [
        "Unit price changes to 12.50 per EA."
    ]
    assert sentences("Addendum No. 3 applies, e.g. to freight. Next one.") == [
        "Addendum No. 3 applies, e.g. to freight.",
        "Next one.",
    ]


def test_terminators_blank_lines_and_bullets_split() -> None:
    assert sentences("Qty is 5; price is 2.10! Done? Yes") == [
        "Qty is 5;",
        "price is 2.10!",
        "Done?",
        "Yes",
    ]
    assert sentences("First line\ncontinues here\n\nSecond para") == [
        "First line\ncontinues here",
        "Second para",
    ]
    assert sentences("Changes:\n- Line 3 qty 40\n2) Line 4 deleted\n• Line 5 net") == [
        "Changes:",
        "Line 3 qty 40",
        "Line 4 deleted",
        "Line 5 net",
    ]


def test_normalization_composes_and_converts_line_endings() -> None:
    assert normalize_text("é\r\nx\ry") == "é\nx\ny"
