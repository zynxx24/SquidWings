"""Reading order for a page of positioned text, shared by PDF text (extract.py) and OCR (local_ocr.py).

A page set in two columns, as books of poems, anthologies, journals and magazines often are, used to come out
line across line: the first line of the left column, then the first line of the right column, so every sentence
was cut in half. Here the page is read the way a person reads it: a heading that runs across the page first,
then the left column top to bottom, then the right one, then whatever runs across the page below.

A column split needs proof, so that a table or a form is never read cell column by cell column:

* a gutter: a vertical band at least ``GUTTER_LINES`` line heights wide, away from the page edges, that
  almost no row reaches into (a heading or a footnote across the page may);
* on both sides at least ``MIN_COLUMN_LINES`` lines of running text, ``MIN_WORDS_PER_LINE`` words on average
  (table cells hold a word or two).

Without that proof the page keeps its old reading order, row by row.

Two more things typesetting does to literary text, fixed in the text itself:

* letter-spaced headings (``P R O L O G``) are joined back into the word;
* a drop cap, the large first letter of a chapter, is joined back onto the rest of its word (``H ujan``).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

GUTTER_LINES = 0.6          # a gutter is at least this many line heights wide (OCR boxes are padded)
EDGE_SHARE = 0.15           # a gutter lies inside the middle 70 % of the text, not at its edge
NARROW = 0.66               # a line narrower than this share of the text width can sit in a column
MIN_COLUMN_LINES = 3
MIN_WORDS_PER_LINE = 2.5
MAX_DEPTH = 3               # up to four columns side by side
SIDE_BY_SIDE = 0.5          # columns overlap at least this share of the shorter one's height
CROSSING_SHARE = 0.25       # rows that may run across a gutter (headings, footnotes) before it is no gutter
BINS = 400                  # the text width is looked at in this many slices
DROP_CAP_LINES = 1.8        # a letter this many line heights tall is a drop cap
STANDALONE_LETTERS = frozenset("AIO")   # a drop cap that may be a word of its own keeps its space
SPACED_LETTERS = re.compile(r"(?<![\w.])(?:[^\W\d_] ){3,}[^\W\d_](?![\w.])")


@dataclass(frozen=True)
class Span:
    """One piece of a line, with its box in page units (y grows downwards)."""

    x0: float
    top: float
    x1: float
    bottom: float
    text: str

    @property
    def height(self) -> float:
        return self.bottom - self.top

    @property
    def width(self) -> float:
        return self.x1 - self.x0


def _median(values: list[float]) -> float:
    ordered = sorted(values)
    return ordered[len(ordered) // 2] if ordered else 0.0


def _rows(spans: list[Span], line: float) -> list[list[Span]]:
    rows: list[list[Span]] = []
    for span in sorted(spans, key=lambda s: (s.top, s.x0)):
        if rows and abs(span.top - rows[-1][0].top) <= 0.5 * line:
            rows[-1].append(span)
        else:
            rows.append([span])
    return rows


def _merged(row: list[Span]) -> Span:
    row = sorted(row, key=lambda s: s.x0)
    return Span(min(s.x0 for s in row), min(s.top for s in row), max(s.x1 for s in row),
                max(s.bottom for s in row), " ".join(s.text for s in row))


def _gutter(spans: list[Span], line: float, rows: int) -> tuple[float, float] | None:
    """The widest vertical band that almost no row reaches into, inside the middle of the text, or None.

    The gap between two words falls somewhere else on every line, so it never leaves a band empty from top to
    bottom; a gutter does. A heading or a footnote may still run across it: up to ``CROSSING_SHARE`` of the rows.
    """
    left, right = min(s.x0 for s in spans), max(s.x1 for s in spans)
    width = right - left
    if width <= 0:
        return None
    step = max(width / BINS, 1e-6)
    cover = [0] * (BINS + 1)
    for span in spans:
        for b in range(int((span.x0 - left) / step), min(BINS, int((span.x1 - left) / step)) + 1):
            cover[b] += 1
    low = max(1, int(CROSSING_SHARE * rows))
    best: tuple[float, float] | None = None
    run = -1
    for b in range(BINS + 2):
        empty = b <= BINS and cover[b] <= low
        if empty and run < 0:
            run = b
        elif not empty and run >= 0:
            x0, x1 = left + run * step, left + b * step
            middle = (x0 + x1) / 2
            if (x1 - x0 >= GUTTER_LINES * line and left + EDGE_SHARE * width <= middle <= right - EDGE_SHARE * width
                    and (best is None or x1 - x0 > best[1] - best[0])):
                best = (x0, x1)
            run = -1
    return best


def _side_by_side(left: list[Span], right: list[Span]) -> bool:
    """Columns run next to each other. Two blocks one above the other (signatures set left and right at
    different heights) read best top to bottom, as they were."""
    top, bottom = max(min(s.top for s in left), min(s.top for s in right)), min(max(s.bottom for s in left), max(s.bottom for s in right))
    shorter = min(max(s.bottom for s in side) - min(s.top for s in side) for side in (left, right))
    return bottom - top >= SIDE_BY_SIDE * shorter


def _running_text(spans: list[Span]) -> bool:
    if len(spans) < MIN_COLUMN_LINES:
        return False
    return sum(len(s.text.split()) for s in spans) / len(spans) >= MIN_WORDS_PER_LINE


def _by_rows(spans: list[Span]) -> list[Span]:
    return sorted(spans, key=lambda s: (s.top, s.x0))


def _split(spans: list[Span], depth: int) -> tuple[list[list[Span]], bool]:
    """Blocks in reading order, and whether any column split was made. In a split, each block holds whole
    lines of one column (the words of a row on one side, joined)."""
    line = _median([s.height for s in spans]) or 1.0
    rows = _rows(spans, line)
    gutter = _gutter(spans, line, len(rows)) if depth < MAX_DEPTH and len(rows) >= 2 * MIN_COLUMN_LINES else None
    if gutter is None:
        return [_by_rows(spans)], False
    middle = (gutter[0] + gutter[1]) / 2
    reach = 0.5 * line

    def crosses(span: Span) -> bool:
        """Its middle in the gutter, or well into both sides. A line that only pokes into the gutter does not."""
        centre = (span.x0 + span.x1) / 2
        return gutter[0] <= centre <= gutter[1] or (span.x0 <= gutter[0] - reach and span.x1 >= gutter[1] + reach)

    blocks: list[list[Span]] = []
    flowing = False      # the last block is read across the page (not a column): what follows may join it
    split = False
    left: list[Span] = []
    right: list[Span] = []
    raw: list[Span] = []       # the section's own spans, for when it turns out not to be columns

    def flow(spans: list[Span]) -> None:
        nonlocal flowing
        if flowing:
            blocks[-1].extend(spans)
        else:
            blocks.append(list(spans))
        flowing = True

    def close_section() -> None:
        nonlocal split, flowing
        if not raw:
            return
        if _running_text(left) and _running_text(right) and _side_by_side(left, right):
            for side in (left, right):
                inner, _ = _split(side, depth + 1)
                blocks.extend(inner)
            split, flowing = True, False
        else:
            flow(_by_rows(raw))

    for row in rows:
        west = [s for s in row if (s.x0 + s.x1) / 2 < middle]
        east = [s for s in row if (s.x0 + s.x1) / 2 >= middle]
        # Words on both sides closer than half the gutter are one line that just has a space where the gutter is.
        bridged = bool(west and east) and min(s.x0 for s in east) - max(s.x1 for s in west) < (gutter[1] - gutter[0]) / 2
        if bridged or any(crosses(s) for s in row):
            # Runs across the gutter: a heading, a full-width line, a footnote. It ends the section above it.
            close_section()
            left, right, raw = [], [], []
            flow([_merged(row)])
            continue
        raw.extend(row)
        if west:
            left.append(_merged(west))
        if east:
            right.append(_merged(east))
    close_section()
    return blocks, split


def blocks(spans: list[Span]) -> tuple[list[list[Span]], bool]:
    """The spans grouped into blocks in reading order (each block read top to bottom, row by row), and
    whether the page was found to have columns. Without columns there is one block in row order."""
    if not spans:
        return [], False
    found, split = _split(list(spans), 0)
    return (found, True) if split else ([_by_rows(list(spans))], False)


def lines(block: list[Span]) -> list[str]:
    """A block's text, one line per row: the spans of a row joined left to right."""
    line = _median([s.height for s in block]) or 1.0
    return [_merged(row).text for row in _rows(block, line)]


