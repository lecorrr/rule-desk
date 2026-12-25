"""The same texts that go to the products, for a terminal."""

from __future__ import annotations

import unicodedata

from ruledesk.core.text import Block, Blocks, Bullets, Heading, Line, Link, Paragraph, Table

_ORDERS = {"Cc", "Cf", "Zl", "Zp"}
"""Characters that move the cursor, start a line or turn the direction of the text."""


def visible(text: str) -> str:
    """One line of text from outside, which shows up as text and does nothing else."""
    if text.isprintable():
        return text
    return "".join("\ufffd" if unicodedata.category(one) in _ORDERS else one for one in text)


def _line(line: Line) -> str:
    return visible(line.text if isinstance(line, Link) else line)


def _table(table: Table) -> str:
    rows = [tuple(map(_line, row)) for row in table.rows]
    if any(table.header):
        rows.insert(0, tuple(map(_line, table.header)))
    widths = [max(map(len, column)) for column in zip(*rows, strict=True)]
    return "\n".join(
        "  ".join(cell.ljust(width) for cell, width in zip(row, widths, strict=True)).rstrip()
        for row in rows
    )


def _block(block: Block) -> str:
    match block:
        case Heading():
            return f"\n{_line(block.text)}\n{'-' * len(block.text)}"
        case Paragraph():
            return "".join(map(_line, block.lines))
        case Bullets():
            return "\n".join(f"  - {_line(item)}" for item in block.items)
        case Table():
            return _table(block)


def plain(blocks: Blocks) -> str:
    return "\n".join(map(_block, blocks)).strip("\n")
