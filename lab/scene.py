"""What the demo and the drill share: the people, the clients of the bank, and waiting for what the
desk promises.

People act over the REST API of the products, as their browsers do. A promise that is not kept in
time ends the program with an error, so the two are tests of the whole as well.
"""

from __future__ import annotations

import html
import re
import sys
from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from contextlib import ExitStack, closing, contextmanager
from datetime import UTC, datetime
from http import HTTPStatus
from random import Random
from time import monotonic, sleep, time
from typing import Annotated

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from lab.bank.live import InternetBank
from lab.bank.world import company
from lab.people import Person, Site, Workspace
from ruledesk.adapters.oracle import Database, Login
from ruledesk.core.model import Document
from ruledesk.errors import RuleDeskError
from ruledesk.ports import RejectedError

RULES = "rules.yaml"
CHECK_SECONDS, TEST_SECONDS = 90, 180
"""How long a check, a message or a build may take, and how long the way from test to production."""


class SceneError(Exception):
    """Something did not happen as promised."""


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="LAB_", frozen=True, hide_input_in_errors=True)

    tokens: Annotated[dict[str, str], Field(min_length=1)]
    jira_url: str = "http://127.0.0.1:8080"
    bitbucket_url: str = "http://127.0.0.1:7990"
    confluence_url: str = "http://127.0.0.1:8090"
    production_dsn: str = "127.0.0.1:15210/PRODUCTION"
    bank_app_password: SecretStr
    began: Annotated[float, Field(default_factory=time)]
    """In seconds since 1970. Every step of the drill is a program of its own, and they share it."""


class Scene:
    def __init__(self, people: Sequence[Person], bank: InternetBank, began: float) -> None:
        self.author, self.reviewer, self.officer = people
        self.bank = bank
        self._began = began

    def say(self, text: str) -> None:
        print(f"{time() - self._began:6.1f} s  {text}", flush=True)  # noqa: T201

    def quote(self, text: str, word: str) -> None:
        """The line with this word."""
        line = next((one for one in text.splitlines() if word in one), "")
        if not line:
            raise SceneError(f"nobody said anything about «{word}»: {text}")
        self.say(f"    > {line.strip()}")

    def wait[T](self, what: str, look: Callable[[], T | None], seconds: float) -> T:
        until = monotonic() + seconds
        while True:
            found = look()
            if found:
                self.say(what)
                return found
            if monotonic() > until:
                raise SceneError(f"waited {seconds:.0f} s in vain: {what}")
            sleep(0.5)

    # --- Jira and Bitbucket

    def comment(self, number: int, *has: str) -> Callable[[], str | None]:
        """The desk's comment in a pull request, once it has these words in it."""

        def look() -> str | None:
            comments = map(as_seen, self.author.comments_in(number))
            return next((one for one in comments if all(word in one for word in has)), None)

        return look

    def status(self, issue: str, *statuses: str) -> Callable[[], str | None]:
        def look() -> str | None:
            status = self.author.status_of(issue)
            return status if status in statuses else None

        return look

    def incidents(self, issue: str) -> list[str]:
        """They have a label with the number of the release, which the desk names in the issue."""
        comments = " ".join(map(as_seen, self.author.comments_on(issue)))
        release = re.search(r"Реліз №(\d+) діє в проді", comments)
        return self.author.labelled(f"rule-desk-release-{release[1]}") if release else []

    def merge_too_early(self, what: str, number: int) -> None:
        if not self._is_refused(number):
            raise SceneError(f"{what}, but it went through")
        self.say(f"{what}: Bitbucket refuses the merge")

    def merge(self, number: int) -> None:
        self.wait(
            f"the builds are green, {self.reviewer.login} merges",
            lambda: not self._is_refused(number),
            CHECK_SECONDS,
        )

    def _is_refused(self, number: int) -> bool:
        """Bitbucket answers a merge with a conflict while a required build is missing."""
        try:
            self.reviewer.merge(number)
        except RejectedError as error:
            if error.status != HTTPStatus.CONFLICT:
                raise
            return True
        return False

    # --- the bank

    def decided(self, documents: Sequence[int]) -> Callable[[], Counter[str] | None]:
        """What became of these documents, once none of them waits for the engine."""

        def look() -> Counter[str] | None:
            statuses = self.bank.statuses(documents)
            return None if statuses["waiting"] else statuses

        return look


def as_seen(comment: str) -> str:
    """A comment from Bitbucket or Jira without its markup, near enough to read."""
    text = re.sub(r"\{anchor:[^}]*\}", "", comment)
    text = re.sub(r"\[([^\]|]*)(\]\(<[^>]*>\)|\|[^\]]*\])", r"\1", text)
    return html.unescape(re.sub(r"\\(.)", r"\1", text))


_DICE = Random()  # noqa: S311 - nothing secret about it


def payment_to_a_stranger(client_code: str, hryvnias: range) -> Document:
    """To a company that this client has never paid before."""
    payee = company(_DICE, 5_000_00, 0)
    return Document(
        id=0,
        client_code=client_code,
        payee_iban=payee.iban,
        payee_tax_id=payee.tax_id,
        amount=_DICE.choice(hryvnias) * 100,
        purpose=f"Оплата за послуги згідно рахунку {_DICE.randrange(1, 9_999)}",
        channel="api",
        submitted_at=datetime.now(UTC),
    )


def play(*acts: Callable[[Scene], None]) -> int:
    """The exit code."""
    with _scene(Settings()) as scene:
        try:
            for act in acts:
                act(scene)
        except (SceneError, RuleDeskError) as error:
            print(f"failed: {error}", file=sys.stderr)  # noqa: T201
            return 1
    return 0


@contextmanager
def _scene(settings: Settings) -> Iterator[Scene]:
    workspace = Workspace(
        jira=Site(settings.jira_url),
        bitbucket=Site(settings.bitbucket_url),
        confluence=Site(settings.confluence_url),
    )
    password = settings.bank_app_password.get_secret_value()
    with ExitStack() as opened:
        bank = opened.enter_context(
            closing(Database(Login(settings.production_dsn, "bank_app", password, "BANK")))
        )
        people = [
            opened.enter_context(closing(Person(login, settings.tokens[login], workspace)))
            for login in ("i.bondar", "o.koval", "n.shevchuk")
        ]
        yield Scene(people, InternetBank(bank), settings.began)
