"""A Git repository in memory, as far as Bitbucket shows one. A commit has the files as a whole."""

from __future__ import annotations

import hashlib
import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

MAIN = "refs/heads/main"

type Files = Mapping[str, str]


class ConflictError(Exception):
    """Both sides changed the same file."""


@dataclass(frozen=True, slots=True)
class Commit:
    id: str
    parents: tuple[str, ...]
    author: str
    message: str
    files: Files
    at: int


def now_ms() -> int:
    return time.time_ns() // 1_000_000


class Repository:
    def __init__(self) -> None:
        self.commits: dict[str, Commit] = {}
        """In the order in which they were made."""
        self.branches: dict[str, str] = {}

    def commit(self, branch: str, files: Files, message: str, author: str, *parents: str) -> Commit:
        """Puts a commit with exactly these files on a branch, new or not. Without `parents` it
        follows the last commit there."""
        if not parents and branch in self.branches:
            parents = (self.branches[branch],)
        at = now_ms()
        text = repr((parents, author, message, sorted(files.items()), at, len(self.commits)))
        digest = hashlib.sha1(text.encode()).hexdigest()  # noqa: S324 - as long as one of Git
        commit = Commit(digest, parents, author, message, dict(files), at)
        self.commits[commit.id] = commit
        self.branches[branch] = commit.id
        return commit

    def find(self, name: str) -> str | None:
        """The commit that a branch, the short name of a branch or a digest stands for."""
        found = self.branches.get(name, self.branches.get(f"refs/heads/{name}", name))
        return found if found in self.commits else None

    def log(self, until: str, since: str | None = None) -> list[str]:
        """A commit and its ancestors without those of `since`, the latest first."""
        known = self._with_ancestors(since) if since else set()
        wanted = self._with_ancestors(until) - known
        return [commit for commit in reversed(self.commits) if commit in wanted]

    def _with_ancestors(self, commit: str) -> set[str]:
        found, waiting = set(), [commit]
        while waiting:
            one = waiting.pop()
            if one not in found:
                found.add(one)
                waiting += self.commits[one].parents
        return found

    def merge(self, theirs: str, ours: str) -> Files:
        """Three ways, file by file: what only one side has changed is taken from that side."""
        known = self._with_ancestors(ours)
        base = next((commit for commit in self.log(theirs) if commit in known), None)
        old = self.commits[base].files if base else {}
        our_files, their_files = self.commits[ours].files, self.commits[theirs].files
        merged = {}
        for path in our_files.keys() | their_files.keys() | old.keys():
            before, our, their = old.get(path), our_files.get(path), their_files.get(path)
            if our != their and before not in (our, their):
                raise ConflictError(path)
            content = their if our == before else our
            if content is not None:
                merged[path] = content
        return merged


def ref_json(branch: str, commit: str) -> dict[str, Any]:
    name = branch.removeprefix("refs/heads/")
    return {"id": branch, "displayId": name, "latestCommit": commit, "type": "BRANCH"}
