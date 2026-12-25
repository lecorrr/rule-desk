"""`python -m lab.fakes`: Jira, Bitbucket and Confluence as one program.

What people and programs put in is kept in files, so a restart forgets nothing.
"""

from __future__ import annotations

import logging
import pickle
import sys
from collections.abc import Mapping
from functools import partial
from pathlib import Path
from typing import Annotated, Any

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from lab.fakes.bitbucket import Bitbucket
from lab.fakes.confluence import HOME, Confluence
from lab.fakes.jira import Jira
from lab.fakes.pages import Pages
from lab.fakes.repository import MAIN
from lab.fakes.web import Product, serve
from lab.fakes.webhooks import WebhookQueue
from ruledesk import logs
from ruledesk.serving import stop_on_signal

log = logging.getLogger("lab.fakes")

RULES = Path(__file__).parents[1] / "rules"
"""What the rules repository starts with."""
FIRST_AUTHOR = "i.bondar"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="LAB_", frozen=True, hide_input_in_errors=True)

    tokens: Annotated[dict[str, str], Field(min_length=1)]
    """Login to token, the same in all three products."""
    fakes_address: str = "127.0.0.1"
    fakes_state: Path = Path("lab/state/fakes")
    jira_port: int = Jira.port
    bitbucket_port: int = Bitbucket.port
    confluence_port: int = Confluence.port
    """Where people reach the three."""


class FakeProducts:
    """The three products, with what they have to remember."""

    def __init__(self, tokens: Mapping[str, str], state: Path) -> None:
        self._sender = WebhookQueue()
        self.jira = Jira(tokens, sender=self._sender)
        self.bitbucket = Bitbucket(tokens, sender=self._sender)
        self.confluence = Confluence(tokens)
        self.all: tuple[Product, ...] = (self.jira, self.bitbucket, self.confluence)
        self._state = state
        Pages(self.jira, self.bitbucket, self.confluence, tokens)
        if all(self._file(product).exists() for product in self.all):
            self._restore()
        else:
            self._fill()
        for product in self.all:
            product.on_change = partial(self._save, product)

    def close(self) -> None:
        self._sender.close()

    def _fill(self) -> None:
        files = {
            path.relative_to(RULES).as_posix(): path.read_text(encoding="utf-8")
            for path in sorted(RULES.rglob("*"))
            if path.is_file()
        }
        self.bitbucket.commit(MAIN, files, "Перші правила", FIRST_AUTHOR)
        text = "<p>Зміни правил автоматичного проведення. Сторінки нижче веде rule-desk.</p>"
        self.confluence.add(HOME, text, FIRST_AUTHOR)
        self._state.mkdir(parents=True, exist_ok=True)
        for product in self.all:
            self._save(product)

    def _file(self, product: Product) -> Path:
        return self._state / product.name.lower()

    def _save(self, product: Product) -> None:
        """Beside the old file first, so that a crash leaves one or the other whole."""
        file = self._file(product)
        fresh = file.with_suffix(".new")
        fresh.write_bytes(pickle.dumps(product.state()))
        fresh.replace(file)

    def _restore(self) -> None:
        for product in self.all:
            content = self._file(product).read_bytes()
            state: dict[str, Any] = pickle.loads(content)  # noqa: S301 - written by this program
            product.restore(state)


def main() -> int:
    logs.set_up("INFO", "text")
    settings = Settings()
    stop = stop_on_signal()
    products = FakeProducts(settings.tokens, settings.fakes_state)
    products.jira.public_port = settings.jira_port
    products.bitbucket.public_port = settings.bitbucket_port
    products.confluence.public_port = settings.confluence_port
    for product in products.all:
        serve(product, settings.fakes_address, product.port)
        log.info("%s at http://%s:%d", product.name, settings.fakes_address, product.port)
    stop.wait()
    products.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
