from datetime import timedelta

from hypothesis import given
from samples import NOON, RULE_SETS, case_lists, document, iban, rule, rule_set

from ruledesk.core.deciding import Case, Decider, Posted
from ruledesk.core.model import KYIV, Action, Facts, RuleSet
from ruledesk.core.replay import PastDecision, compare
from ruledesk.engine.batch import Outcome, Waiting, Work, decide

TODAY = NOON.astimezone(KYIV).date()


def work(*waiting: Waiting, decided: int = 0, posted: Posted | None = None) -> Work:
    return Work(
        client_code="11111111",
        decided=decided,
        switch=3,
        digest="d",
        now=NOON,
        waiting=waiting,
        posted={TODAY: posted} if posted else {},
    )


def waiting(number: int, amount: int, payee: int = 1, facts: Facts | None = None) -> Waiting:
    return Waiting(document(id=number, amount=amount, payee_iban=iban(payee)), facts or Facts())


def actions(outcome: Outcome) -> list[Action]:
    return [one.decision.action for one in outcome.decisions]


def test_each_document_sees_the_totals_of_those_before_it() -> None:
    decider = Decider(rule_set(rule("daily", today={"total_at_most": "1 000.00"})))
    found = decide(
        work(waiting(1, 30_000), waiting(2, 60_000), waiting(3, 20_000), posted=Posted(20_000, 4)),
        decider,
    )
    assert actions(found) == [Action.POST, Action.REVIEW, Action.POST]
    assert found.posted == {TODAY: Posted(70_000, 6)}


def test_a_payee_paid_a_moment_ago_is_known() -> None:
    decider = Decider(
        rule_set(
            rule("new", "post", payee={"newer_than_days": 1}, amount={"at_most": "100.00"}),
        )
    )
    known = Facts(payee_paid_since=NOON - timedelta(hours=1))
    found = decide(
        work(waiting(1, 10_000, 7), waiting(2, 10_000, 7), waiting(3, 10_000, 8, known)), decider
    )
    assert found.new_payees == [iban(7)]
    assert [one.facts.payee_paid_since for one in found.decisions] == [
        None,
        NOON,
        NOON - timedelta(hours=1),
    ]


def test_a_payee_whose_payment_was_not_posted_stays_unknown() -> None:
    decider = Decider(rule_set(rule("never", "reject", channel=["web"])))
    found = decide(work(waiting(1, 10_000), waiting(2, 10_000)), decider)
    assert found.new_payees == []
    assert found.posted == {}
    assert [one.facts.payee_paid_since for one in found.decisions] == [None, None]


def test_decisions_are_numbered_from_where_the_client_was() -> None:
    decider = Decider(rule_set(rule("any", channel=["web"])))
    found = decide(work(waiting(8, 1), waiting(9, 1), decided=40), decider)
    assert [(one.document_id, one.client_no) for one in found.decisions] == [(8, 41), (9, 42)]


@given(RULE_SETS, case_lists())
def test_a_replay_agrees_with_the_engine(rules: RuleSet, cases: list[Case]) -> None:
    decider = Decider(rules)
    own = [one for one in cases if one.document.client_code == "11111111"]
    found = decide(work(*(Waiting(one.document, one.facts) for one in own)), decider)
    history = [
        PastDecision(Case(one.document, done.facts), done.decision, 1)
        for one, done in zip(own, found.decisions, strict=True)
    ]
    result = compare(history, {1: decider}, decider, decider)
    assert result.unproven == 0
    assert result.posted_after.amount == sum(posted.total for posted in found.posted.values())
