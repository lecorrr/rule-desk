"""Enough of a browser for the pages of the lab: links, forms, redirects and a cookie."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from html.parser import HTMLParser
from urllib.parse import urljoin

import httpx

from lab.fakes.web import InProcessTransport, Product

type Attributes = list[tuple[str, str | None]]


@dataclass(slots=True)
class Form:
    action: str = ""
    filled: dict[str, str] = field(default_factory=dict)
    """What is sent when a person types nothing."""
    names: set[str] = field(default_factory=set)
    required: set[str] = field(default_factory=set)
    buttons: dict[str, dict[str, str]] = field(default_factory=dict)
    """What is written on a button, and what it adds to the fields."""


class Page(HTMLParser):
    """What a browser makes of the markup, so a hostile text shows up here as an element."""

    def __init__(self, markup: str, url: str = "", policy: str = "") -> None:
        super().__init__()
        self.url, self.policy = url, policy
        self.elements: list[str] = []
        self.attributes: dict[str, str] = {}
        self.texts: list[str] = []
        self.links: dict[str, str] = {}
        self.forms: list[Form] = []
        self._inside: dict[str, str] = {}
        self.feed(markup)
        self.close()

    @property
    def text(self) -> str:
        return "".join(self.texts)

    def handle_starttag(self, tag: str, attrs: Attributes) -> None:
        values = {name: value or "" for name, value in attrs}
        self.elements.append(tag)
        self.attributes |= values
        if tag == "form":
            self.forms.append(Form(values["action"]))
        elif tag in ("input", "textarea"):
            self._field(values)
        if tag in ("a", "button", "textarea"):
            self._inside, self._caption = {"tag": tag} | values, ""

    def _field(self, values: dict[str, str]) -> None:
        form, name = self.forms[-1], values["name"]
        form.names.add(name)
        if "required" in values:
            form.required.add(name)
        if values.get("type") != "checkbox":
            form.filled[name] = values.get("value", "")

    def handle_data(self, data: str) -> None:
        self.texts.append(data)
        if self._inside:
            self._caption += data

    def handle_endtag(self, tag: str) -> None:
        if tag != self._inside.get("tag"):
            return
        inside, caption, self._inside = self._inside, self._caption, {}
        if tag == "a":
            self.links[caption] = inside["href"]
        elif tag == "textarea":
            self.forms[-1].filled[inside["name"]] = caption.removeprefix("\n")
        else:
            own = {inside["name"]: inside["value"]} if "name" in inside else {}
            self.forms[-1].buttons[caption] = own


def _no_network(request: httpx.Request) -> httpx.Response:
    raise AssertionError(f"a page leads to {request.url}")


class Browser:
    def __init__(self, products: Iterable[Product]) -> None:
        self.homes = [f"http://127.0.0.1:{one.port}/" for one in products]
        self._client = httpx.Client(
            transport=httpx.MockTransport(_no_network),
            mounts={
                home: InProcessTransport(one)
                for home, one in zip(self.homes, products, strict=True)
            },
            follow_redirects=True,
            trust_env=False,
        )
        self.page = Page("")
        self.status = 0

    def open(self, url: str) -> Page:
        return self._show(self._client.get(urljoin(self.page.url, url)))

    def follow(self, text: str) -> Page:
        return self.open(self.page.links[text])

    def press(self, button: str, **typed: str) -> Page:
        form = next(form for form in self.page.forms if button in form.buttons)
        assert typed.keys() <= form.names, "no such field"
        data = form.filled | typed | form.buttons[button]
        assert all(data[name] for name in form.required), "a browser would ask for more"
        return self._show(self._client.post(urljoin(self.page.url, form.action), data=data))

    def _show(self, found: httpx.Response) -> Page:
        policy = found.headers.get("Content-Security-Policy", "")
        self.page, self.status = Page(found.text, str(found.url), policy), found.status_code
        return self.page

    def everything(self) -> dict[str, Page]:
        """Every page that links lead to."""
        seen: dict[str, Page] = {}
        ahead = list(self.homes)
        while ahead:
            address = ahead.pop()
            if address in seen:
                continue
            seen[address] = page = self.open(address)
            assert self.status == 200, address
            ahead += [urljoin(page.url, link) for link in page.links.values()]
        return seen
