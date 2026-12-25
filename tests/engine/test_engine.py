"""The engine on a real Oracle."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from dataclasses import replace
from datetime import timedelta

import oracledb
import pytest
from bank import Bank, recent
from samples import iban, rule, rule_set

from ruledesk.core.deciding import Decider
from ruledesk.core.model import KYIV, Action, RuleSet
from ruledesk.core.replay import Comparison, compare
from ruledesk.engine.batch import Outcome, decide
from ruledesk.engine.store import Claim, EngineStore, NoRulesError

DAILY = rule_set(rule("daily", today={"total_at_most": "1 000.00"}))
CAREFUL = rule_set(rule("small", amount={"at_most": "100.00"}))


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


def test_an_engine_can_wait_for_a_client(bank: Bank) -> None:
    """As it has to after a crash of Oracle, which leaves rows locked until somebody waits."""
    bank.start(DAILY)
    bank.send([recent(bank.environment, amount=100)])
    store = EngineStore(bank.engine_login)
    with ExitStack() as held, ThreadPoolExecutor(1) as other_engine:
        held.enter_context(store.work("11111111", 10))

        def wait_for_it() -> int:
            with store.work("11111111", 10, wait=True) as claim:
                assert claim is not None
                return len(claim.work.waiting)

        with pytest.raises(oracledb.DatabaseError, match=r"ORA-(00054|30006)"):
            wait_for_it()
        waiting = other_engine.submit(wait_for_it)
        time.sleep(0.2)
        held.close()
        assert waiting.result() == 1


@contextmanager
def running(bank: Bank, engines: int, batch: int) -> Iterator[None]:
    stop = threading.Event()
    threads = [
        threading.Thread(target=bank.engine(batch).run, args=(stop,)) for _ in range(engines)
    ]
    for thread in threads:
        thread.start()
    try:
        yield
    finally:
        stop.set()
        for thread in threads:
            thread.join(timeout=30)
            assert not thread.is_alive()


def wait_until(done: Callable[[], bool], seconds: float = 30) -> None:
    deadline = time.monotonic() + seconds
    while not done():
        assert time.monotonic() < deadline, "the engines did not get through"
        time.sleep(0.01)


def wait_until_decided(bank: Bank) -> None:
    waiting = "SELECT COUNT(*) FROM documents WHERE status = 'waiting'"
    wait_until(lambda: bank.query(waiting) == [(0,)])


def test_many_engines_never_pass_a_limit(bank: Bank) -> None:
    """The limit has room for ten documents of a client. Four engines take them in small bites."""
    bank.start(DAILY)
    now = bank.environment
    bank.send(
        [
            recent(now, amount=10_000, client_code=f"{20_000_000 + number % 12}")
            for number in range(12 * 40)
        ]
    )
    with running(bank, engines=4, batch=3):
        wait_until_decided(bank)
    assert bank.query("SELECT DISTINCT posted_total, posted_count FROM client_days") == [
        (100_000, 10)
    ]
    assert bank.query("SELECT COUNT(*), MIN(decided), MAX(decided) FROM clients") == [(12, 40, 40)]
    result = replayed(bank)
    assert (result.documents.count, result.unproven) == (480, 0)


def test_after_a_switch_nobody_uses_the_old_rules(bank: Bank) -> None:
    bank.start(DAILY)
    now = bank.environment
    codes = [f"{20_000_000 + number}" for number in range(40)]
    bank.send([recent(now, amount=20_000, client_code=code) for code in codes for _ in range(20)])
    with running(bank, engines=4, batch=2):
        wait_until(lambda: bank.query("SELECT COUNT(*) FROM decisions") >= [(150,)])
        rollout = now.roll_out(1, CAREFUL, DAILY.digest, "for a test")
        by_old_rules = bank.query("SELECT COUNT(*) FROM decisions WHERE switch_no = 1")
        wait_until_decided(bank)
    assert rollout.switch == 2
    assert bank.query("SELECT COUNT(*) FROM decisions WHERE switch_no = 1") == by_old_rules
    assert by_old_rules < [(800,)], "the switch came too late to show anything"
    assert replayed(bank).unproven == 0


@pytest.mark.parametrize(
    ("index", "statement"),
    [
        (
            "DOCUMENTS_WAITING",
            """
            SELECT id FROM documents d
            WHERE CASE d.status WHEN 'waiting' THEN d.client_code END = '11111111'
            ORDER BY CASE d.status WHEN 'waiting' THEN d.id END
            FETCH FIRST 200 ROWS ONLY
            """,
        ),
        (
            "DOCUMENTS_SAME_PAYMENT",
            """
            SELECT SYS_EXTRACT_UTC(p.submitted_at) FROM documents p
            WHERE p.client_code = '11111111' AND p.payee_iban = 'x' AND p.amount = 1 AND p.id < 5
            ORDER BY p.id DESC FETCH FIRST 1 ROW ONLY
            """,
        ),
        (
            "DECISIONS_BY_DAY",
            """
            SELECT * FROM decisions WHERE kyiv_day BETWEEN DATE '2026-12-01' AND DATE '2026-12-01'
            ORDER BY client_code, client_no
            """,
        ),
    ],
)
def test_the_indexes_serve_their_queries(bank: Bank, index: str, statement: str) -> None:
    with bank.admin.transaction() as cursor:
        # Oracle counts the rows of its tables at night, and these are empty then.
        cursor.execute("BEGIN dbms_stats.delete_schema_stats('BANK'); END;")
        cursor.execute(f"EXPLAIN PLAN FOR {statement}")
        cursor.execute("SELECT plan_table_output FROM TABLE(DBMS_XPLAN.DISPLAY(format => 'BASIC'))")
        plan = "\n".join(line for (line,) in cursor)
    assert index in plan, plan
    assert "TABLE ACCESS FULL" not in plan, plan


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


def test_an_engine_survives_what_it_did_not_expect(
    bank: Bank, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Whatever it is, the documents wait and the engine tries again."""
    bank.start(DAILY)
    bank.send([recent(bank.environment, amount=100)])
    failures = iter([AttributeError("a bug"), MemoryError()])
    healthy = EngineStore.rules

    def failing_twice(store: EngineStore, digest: str) -> RuleSet:
        for failure in failures:
            raise failure
        return healthy(store, digest)

    monkeypatch.setattr(EngineStore, "rules", failing_twice)
    with running(bank, engines=1, batch=10):
        wait_until_decided(bank)
    assert replayed(bank).documents.count == 1


