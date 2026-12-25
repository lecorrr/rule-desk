"""What the desk relies on in Bitbucket."""

from __future__ import annotations

import pytest
from world import AUTHOR, DESK, OFFICER, REVIEWER, World

from ruledesk.adapters.bitbucket import Bitbucket
from ruledesk.core.flow import PullRequest
from ruledesk.core.reading import Problem
from ruledesk.core.text import paragraph
from ruledesk.ports import Build, BuildState, RejectedError, Report


def read(bitbucket: Bitbucket, number: int) -> PullRequest:
    found = bitbucket.pull_request(number)
    assert found is not None
    return found


def test_an_open_pull_request(world: World, name: str) -> None:
    author, bitbucket = world.person(AUTHOR), world.bitbucket
    before = bitbucket.main()
    number = author.propose(f"RULE-1 {name}", name, {"rules.yaml": f"# {name}\nrules: []\n"})
    assert number in bitbucket.open_pull_requests()
    found = read(bitbucket, number)
    assert found.id == number
    assert found.title == f"RULE-1 {name}"
    assert found.author == AUTHOR
    assert found.authors == {AUTHOR}
    assert (found.head, found.main) == (author.head(name), before)
    assert found.is_open
    assert found.goes_to_main
    assert found.merge_commit is None
    assert found.approved_by == frozenset()


def test_files_are_those_of_the_commit(world: World, name: str) -> None:
    author, bitbucket = world.person(AUTHOR), world.bitbucket
    old = bitbucket.main()
    text = f"# {name}: «ї»\r\nrules: []\n"
    changed = {"rules.yaml": text, f"lists/{name}.yaml": "c: 3\n", "notes/a b.md": "не наше\n"}
    author.propose(name, name, changed)
    new = bitbucket.files(author.head(name))
    assert new["rules.yaml"] == text
    assert new[f"lists/{name}.yaml"] == "c: 3\n"
    assert "policy.yaml" in new
    assert "notes/a b.md" not in new
    assert name not in bitbucket.files(old)["rules.yaml"]


def test_ancestors(world: World, name: str) -> None:
    author, bitbucket = world.person(AUTHOR), world.bitbucket
    main = bitbucket.main()
    author.propose(name, name, {"rules.yaml": f"# {name}\n"})
    head = author.head(name)
    assert bitbucket.contains(head, main)
    assert bitbucket.contains(head, head)
    assert not bitbucket.contains(main, head)


def test_an_approval_is_for_one_commit(world: World, name: str) -> None:
    author, reviewer, bitbucket = world.person(AUTHOR), world.person(REVIEWER), world.bitbucket
    number = author.propose(name, name, {"rules.yaml": f"# {name}\n"})
    reviewer.approve(number)
    assert read(bitbucket, number).approved_by == {REVIEWER.casefold()}
    author.commit(name, {"rules.yaml": f"# {name}, once more\n"}, "Ще раз")
    assert read(bitbucket, number).approved_by == frozenset()
    reviewer.approve(number)
    assert read(bitbucket, number).approved_by == {REVIEWER.casefold()}
    reviewer.approve(number, "UNAPPROVED")
    assert read(bitbucket, number).approved_by == frozenset()


def test_whoever_pushes_is_an_author_too(world: World, name: str) -> None:
    author, other, bitbucket = world.person(AUTHOR), world.person(OFFICER), world.bitbucket
    number = author.propose(name, name, {"rules.yaml": f"# {name}\n"})
    other.commit(name, {"rules.yaml": f"# {name}, by another\n"}, "Поправка")
    assert read(bitbucket, number).authors == {AUTHOR, OFFICER}


def test_a_merge_has_a_commit_that_main_contains(world: World, name: str) -> None:
    author, bitbucket = world.person(AUTHOR), world.bitbucket
    number = author.propose(name, name, {f"lists/{name}.yaml": "d: 4\n"})
    head = author.head(name)
    merged = author.merge(number)
    found = read(bitbucket, number)
    assert (found.is_open, found.merge_commit, found.head) == (False, merged, head)
    assert found.authors == {AUTHOR}
    assert number not in bitbucket.open_pull_requests()
    assert bitbucket.contains(bitbucket.main(), head)
    assert bitbucket.files(merged)[f"lists/{name}.yaml"] == "d: 4\n"


def test_a_declined_pull_request_has_none(world: World, name: str) -> None:
    author, bitbucket = world.person(AUTHOR), world.bitbucket
    number = author.propose(name, name, {"rules.yaml": f"# {name}\n"})
    author.decline(number)
    found = read(bitbucket, number)
    assert (found.is_open, found.merge_commit) == (False, None)


def test_a_new_title(world: World, name: str) -> None:
    author, bitbucket = world.person(AUTHOR), world.bitbucket
    number = author.propose(name, name, {"rules.yaml": f"# {name}\n"})
    author.rename(number, f"RULE-2 {name}")
    assert read(bitbucket, number).title == f"RULE-2 {name}"


