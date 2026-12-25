"""Where people find things in a browser. The desk itself may reach the products another way."""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import quote


@dataclass(frozen=True, slots=True)
class WebAddresses:
    jira: str
    bitbucket: str
    confluence: str
    project: str
    """Of the repository in Bitbucket."""
    repository: str

    def pull_request(self, number: int) -> str:
        where = f"projects/{quote(self.project)}/repos/{quote(self.repository)}"
        return f"{self.bitbucket.rstrip('/')}/{where}/pull-requests/{number}"

    def issue(self, key: str) -> str:
        return f"{self.jira.rstrip('/')}/browse/{quote(key)}"

    def page(self, page: str) -> str:
        return f"{self.confluence.rstrip('/')}/pages/viewpage.action?pageId={quote(page)}"