def test_a_client_that_cannot_be_decided_holds_nobody_up(
    bank: Bank, caplog: pytest.LogCaptureFixture
) -> None:
    """Somebody has set a document back by hand that has its decision already."""
    bank.start(DAILY)
    environment, engine = bank.environment, bank.engine()
    (first,) = bank.send([recent(environment, amount=100)])
    assert engine.run_once() == 1
    with bank.admin.transaction() as cursor:
        cursor.execute("UPDATE documents SET status = 'waiting' WHERE id = :id", id=first)
    others = [f"2222222{number}" for number in range(8)]
    bank.send([recent(environment, amount=100, client_code=code) for code in others])
    assert engine.run_once() == 8
    (record,) = [record for record in caplog.records if record.levelname == "ERROR"]
    assert record.message == "client 11111111: failed, next try in 1 s"
    assert record.exc_info
    assert "DECISIONS_PK" in str(record.exc_info[1])


def test_a_payee_that_was_paid_at_the_same_moment_is_no_failure(
    bank: Bank, caplog: pytest.LogCaptureFixture
) -> None:
    """The bank's own people post a payment to the same payee while the engine decides."""
    bank.start(DAILY)
    bank.send([recent(bank.environment, amount=100)])
    engine, healthy = bank.engine(), Claim.finish

    def finish_too_late(claim: Claim, outcome: Outcome) -> None:
        with bank.admin.transaction() as cursor:
            cursor.execute(
                """
                INSERT INTO known_payees (client_code, payee_iban, first_posted_at)
                SELECT client_code, payee_iban, SYSTIMESTAMP FROM documents
                """
            )
        healthy(claim, outcome)

    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(Claim, "finish", finish_too_late)
        assert engine.run_once() == 0
    assert engine.run_once() == 1
    assert not [record for record in caplog.records if record.levelname == "ERROR"]