def test_a_pull_request_can_go_to_another_branch(world: World, name: str) -> None:
    author, bitbucket = world.person(AUTHOR), world.bitbucket
    number = author.propose(name, name, {"rules.yaml": f"# {name}\n"})
    author.commit(f"{name}-side", {"rules.yaml": f"# {name}, beside\n"}, name, start="main")
    author.redirect(number, f"{name}-side")
    assert number not in bitbucket.open_pull_requests()
    assert not read(bitbucket, number).goes_to_main


def _shown(world: World, commit: str) -> tuple[str, int]:
    """The result in the report beside the code, and how many annotations it has."""
    project, slug = world.workspace.repository
    where = f"/rest/insights/latest/projects/{project}/repos/{slug}/commits/{commit}/reports"
    bitbucket = world.rest("Bitbucket", AUTHOR)
    annotations = bitbucket.get(f"{where}/rule-desk/annotations")["annotations"]
    return bitbucket.get(f"{where}/rule-desk")["result"], len(annotations)


def test_builds_and_the_report_can_be_shown_again(world: World, name: str) -> None:
    author, bitbucket = world.person(AUTHOR), world.bitbucket
    author.propose(name, name, {"rules.yaml": f"# {name}\n"})
    head = author.head(name)
    for state in (BuildState.RUNNING, BuildState.FAILED, BuildState.PASSED):
        build = Build("rule-desk-check", "Перевірка", state, "опис " * 100, "https://bank.example")
        bitbucket.show_builds(head, [build])
    problems = [Problem("rules.yaml", 0, "увесь файл"), Problem("rules.yaml", 1, "перший рядок")]
    for shown in (problems, []):
        report = Report(
            title="Перевірка правил",
            passed=not shown,
            details="Що сталося",
            facts=[("Було", "1"), ("Стало", "2")],
            problems=shown,
            remarks=[Problem("rules.yaml", 1, "зауваження")],
            url="https://bank.example",
        )
        bitbucket.show_report(head, report)
        assert _shown(world, head) == ("FAIL" if shown else "PASS", len(shown) + 1)


def _pull_requests(world: World) -> str:
    project, slug = world.workspace.repository
    return f"/rest/api/latest/projects/{project}/repos/{slug}/pull-requests"


def test_there_is_one_comment(world: World, name: str) -> None:
    author, bitbucket = world.person(AUTHOR), world.bitbucket
    number = author.propose(name, name, {"rules.yaml": f"# {name}\n"})
    first = bitbucket.comment(number, (paragraph("Перший текст"),), None)
    assert bitbucket.comment(number, (paragraph("Другий текст"),), first) == first
    # A desk that was killed before it could remember the number finds it.
    assert bitbucket.comment(number, (paragraph("Третій текст"),), None) == first
    (text,) = author.comments_in(number)
    assert "Третій текст" in text


def test_a_copy_of_the_comment_belongs_to_whoever_made_it(world: World, name: str) -> None:
    author, bitbucket = world.person(AUTHOR), world.bitbucket
    first = author.propose(name, name, {"rules.yaml": f"# {name}\n"})
    bitbucket.comment(first, (paragraph("Прогноз"),), None)
    (text,) = author.comments_in(first)
    number = author.propose(f"{name} 2", f"{name}-2", {"rules.yaml": f"# {name} 2\n"})
    where = f"{_pull_requests(world)}/{number}/comments"
    world.rest("Bitbucket", AUTHOR).call("POST", where, {"text": text})
    own = bitbucket.comment(number, (paragraph("Інший прогноз"),), None)
    assert bitbucket.comment(number, (paragraph("Новий прогноз"),), own) == own
    comments = sorted(comment.partition("\n")[0] for comment in author.comments_in(number))
    assert comments == ["Новий прогноз", "Прогноз"]


def test_a_deleted_comment_is_written_again(world: World, name: str) -> None:
    author, bitbucket = world.person(AUTHOR), world.bitbucket
    number = author.propose(name, name, {"rules.yaml": f"# {name}\n"})
    first = bitbucket.comment(number, (paragraph("Текст"),), None)
    where = f"{_pull_requests(world)}/{number}/comments"
    world.rest("Bitbucket").call("DELETE", f"{where}/{first}", version=0)
    second = bitbucket.comment(number, (paragraph("Текст"),), first)
    assert second != first
    assert len(author.comments_in(number)) == 1


def test_a_deleted_pull_request_is_none(world: World, name: str) -> None:
    author, bitbucket = world.person(AUTHOR), world.bitbucket
    number = author.propose(name, name, {"rules.yaml": f"# {name}\n"})
    author.delete(number)
    assert bitbucket.pull_request(number) is None
    assert number not in bitbucket.open_pull_requests()


def test_a_wrong_token_is_no_empty_repository(world: World) -> None:
    world.tokens[DESK] = "wrong"
    with pytest.raises(RejectedError, match="401"):
        world.bitbucket.open_pull_requests()
