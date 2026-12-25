"""The engine on a real Oracle."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

import pytest
from bank import Bank, recent
from samples import iban, rule, rule_set

from ruledesk.core.deciding import Decider
from ruledesk.core.model import KYIV, Action
from ruledesk.core.replay import Comparison, compare
from ruledesk.engine.batch import decide
from ruledesk.engine.store import EngineStore, NoRulesError

DAILY = rule_set(rule("daily", today={"total_at_most": "1 000.00"}))


def replayed(bank: Bank) -> Comparison:
    """Everything that was decided, decided again."""
    environment = bank.environment
    today = environment.now().astimezone(KYIV).date()
    history = list(environment.history(today - timedelta(days=3), today))
    rules = {one.switch: Decider(environment.rules(one.digest)) for one in environment.switches()}
    return compare(history, rules, rules[1])


def test_documents_get_their_decisions(bank: Bank) -> None:
    bank.start(DAILY)
    now = bank.environment
    first, second, third = bank.send(
        [
            recent(now, amount=60_000),
            recent(now, amount=60_000),
            recent(now, amount=40_000, payee_iban=iban(2)),
        ]
    )
    engine = bank.engine()
    assert engine.run_once() == 3
    assert engine.run_once() == 0
    assert bank.query("SELECT id, status FROM documents ORDER BY id") == [
        (first, "posted"),
        (second, "in_review"),
        (third, "posted"),
    ]
    assert bank.query("SELECT posted_total, posted_count FROM client_days") == [(100_000, 2)]
    assert bank.query("SELECT code, decided FROM clients") == [("11111111", 3)]
    assert set(bank.query("SELECT payee_iban FROM known_payees")) == {(iban(1),), (iban(2),)}
    explained = now.decided(second)
    assert explained is not None
    assert (explained.past.decision.action, explained.past.decision.rule_id) == (
        Action.REVIEW,
        "default",
    )
    assert (explained.digest, explained.release, explained.status) == (
        DAILY.digest,
        None,
        "in_review",
    )
    assert replayed(bank).unproven == 0


def test_a_replay_reads_exactly_what_the_engine_saw(bank: Bank) -> None:
    """Every column that a rule can look at makes the way to the database and back."""
    bank.start(DAILY)
    sent = recent(
        bank.environment,
        amount=123_456_789,
        payee_iban=iban(77),
        payee_tax_id="1234567890",
        purpose="Оплата за «послуги» №5, у т.ч. ПДВ 20% — 1'000",
        channel="api",
    )
    (number,) = bank.send([sent])
    bank.engine().run_once()
    found = bank.environment.decided(number)
    assert found is not None
    assert found.past.case.document == replace(sent, id=number)


def test_facts_come_from_the_history_of_the_client(bank: Bank) -> None:
    bank.start(rule_set(rule("any", channel=["web"])))
    now = bank.environment
    earlier = recent(now, minutes=600, amount=5_000)
    bank.send([earlier])
    bank.engine().run_once()
    (same, other_amount, other_client) = bank.send(
        [
            recent(now, amount=5_000),
            recent(now, amount=5_001),
            recent(now, amount=5_000, client_code="11111112"),
        ]
    )
    bank.engine().run_once()
    facts = {}
    for number in (same, other_amount, other_client):
        found = now.decided(number)
        assert found is not None
        facts[number] = found.past.case.facts
    assert facts[same].same_payment_at == earlier.submitted_at
    assert facts[other_amount].same_payment_at is None
    assert facts[other_client].same_payment_at is None
    assert facts[same].payee_paid_since == facts[other_amount].payee_paid_since is not None
    assert facts[other_client].payee_paid_since is None


def test_a_client_gets_one_batch_at_a_time(bank: Bank) -> None:
    bank.start(DAILY)
    bank.send([recent(bank.environment, amount=100) for _ in range(5)])
    engine = bank.engine(batch=2)
    assert [engine.run_once() for _ in range(4)] == [2, 2, 1, 0]
    assert replayed(bank).posted_after.count == 5


def test_nothing_is_decided_without_rules(bank: Bank) -> None:
    bank.send([recent(bank.environment)])
    with pytest.raises(NoRulesError):
        bank.engine().run_once()
    assert bank.query("SELECT status FROM documents") == [("waiting",)]


def test_work_that_was_not_finished_leaves_no_trace(bank: Bank) -> None:
    """What a kill does: the transaction is gone, and the next engine starts from the beginning."""
    bank.start(DAILY)
    bank.send([recent(bank.environment, amount=100)])
    store = EngineStore(bank.engine_login)

    def killed_after_deciding() -> None:
        with store.work("11111111", 10) as claim:
            assert claim is not None
            claim.finish(decide(claim.work, Decider(DAILY)))
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        killed_after_deciding()
    assert bank.query("SELECT COUNT(*) FROM decisions") == [(0,)]
    assert bank.engine().run_once() == 1
    assert replayed(bank).unproven == 0


def test_a_client_belongs_to_one_engine(bank: Bank) -> None:
    bank.start(DAILY)
    bank.send([recent(bank.environment, amount=100)])
    store = EngineStore(bank.engine_login)
    with store.work("11111111", 10) as mine, store.work("11111111", 10) as theirs:
        assert mine is not None
        assert theirs is None


def test_the_log_names_the_rules_at_every_switch(
    bank: Bank, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("INFO", "ruledesk.engine")
    engine, environment = bank.engine(), bank.environment
    old, new = (rule_set(rule("small", amount={"at_most": limit})) for limit in ("1.00", "2.00"))
    bank.start(old)
    for switch in (
        lambda: None,
        lambda: environment.roll_out(1, new, old.digest, "RULE-7"),
        lambda: environment.roll_back(1, old, new.digest, "забагато"),
    ):
        switch()
        for _ in range(2):
            bank.send([recent(environment)])
            engine.run_once()
    assert caplog.messages == [
        f"rules {rules.digest[:12]} are in force" for rules in (old, new, old)
    ]
