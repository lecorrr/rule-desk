from ruledesk.core.search import searchable


def test_searchable_text_has_nothing_but_words() -> None:
    assert searchable("  №15 — «Оплата»;\tза\nоренду ") == "no15 оплата за оренду".translate(
        str.maketrans("no", "nо")  # the Latin o of the folded № reads as a Cyrillic one
    )
