"""Unit tests for chunk_text, chunk_markdown and chunk_rows (core/retrieval/chunk.py)."""

from __future__ import annotations

from itertools import pairwise

import pytest

from core.retrieval.chunk import chunk_markdown, chunk_rows, chunk_text

WORDS = " ".join(f"word{n:02d}" for n in range(40))


def test_text_shorter_than_one_chunk_is_one_unchanged_chunk():
    assert chunk_text("a short text", 100, 10) == ["a short text"]


def test_text_exactly_size_is_one_chunk():
    text = "abcde fghij"
    assert chunk_text(text, len(text), 3) == [text]


def test_empty_and_whitespace_text_yield_no_chunk():
    assert chunk_text("", 10, 2) == []
    assert chunk_text("   \n ", 10, 2) == []


@pytest.mark.parametrize(("size", "overlap"), [(10, 10), (10, 11), (0, 0), (-5, 0), (10, -1)])
def test_bad_size_or_overlap_is_rejected(size, overlap):
    with pytest.raises(ValueError):
        chunk_text("some text here", size, overlap)
    with pytest.raises(ValueError):
        chunk_markdown("some text here", size, overlap)
    with pytest.raises(ValueError):
        chunk_rows([], size, overlap)


@pytest.mark.parametrize(("size", "overlap"), [(30, 0), (30, 8), (50, 12), (17, 5)])
def test_no_chunk_is_empty_or_whitespace_only(size, overlap):
    chunks = chunk_text(WORDS, size, overlap)
    assert len(chunks) > 1
    assert all(c.strip() for c in chunks)
    assert all(len(c) <= size for c in chunks)


@pytest.mark.parametrize(("size", "overlap"), [(30, 0), (30, 8), (50, 12), (17, 5)])
def test_every_character_of_the_input_lies_in_some_chunk(size, overlap):
    chunks = chunk_text(WORDS, size, overlap)
    position = 0
    for chunk in chunks:
        at = WORDS.find(chunk, max(0, position - size))
        assert at != -1
        assert at <= position  # no gap before this chunk
        position = max(position, at + len(chunk))
    assert position == len(WORDS)


@pytest.mark.parametrize(("size", "overlap"), [(30, 8), (50, 12), (40, 20)])
def test_consecutive_chunks_overlap_by_at_least_the_overlap(size, overlap):
    chunks = chunk_text(WORDS, size, overlap)
    for first, second in pairwise(chunks):
        assert first[-overlap:] in second


def test_chunks_end_on_word_boundaries_when_a_space_exists():
    for chunk in chunk_text(WORDS, 30, 8)[:-1]:
        assert not chunk.endswith("wor")  # no cut inside a "wordNN" token
        assert chunk.split()[-1].startswith("word") and len(chunk.split()[-1]) == 6


def test_a_word_longer_than_size_is_still_split():
    chunks = chunk_text("x" * 25, 10, 2)
    assert "".join(chunks).count("x") >= 25
    assert all(len(c) <= 10 for c in chunks)


def test_markdown_with_two_headings_gives_two_sections():
    text = "# First\nalpha beta\n\n# Second\ngamma delta\n"
    assert chunk_markdown(text, 100, 0) == ["# First\nalpha beta", "# Second\ngamma delta"]


def test_markdown_text_before_the_first_heading_is_its_own_section():
    assert chunk_markdown("intro\n# A\nbody", 100, 0) == ["intro", "# A\nbody"]


def test_markdown_long_section_is_split_inside_the_section_only():
    text = "# A\n" + WORDS + "\n# B\nshort"
    chunks = chunk_markdown(text, 60, 10)
    assert chunks[-1] == "# B\nshort"
    assert len(chunks) > 3
    assert all(len(c) <= 60 for c in chunks)


def test_chunk_rows_ids_title_and_category():
    rows = [{"id": "a", "title": "T", "category": "c", "text": WORDS}]
    out = chunk_rows(rows, 100, 10)
    assert [r["id"] for r in out][:2] == ["a#000", "a#001"]
    assert all(r["title"] == "T" and r["category"] == "c" for r in out)
    assert len({r["id"] for r in out}) == len(out)


def test_chunk_rows_short_article_is_one_chunk_and_empty_article_is_dropped():
    rows = [
        {"id": "a", "title": "T", "category": "c", "text": "short"},
        {"id": "b", "title": "T", "category": "c", "text": "  "},
    ]
    out = chunk_rows(rows, 100, 0)
    assert [r["id"] for r in out] == ["a#000"]
    assert out[0]["text"] == "short"
