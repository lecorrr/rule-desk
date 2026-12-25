import pytest
from samples import REPOSITORY, TREASURY, iban, rules_file

from ruledesk.core.inspecting import Inspection, inspect, is_ours
from ruledesk.core.reading import Problem, read_rules


def found(files: dict[str, str] | None = None, main: dict[str, str] | None = None) -> Inspection:
    return inspect(REPOSITORY | (files or {}), REPOSITORY | (main or {}))


def test_good_files_leave_nothing_to_say() -> None:
    result = found()
    assert (result.problems, result.remarks, result.policy_changes) == ((), (), False)
    assert result.rules == read_rules(REPOSITORY)
    assert result.policy is not None
    assert result.policy.reviewers == {"o.koval", "i.bondar"}


def test_only_some_files_of_a_repository_say_anything_about_the_rules() -> None:
    paths = ["rules.yaml", "cases.yaml", "policy.yaml", "lists/treasury.yaml"]
    assert [*filter(is_ours, [*paths, "README.md", "docs/rules.yaml", "old/lists/a.yaml"])] == paths


def test_the_policy_is_the_one_on_the_main_branch() -> None:
    """A pull request cannot appoint its own reviewers."""
    own = REPOSITORY["policy.yaml"].replace("[o.koval, i.bondar]", "[somebody.else]")
    result = found({"policy.yaml": own})
    assert result.policy_changes
    assert result.policy is not None
    assert result.policy.reviewers == {"o.koval", "i.bondar"}


def test_the_rules_on_the_main_branch_are_there_to_compare_with() -> None:
    other = {"rules.yaml": REPOSITORY["rules.yaml"].replace("1 000.00", "2 000.00")}
    assert found(main=other).on_main == read_rules(REPOSITORY | other)
    broken = found(main={"rules.yaml": "rules: ["})
    assert (broken.on_main, broken.problems) == (None, ()), "this change may be what repairs them"


def test_another_look_of_the_policy_is_no_other_policy() -> None:
    assert not found({"policy.yaml": "# інший вигляд\n" + REPOSITORY["policy.yaml"]}).policy_changes


def test_every_file_has_its_mistakes_reported_at_once() -> None:
    result = found(
        {
            "rules.yaml": rules_file().replace("action: post", "action: past"),
            "policy.yaml": REPOSITORY["policy.yaml"].replace("documents: 6", "documents: 0"),
            "cases.yaml": REPOSITORY["cases.yaml"].replace(iban(1), iban(1)[:-1] + "7"),
            "lists/treasury.yaml": TREASURY,
        }
    )
    broken = {problem.path for problem in result.problems}
    assert broken == {"rules.yaml", "policy.yaml", "cases.yaml"}
    assert result.rules is None
    assert result.policy is not None, "the policy on the main branch is fine"
    assert result.remarks == (), "nobody knows which lists the rules name"


def test_a_broken_policy_on_the_main_branch_is_said_to_be_there() -> None:
    result = found(main={"policy.yaml": "reviewers: []\n"})
    assert result.policy is None
    assert result.problems
    for problem in result.problems:
        assert str(problem).startswith("в основній гілці з помилкою policy.yaml")
        assert (problem.path, problem.line) == ("", 0), "the line is not in this change"


@pytest.mark.parametrize(("action", "end"), [("reject", ", і рішення буде інше"), ("post", "")])
def test_a_rule_that_never_fires_is_a_mistake_at_its_line(action: str, end: str) -> None:
    dead = f"""\
  - id: tiny
    title: Дрібні суми
    action: {action}
    when:
      amount: {{at_most: 5.00}}
default:"""
    files = {"rules.yaml": rules_file().replace("default:", dead)}
    (problem,) = found(files).problems
    assert (problem.path, problem.line) == ("rules.yaml", 7)
    assert problem.text == (
        f"правило «tiny» ніколи не спрацює: усі його документи раніше забирає «small»{end}"
    )


def test_a_rule_that_contradicts_itself_is_a_mistake() -> None:
    files = {
        "rules.yaml": rules_file().replace(
            "amount: {at_most: 1 000.00}",
            "client: {in_list: treasury, not_in_list: treasury}",
        ),
        "lists/treasury.yaml": TREASURY,
    }
    assert any("суперечить собі" in one.text for one in found(files).problems)


def test_a_case_that_goes_another_way_is_a_mistake() -> None:
    cases = REPOSITORY["cases.yaml"].replace("amount: 1.00", "amount: 1 000.01")
    (problem,) = found({"cases.yaml": cases}).problems
    assert (problem.path, problem.line) == ("cases.yaml", 2)


def test_a_list_without_a_rule_is_only_a_remark() -> None:
    accounts = f"kind: iban\ntitle: Забутий\nentries: [{iban(1)}]\n"
    result = found({"lists/forgotten.yaml": accounts})
    assert result.problems == ()
    assert result.remarks == (
        Problem("lists/forgotten.yaml", 0, "жодне правило не згадує цей список"),
    )


@pytest.mark.parametrize("missing", ["rules.yaml", "cases.yaml", "policy.yaml"])
def test_a_missing_file_is_a_mistake(missing: str) -> None:
    files = {path: text for path, text in REPOSITORY.items() if path != missing}
    result = inspect(files, REPOSITORY)
    assert [problem.path for problem in result.problems] == [missing]
