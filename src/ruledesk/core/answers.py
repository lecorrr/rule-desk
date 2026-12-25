"""What the command line answers: how things stand, and why a document was decided as it was."""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass

from ruledesk.core import messages
from ruledesk.core.change import Change
from ruledesk.core.deciding import TESTS, Case, Decider, Posted
from ruledesk.core.flow import InForce
from ruledesk.core.model import DEFAULT_RULE_ID, Channel, Rule, RuleSet, conditions_of, money
from ruledesk.core.replay import PastDecision
from ruledesk.core.text import Block, Blocks, Bullets, Heading, Table, paragraph


def in_force(environments: Mapping[str, InForce | None]) -> Blocks:
    """Which rules are in force where."""
    rows = [
        (name, messages.origin(now), now.digest[:12], messages.moment(now.since), now.reason)
        if now is not None
        else (name, "немає правил", "", "", "")
        for name, now in environments.items()
    ]
    return (
        Heading(text="Правила, що діють"),
        Table(header=("Де", "Звідки", "Відбиток", "З", "Причина"), rows=tuple(rows)),
    )


def drift(switch: InForce) -> Block:
    """What `status` says about rules that no release has put there."""
    return paragraph(
        f"УВАГА: перемикання №{switch.switch} у проді зроблено в обхід деску. Правила, що були "
        "до нього, повертає `rule-desk rollback`."
    )


def under_way(changes: Sequence[Change]) -> Blocks:
    heading = Heading(text="Зміни в дорозі")
    if not changes:
        return heading, paragraph("Немає.")
    rows = tuple(
        (f"№{one.pull_request}", one.issue or "без задачі", one.title, messages.status_line(one))
        for one in changes
    )
    return heading, Table(header=("Пул-реквест", "Задача", "Зміна", "Стан"), rows=rows)


# --- one document


@dataclass(frozen=True, slots=True)
class TracedRule:
    """One rule, and what it says about a document."""

    rule: Rule
    conditions: tuple[tuple[str, bool], ...]
    """Every condition in words, and whether the document meets it."""

    @property
    def matches(self) -> bool:
        return all(is_met for _, is_met in self.conditions)


def trace(rules: RuleSet, case: Case, posted: Posted) -> Iterator[TracedRule]:
    """The rules in their order, up to the one that decides."""
    titles = {name: found.title for name, found in rules.lists.items()}
    for rule in rules.rules:
        conditions = []
        for name, value in conditions_of(rule.when).items():
            is_met = TESTS[name](value, rules.lists)(case, posted)
            conditions.append((messages.PHRASES[name](value, titles), bool(is_met)))
        traced = TracedRule(rule, tuple(conditions))
        yield traced
        if traced.matches:
            return


def explain(past: PastDecision, posted: Posted, rules: RuleSet, origin: str) -> Blocks:
    """`posted` is the client's day right before it, `origin` says where the rules came from."""
    document, decision = past.case.document, past.decision
    rule = rules.rule(decision.rule_id)
    title = rules.default.title if rule is None else rule.title
    blocks: list[Block] = [
        Heading(text=f"Документ {document.id}"),
        paragraph(
            f"Клієнт {document.client_code}, {money(document.amount)}, "
            f"{messages.CHANNELS[Channel(document.channel)]}, "
            f"подано {messages.moment(document.submitted_at)}"
        ),
        paragraph(f"Отримувач {document.payee_iban}, код {document.payee_tax_id}"),
        paragraph(f"Призначення: {document.purpose}"),
        paragraph(f"Того дня до нього без людини: {posted.count}, разом {money(posted.total)}"),
        Heading(text="Рішення"),
        paragraph(f"{messages.ACTIONS[decision.action]}: «{title}»"),
        paragraph(f"Правила: {origin}, відбиток {rules.digest[:12]}"),
    ]
    again = Decider(rules).decide(past.case, posted)
    if again != decision:
        blocks.append(paragraph(f"УВАГА: повтор вирішує інакше: {messages.decision(again)}"))
    blocks.append(Heading(text="Правила по черзі"))
    for traced in trace(rules, past.case, posted):
        result = f"так, {messages.ACTIONS[traced.rule.action]}" if traced.matches else "ні"
        blocks.append(paragraph(f"{traced.rule.title} ({traced.rule.id}): {result}"))
        blocks.append(
            Bullets(
                items=tuple(
                    f"{'так' if is_met else 'ні'}: {text}" for text, is_met in traced.conditions
                )
            )
        )
    if again.rule_id == DEFAULT_RULE_ID:
        blocks.append(
            paragraph(f"{rules.default.title}: решта, {messages.ACTIONS[rules.default.action]}")
        )
    return tuple(blocks)
