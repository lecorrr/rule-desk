"""Enough of a browser for the pages of the lab: links, forms, redirects and a cookie."""

from __future__ import annotations

from dataclasses import dataclass, field
from html.parser import HTMLParser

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
