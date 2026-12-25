import pytest
from samples import FILES, RULES, TREASURY, iban

from ruledesk.core.model import Action, RuleList
from ruledesk.core.reading import (
    MAX_FILE_CHARS,
    Problem,
    UnreadableError,
    lines_of,
    read_model,
    read_rules,
)


def problems(**changed: str) -> list[Problem]:
    files = FILES | {
        {"rules": "rules.yaml", "treasury": "lists/treasury.yaml"}[k]: v for k, v in changed.items()
    }
    with pytest.raises(UnreadableError) as caught:
        read_rules(files)
    return caught.value.problems


def test_rules_are_read_with_the_lists_they_name() -> None:
    rules = read_rules(FILES)
    assert [(rule.id, rule.action) for rule in rules.rules] == [
        ("budget", Action.POST),
        ("too-large", Action.REVIEW),
    ]
    assert rules.rules[0].when.amount is not None
    assert rules.rules[0].when.amount.at_most == 100_000_000
    assert rules.lists["treasury"].entries == {"99000001"}


def test_the_digest_is_about_meaning() -> None:
    rules = read_rules(FILES)
    other_look = RULES.replace("# правила\n", "").replace("1 000 000.00", '"1000000"')
    unused = {"lists/unused.yaml": TREASURY}
    assert read_rules(FILES | {"rules.yaml": other_look} | unused).digest == rules.digest
    assert (
        read_rules(FILES | {"rules.yaml": RULES.replace("500 000", "500 001")}).digest
        != rules.digest
    )
    longer = TREASURY.replace("'99000001'", "'99000001', '12345678'")
    assert read_rules(FILES | {"lists/treasury.yaml": longer}).digest != rules.digest


@pytest.mark.parametrize(
    ("old", "new", "line", "text"),
    [
        ("at_most", "atmost", 8, "rules.1.when.amount.atmost: такого ключа немає"),
        (
            "action: post",
            "action: pay",
            5,
            "rules.1.action: має бути одне з: 'post', 'review', 'reject'",
        ),
        (
            "1 000 000.00",
            "1.000.000",
            8,
            "rules.1.when.amount.at_most: «1.000.000» не схоже на суму",
        ),
        ("1 000 000.00", "0", 8, "поза межами"),
        ("08:00-20:00", "20:00-08:00", 9, "має починатися раніше"),
        ("08:00-20:00", "8-20", 9, "«8-20» не схоже на проміжок часу"),
        ("08:00-20:00", "08:00-20:00, outside: 09:00-10:00", 9, "або between, або outside"),
        ("1 000 000.00", "[1]", 8, "сума має бути текстом"),
        ('over: "500 000"', "{over: 2.00, at_most: 2.00}", 15, "over має бути меншим за at_most"),
        ("{in_list: treasury}", "{}", 7, "умова порожня; можливі: in_list, not_in_list"),
        ("title: Великі суми", 'title: "Великі\\tсуми"', 12, "має бути в один рядок"),
        (
            "in_list: treasury",
            "in_list: tresury",
            7,
            "rules.1.when.payee.in_list: немає списку «tresury»",
        ),
        ("payee: {in", "client: {in", 7, None),
        ("id: too-large", "id: budget", 11, "rules.2.id: id «budget» уже зайнятий"),
        ("id: too-large", "id: default", 11, "rules.2.id: id «default» уже зайнятий"),
        ('over: "500 000"', "", 15, "rules.2.when.amount: тут мають бути ключі"),
        ("{action: review, title: Н", "{action: post, title: Н", 17, "default: не може бути post"),
        ("    title: Великі суми\n", "", 11, "rules.2.title: бракує цього ключа"),
        ("rules:\n", "lists: {}\nrules:\n", 2, "списки лежать у теці lists/"),
        (
            "    action: review\n",
            "    action: review\n    action: post\n",
            14,
            "ключ «action» уже є вище",
        ),
        ("{in_list: treasury}", "&x {in_list: treasury}", 7, "якорі"),
        ("{in_list: treasury}", "!!python/none {}", 7, "теги"),
        ("rules:\n", "rules:\n\t", 3, "це не YAML"),
        ("title: Великі суми", "title: Великі\x07суми", 0, "це не YAML: недопустимий символ"),
    ],
)
def test_a_mistake_is_named_with_its_line(old: str, new: str, line: int, text: str | None) -> None:
    changed = RULES.replace(old, new)
    assert changed != RULES
    if text is None:  # not a mistake at all: the list holds codes, and clients have codes
        assert read_rules(FILES | {"rules.yaml": changed}).lists.keys() == {"treasury"}
        return
    found = problems(rules=changed)
    assert [(p.path, p.line) for p in found] == [("rules.yaml", line)]
    assert text in found[0].text


