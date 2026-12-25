import pytest

from ruledesk.core.text import documents, of_documents, one_line


@pytest.mark.parametrize(
    ("count", "nominative", "genitive"),
    [
        (0, "0 документів", "0 документів"),
        (1, "1 документ", "1 документа"),
        (2, "2 документи", "2 документів"),
        (4, "4 документи", "4 документів"),
        (5, "5 документів", "5 документів"),
        (11, "11 документів", "11 документів"),
        (12, "12 документів", "12 документів"),
        (13, "13 документів", "13 документів"),
        (14, "14 документів", "14 документів"),
        (21, "21 документ", "21 документа"),
        (111, "111 документів", "111 документів"),
        (1_003, "1\u00a0003 документи", "1\u00a0003 документів"),
    ],
)
def test_a_count_and_its_noun_agree(count: int, nominative: str, genitive: str) -> None:
    assert documents(count) == nominative
    assert of_documents(count) == genitive


@pytest.mark.parametrize("line_end", ["\n", "\r\n", "\v", "\x85", "\u2028", "\u2029", "\n\n"])
def test_text_from_outside_starts_no_lines(line_end: str) -> None:
    assert one_line(f"a{line_end}b") == "a b"