def join_drop_caps(spans: list[Span]) -> list[Span]:
    """A drop cap is its own tall box beside the first line of a chapter. Join it to that line's first word."""
    line = _median([s.height for s in spans])
    if not line:
        return spans
    out = list(spans)
    for cap in spans:
        letter = cap.text.strip()
        if len(letter) != 1 or not letter.isupper() or cap.height < DROP_CAP_LINES * line:
            continue
        beside = [s for s in out if s is not cap and s.x0 >= cap.x1 - line * 0.2 and s.x0 - cap.x1 < 2 * line
                  and cap.top - line * 0.5 <= s.top <= cap.top + line * 0.8]
        if not beside:
            continue
        first = min(beside, key=lambda s: (s.top, s.x0))
        if not first.text[:1].islower():
            continue
        glue = " " if letter in STANDALONE_LETTERS else ""
        joined = Span(cap.x0, first.top, first.x1, first.bottom, letter + glue + first.text)
        out = [joined if s is first else s for s in out if s is not cap]
    return out


def join_spaced_letters(text: str) -> str:
    """``P R O L O G`` -> ``PROLOG``: four or more single letters, one space apart, are one letter-spaced word."""
    return SPACED_LETTERS.sub(lambda m: m.group(0).replace(" ", ""), text)


__all__ = ["Span", "blocks", "join_drop_caps", "join_spaced_letters", "lines"]