def test_every_mistake_is_named_at_once() -> None:
    changed = RULES.replace("action: post", "action: pay").replace('"500 000"', "багато")
    changed = changed.replace("Нічого не підійшло", "Ні")
    assert [problem.line for problem in problems(rules=changed)] == [5, 16, 17]


def test_the_mistakes_of_every_list_are_named_at_once() -> None:
    files = FILES | {"lists/treasury.yaml": "kind: [", "lists/a.yaml": "kind: nothing\n"}
    with pytest.raises(UnreadableError) as caught:
        read_rules(files)
    assert [(problem.path, problem.line) for problem in caught.value.problems] == [
        ("lists/a.yaml", 1),
        ("lists/a.yaml", 1),
        ("lists/a.yaml", 1),
        ("lists/treasury.yaml", 2),
    ]


@pytest.mark.parametrize(
    ("text", "line", "expected"),
    [
        ("", 0, "файл порожній"),
        ("- a\n- b\n", 1, "тут мають бути ключі"),
        ("rules: []\ndefault: {action: post, title: Людина}\n", 1, "rules: треба щонайменше 1"),
        (RULES + "---\na: b\n", 18, "один документ YAML"),
        ("[" * 40, 1, "завелика вкладеність"),
        ("? [a]\n: b\n", 1, "ключем може бути лише текст"),
        ("a: " + "x" * (MAX_FILE_CHARS - 2), 0, "файл завеликий"),
        ("a: " + "x" * (MAX_FILE_CHARS - 3), 1, "a: такого ключа немає"),
        ("rules:\n  - id: \ufffd\n    title: \ufffd\n", 2, "файл має бути в UTF-8"),
    ],
)
def test_a_file_that_is_no_rule_file(text: str, line: int, expected: str) -> None:
    found = problems(rules=text)
    assert (found[0].path, found[0].line) == ("rules.yaml", line)
    assert expected in found[0].text


def test_a_list_has_to_fit_its_kind_even_when_no_rule_names_it() -> None:
    wrong = TREASURY.replace("99000001", "9900000")
    assert "код із 8 чи 10 цифр: 9900000" in problems(treasury=wrong)[0].text
    for wrong in (iban(5)[:-1] + "9", iban(5)[:-1], iban(5).replace("UA", "PL")):
        unused = f"kind: iban\ntitle: Рахунки\nentries: [{wrong}]\n"
        with pytest.raises(UnreadableError, match=r"lists/unused\.yaml:1: не IBAN з правильними"):
            read_rules(FILES | {"lists/unused.yaml": unused})


def test_an_account_list_does_not_fit_a_client() -> None:
    accounts = f"kind: iban\ntitle: Рахунки\nentries: [{iban(5)}]\n"
    rules = RULES.replace("payee: {in_list", "client: {in_list")
    assert "не того виду для client.in_list" in problems(rules=rules, treasury=accounts)[0].text


def test_the_rules_file_has_to_be_there() -> None:
    with pytest.raises(UnreadableError) as caught:
        read_rules({"lists/treasury.yaml": TREASURY})
    assert caught.value.problems == [Problem("rules.yaml", 0, "немає такого файлу")]
    with pytest.raises(UnreadableError) as caught:
        read_model(RuleList, FILES, "policy.yaml")
    assert caught.value.problems == [Problem("policy.yaml", 0, "немає такого файлу")]


def test_a_problem_names_as_much_as_is_known() -> None:
    assert str(Problem("rules.yaml", 3, "не так")) == "rules.yaml:3: не так"
    assert str(Problem("rules.yaml", 0, "не так")) == "rules.yaml: не так"
    assert str(Problem("", 0, "не так")) == "не так"


def test_where_a_rule_starts() -> None:
    assert lines_of(FILES, "rules.yaml", ("rules", 0), ("rules", 1), ("rules", 9)) == [3, 11, 2]
