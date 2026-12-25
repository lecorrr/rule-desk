"""Puts the parts together, and closes what it has opened."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import ExitStack, closing, contextmanager

from ruledesk.adapters.administration import (
    BitbucketAdministration,
    Finding,
    JiraAdministration,
    State,
)
from ruledesk.adapters.bitbucket import Bitbucket
from ruledesk.adapters.confluence import Confluence
from ruledesk.adapters.environment import OracleEnvironment
from ruledesk.adapters.jira import Jira
from ruledesk.adapters.oracle import Database, Login
from ruledesk.adapters.registry import OracleRegistry
from ruledesk.adapters.replaying import ReplayingEnvironment
from ruledesk.adapters.rest import Rest
from ruledesk.desk.notifying import APPROVAL_BUILD, CHECK_BUILD
from ruledesk.desk.service import Bank, Desk
from ruledesk.ports import CodeHost, Products
from ruledesk.settings import DeskSettings, SetupSettings

_REGISTRY_CONNECTIONS = 5
"""One for each loop, one for the lock, and one to spare."""


@contextmanager
def environment(login: Login) -> Iterator[OracleEnvironment]:
    with closing(Database(login)) as database:
        yield OracleEnvironment(database)


@contextmanager
def registry(settings: DeskSettings) -> Iterator[OracleRegistry]:
    with closing(Database(settings.registry.login, _REGISTRY_CONNECTIONS)) as database:
        yield OracleRegistry(database)


@contextmanager
def repository(settings: DeskSettings) -> Iterator[CodeHost]:
    with closing(_bitbucket_rest(settings)) as rest:
        yield _bitbucket(settings, rest)


@contextmanager
def desk(settings: DeskSettings) -> Iterator[tuple[Desk, Bank]]:
    with ExitStack() as opened:

        def rest(name: str, base: str, token: str) -> Rest:
            return opened.enter_context(closing(Rest(name, base, token)))

        def replaying(login: Login, processes: int) -> ReplayingEnvironment:
            return opened.enter_context(closing(ReplayingEnvironment(login, processes)))

        jira, confluence = settings.jira, settings.confluence
        bitbucket = opened.enter_context(closing(_bitbucket_rest(settings)))
        products = Products(
            code=_bitbucket(settings, bitbucket),
            tracker=Jira(rest("Jira", jira.base, jira.token.get_secret_value()), jira.names),
            wiki=Confluence(
                rest("Confluence", confluence.base, confluence.token.get_secret_value()),
                confluence.space,
                confluence.home_page,
            ),
            addresses=settings.addresses,
        )
        bank = Bank(
            test=replaying(settings.test.login, 1),
            production=replaying(settings.production.login, 1),
            production_for_checks=replaying(settings.production.login, settings.replay_processes),
        )
        known = opened.enter_context(registry(settings))
        yield Desk(products, known, bank, settings.poll_seconds), bank


def set_up_products(settings: SetupSettings, *, apply: bool) -> Iterator[Finding]:
    """Everything that the desk needs from an administrator, one step after another."""
    jira, bitbucket, confluence = settings.jira, settings.bitbucket, settings.confluence
    webhooks = f"{str(settings.webhooks_url).rstrip('/')}/webhooks"
    with (
        closing(
            Rest("Bitbucket", bitbucket.base, settings.admin_bitbucket_token.get_secret_value())
        ) as bitbucket_rest,
        closing(Rest("Jira", jira.base, settings.admin_jira_token.get_secret_value())) as jira_rest,
        closing(
            Rest("Confluence", confluence.base, confluence.token.get_secret_value())
        ) as confluence_rest,
    ):
        code = BitbucketAdministration(
            bitbucket_rest, bitbucket.project, bitbucket.repository, bitbucket.main_branch
        )
        secret = bitbucket.secret.get_secret_value()
        yield code.webhook(f"{webhooks}/bitbucket", secret, apply=apply)
        yield code.required_builds((CHECK_BUILD, APPROVAL_BUILD), apply=apply)
        yield code.own_commits_only(apply=apply)
        tracker = JiraAdministration(jira_rest, jira.names)
        yield tracker.webhook(f"{webhooks}/jira", jira.secret.get_secret_value(), apply=apply)
        yield from tracker.names()
        wiki = Confluence(confluence_rest, confluence.space, confluence.home_page)
        yield Finding(
            f"Confluence: сторінка «{confluence.home_page}» у просторі {confluence.space}",
            State.THERE if wiki.has_home() else State.MISSING,
        )


def _bitbucket_rest(settings: DeskSettings) -> Rest:
    bitbucket = settings.bitbucket
    return Rest("Bitbucket", bitbucket.base, bitbucket.token.get_secret_value())


def _bitbucket(settings: DeskSettings, rest: Rest) -> Bitbucket:
    bitbucket = settings.bitbucket
    return Bitbucket(rest, bitbucket.project, bitbucket.repository, bitbucket.main_branch)
