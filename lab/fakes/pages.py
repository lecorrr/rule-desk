"""The pages that people see in a browser: the few that a change of the rules needs.

A button does what the REST API does, as the person that was chosen at the top of the page. There
are no passwords: this is a lab, and it listens on this machine only.
"""

from __future__ import annotations

import difflib
import re
from collections.abc import Callable, Collection, Mapping
from dataclasses import replace
from urllib.parse import quote, urlencode

from lab.fakes.bitbucket import Bitbucket, PullRequest
from lab.fakes.confluence import Confluence, Page
from lab.fakes.html import (
    Html,
    Piece,
    button,
    from_markdown,
    from_wiki_markup,
    link,
    table,
    tag,
)
from lab.fakes.jira import Issue, Jira
from lab.fakes.repository import MAIN
from lab.fakes.web import ApiError, InProcessTransport, Product, Request, Response, Values
from lab.people import Person, Site, Workspace
from ruledesk.ports import RejectedError

_STYLE = """
body { font: 15px/1.5 system-ui, sans-serif; margin: 0; color: #1d2330; background: #f5f6f8; }
header { background: #23344f; color: #fff; padding: 10px 24px; }
header a { color: #cfe0ff; margin-right: 14px; } header b { margin-right: 24px; }
header small { color: #aebbd0; } main { max-width: 1000px; margin: 20px auto; padding: 0 24px; }
section { background: #fff; border: 1px solid #dfe3ea; border-radius: 8px; padding: 14px 20px;
  margin-bottom: 16px; } h1 { font-size: 22px; } h2 { font-size: 16px; margin: 4px 0 10px; }
h3 { font-size: 15px; margin: 14px 0 6px; } a { color: #1f5fbf; }
table { border-collapse: collapse; margin: 8px 0; } th { text-align: left; background: #f0f3f8; }
th, td { border: 1px solid #dfe3ea; padding: 4px 10px; vertical-align: top; }
pre { background: #f7f8fa; padding: 10px; overflow-x: auto; font-size: 13px; line-height: 1.4; }
pre .add { background: #dff5e3; } pre .del { background: #fde4e1; }
form.inline { display: inline; } button { font: inherit; padding: 4px 12px; margin: 2px 6px 2px 0;
  border: 1px solid #b8c1d0; border-radius: 6px; background: #fff; cursor: pointer; }
button:hover { background: #eaf0fb; } button.on { background: #ffd666; border-color: #ffd666; }
input[type=text], textarea { font: inherit; width: 100%; box-sizing: border-box; padding: 6px; }
textarea { font: 13px/1.4 ui-monospace, monospace; height: 420px; }
.state { font-weight: 600; } .good { color: #1c7c3c; } .bad { color: #b3261e; }
.wait { color: #8a5a00; } .error { background: #fde4e1; }
"""
_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'",
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "no-store",
}
_REFRESH_SECONDS = 5

_STATES = {"OPEN": ("відкритий", "wait"), "MERGED": ("злитий", "good"),
           "DECLINED": ("відхилений", "bad")}  # fmt: skip
_BUILDS = {"SUCCESSFUL": ("пройшла", "good"), "FAILED": ("не пройшла", "bad"),
           "INPROGRESS": ("триває", "wait")}  # fmt: skip
_ACTIONS = {
    "OPEN": (("Погодити", "approve"), ("Відкликати погодження", "unapprove"),
             ("Злити", "merge"), ("Відхилити", "decline")),
    "DECLINED": (("Відкрити знову", "reopen"),),
}  # fmt: skip


class Pages:
    """Adds the pages to the three products."""

    def __init__(
        self, jira: Jira, bitbucket: Bitbucket, confluence: Confluence, tokens: Values
    ) -> None:
        self._jira, self._bitbucket, self._confluence = jira, bitbucket, confluence
        self._tokens = tokens
        project, slug = re.findall(r"projects/([^/]+)/repos/([^/]+)", bitbucket.where)[0]
        self._workspace = Workspace(
            jira=Site("http://jira", InProcessTransport(jira)),
            bitbucket=Site("http://bitbucket", InProcessTransport(bitbucket)),
            confluence=Site("http://confluence", InProcessTransport(confluence)),
            project=jira.project,
            repository=(project, slug),
            space=confluence.space,
        )
        self._prs = f"/{bitbucket.where}/pull-requests"
        self._browse = f"/{bitbucket.where}/browse"
        for product, start in ((jira, "/issues"), (bitbucket, self._prs), (confluence, "/pages")):
            product.route("GET", "/", lambda _, start=start: _redirect(start))
            product.route("POST", "/user", _choose_user)
        self._add_jira()
        self._add_bitbucket()
        self._add_confluence()

    # --- what all of them have

    def _show(self, product: Product, request: Request, title: str, *body: Piece,
              refresh: bool = False) -> Response:  # fmt: skip
        host = request.host.rpartition(":")[0] or "127.0.0.1"
        products = [
            link(one.name, f"http://{host}:{one.public_port}/")
            for one in (self._jira, self._bitbucket, self._confluence)
        ]
        people = [
            tag(
                "button",
                login,
                name="user",
                value=login,
                class_="on" if login == request.user else None,
            )
            for login in product.logins
            if login != "rule-desk"
        ]
        back = tag("input", type="hidden", name="back", value=request.target)
        reload = tag("meta", http_equiv="refresh", content=_REFRESH_SECONDS) if refresh else ""
        content = tag(
            "html",
            tag(
                "head",
                tag("meta", charset="utf-8"),
                reload,
                tag("title", f"{title} - {product.name} (макет)"),
                Html(f"<style>{_STYLE}</style>"),
            ),
            tag(
                "body",
                tag(
                    "header",
                    tag("b", f"Макет {product.name}"),
                    products,
                    tag("small", "для навчання, не продукт Atlassian"),
                    tag("form", back, "Я зараз: ", people, method="post", action="/user"),
                ),
                tag("main", tag("h1", title), body),
            ),
            lang="uk",
        )
        return Response(f"<!DOCTYPE html>{content}", content_type="text/html", headers=_HEADERS)

    def _act(
        self, product: Product, request: Request, action: Callable[[Person, Values], str]
    ) -> Response:
        """Does something as the chosen person, and goes to the page that `action` returns."""
        if not request.user:
            problem = "Спершу виберіть угорі, хто ви."
        else:
            person = Person(request.user, self._tokens[request.user], self._workspace)
            try:
                return _redirect(action(person, request.form()))
            except (RejectedError, LookupError, RuntimeError, ValueError) as error:
                problem = str(error)
            finally:
                person.close()
        back = link("Назад", request.path.rpartition("/")[0])
        page = self._show(product, request, "Не вийшло", _box("", tag("p", problem), back))
        return replace(page, status=409)

    def _add_form(self, product: Product, path: str, action: Callable[..., str]) -> None:
        """A path that takes a form. Its named groups go to `action` as arguments."""

        def handle(request: Request, **values: str) -> Response:
            return self._act(product, request, lambda person, form: action(person, form, **values))

        product.route("POST", path, handle)

    # --- Jira

    def _add_jira(self) -> None:
        jira, issue = self._jira, "/browse/(?P<key>[A-Z0-9_]+-[0-9]+)"
        jira.route("GET", "/issues", self._issues)
        jira.route("GET", issue, self._issue)

        def create(person: Person, form: Values) -> str:
            labels = ("emergency",) if "emergency" in form else ()
            return f"/browse/{person.open_issue(form['title'], form.get('text', ''), labels)}"

        def move(person: Person, form: Values, key: str) -> str:
            person.move_issue(key, form["status"])
            return f"/browse/{key}"

        self._add_form(jira, "/issues", create)
        self._add_form(jira, f"{issue}/move", move)

    def _issues(self, request: Request) -> Response:
        rows = [
            (_issue_link(issue), issue.type, issue.summary, issue.status, issue.author)
            for issue in reversed(self._jira.issues.values())
        ]
        new = tag(
            "form",
            tag("p", "Що змінити: ", tag("input", type="text", name="title", required="")),
            tag("p", "Навіщо: ", tag("input", type="text", name="text")),
            tag("p", tag("input", type="checkbox", name="emergency"), " термінова, не чекає вікна"),
            tag("button", "Створити задачу"),
            method="post",
            action="/issues",
        )
        return self._show(
            self._jira, request, "Задачі",
            _box("Нова зміна", new),
            _box("Усі", table(("Задача", "Тип", "Назва", "Статус", "Автор"), rows)),
        )  # fmt: skip

    def _issue(self, request: Request, key: str) -> Response:
        issue = self._jira.issue(key)
        moves = [
            button(status, f"/browse/{key}/move", status=status)
            for status in self._jira.transitions(issue).values()
        ]
        facts = [
            ("Тип", issue.type),
            ("Статус", tag("span", issue.status, class_="state")),
            ("Автор", issue.author),
            ("Мітки", ", ".join(issue.labels) or "немає"),
        ]
        comments = [
            tag("div", tag("b", comment["author"]["name"]), from_wiki_markup(comment["body"]))
            for comment in reversed(issue.comments)
        ]
        return self._show(
            self._jira, request, f"{key} {issue.summary}",
            _box("", table((), facts), from_wiki_markup(issue.description)),
            _box("Перевести в статус", moves),
            _box("Коментарі", comments or "Ще немає."),
            _box("Історія", _history(issue)),
            refresh=True,
        )  # fmt: skip

    # --- Bitbucket

    def _add_bitbucket(self) -> None:
        code, pr = self._bitbucket, rf"{self._prs}/(?P<number>\d+)"
        file = f"{self._browse}/(?P<path>.+)"
        code.route("GET", self._prs, self._pull_requests)
        code.route("GET", pr, self._pull_request)
        code.route("GET", self._browse, self._files)
        code.route("GET", file, self._file)
        actions: Mapping[str, Callable[[Person, int], object]] = {
            "approve": Person.approve,
            "unapprove": lambda person, number: person.approve(number, "UNAPPROVED"),
            "merge": Person.merge,
            "decline": Person.decline,
            "reopen": Person.reopen,
        }

        def act(person: Person, form: Values, number: str) -> str:
            actions[form["action"]](person, int(number))
            return f"{self._prs}/{number}"

        self._add_form(code, f"{pr}/act", act)
        self._add_form(code, file, self._commit)

    def _pull_requests(self, request: Request) -> Response:
        rows = [
            (link(f"№{pr.id}", f"{self._prs}/{pr.id}"), pr.title, _state(pr), pr.author)
            for pr in reversed(self._bitbucket.pull_requests.values())
        ]
        return self._show(
            self._bitbucket, request, "Пул-реквести",
            _box("", tag("p", "Щоб запропонувати зміну, відкрийте файл: ",
                         link("файли репозиторію", self._browse))),
            _box("Усі", table(("", "Назва", "Стан", "Автор"), rows) if rows else "Ще немає."),
        )  # fmt: skip

    def _pull_request(self, request: Request, number: str) -> Response:
        pr = self._bitbucket.pull_request(number)
        buttons = [
            button(text, f"{self._prs}/{number}/act", action=action)
            for text, action in _ACTIONS.get(pr.state, ())
        ]
        branch = pr.branch.removeprefix("refs/heads/")
        reviews = [
            f"{login}: {'погоджено' if status == 'APPROVED' else 'не погоджено'}"
            f"{'' if commit == pr.head else ', але раніший вміст'}"
            for login, (status, commit) in pr.reviews.items()
        ]
        comments = [
            tag("div", tag("b", comment.author), from_markdown(comment.text))
            for comment in pr.comments.values()
        ]
        return self._show(
            self._bitbucket, request, f"№{pr.id} {pr.title}",
            _box("", tag("p", _state(pr), f", автор {pr.author}, гілка {branch}"), buttons),
            _box("Збірки", self._builds(pr)),
            _box("Погодження", _list(reviews)),
            _box("Звіт", self._reports(pr)),
            _box("Коментарі", comments or "Ще немає."),
            _box("Зміни", self._diff(pr), self._edit_links(pr, branch)),
            refresh=True,
        )  # fmt: skip

    def _edit_links(self, pr: PullRequest, branch: str) -> Piece:
        if pr.state != "OPEN":
            return ""
        at = urlencode({"at": branch})
        links = [
            [link(path, f"{self._browse}/{quote(path)}?{at}"), " "]
            for path in sorted(self._bitbucket.git.commits[pr.head].files)
        ]
        return tag("p", "Змінити в цій гілці: ", links)

    def _builds(self, pr: PullRequest) -> Piece:
        builds = self._bitbucket.builds.get(pr.head, {}).values()
        shown = [
            tag(
                "li",
                tag("span", _BUILDS[build["state"]][0], class_=_BUILDS[build["state"]][1]),
                f" {build.get('name', build['key'])}: {build.get('description', '')} ",
                link("докладніше", build["url"]),
            )
            for build in builds
        ]
        missing = self._bitbucket.missing_builds(pr) if pr.state == "OPEN" else []
        wait = tag("p", f"Злиття чекає: {', '.join(missing)}", class_="wait") if missing else ""
        return [tag("ul", shown) if shown else "Ще немає.", wait]

    def _reports(self, pr: PullRequest) -> Piece:
        code = self._bitbucket
        shown: list[Html] = []
        for (commit, key), report in code.reports.items():
            if commit != pr.head:
                continue
            facts = [(fact["title"], str(fact["value"])) for fact in report.get("data", ())]
            notes = [_note(note) for note in code.annotations.get((commit, key), ())]
            shown += [tag("h3", report["title"]), tag("p", report.get("details", ""))]
            shown += [table((), facts)] if facts else []
            shown += [tag("ul", [tag("li", note) for note in notes])]
        return shown or "Ще немає."

    def _diff(self, pr: PullRequest) -> Html:
        commits = self._bitbucket.git.commits
        before = commits[pr.merge_commit].parents[0] if pr.merge_commit else pr.base
        old, new = commits[before].files, commits[pr.merge_commit or pr.head].files
        lines: list[str] = []
        for path in sorted(old.keys() | new.keys()):
            texts = (old.get(path, "").splitlines(), new.get(path, "").splitlines())
            lines += difflib.unified_diff(*texts, f"a/{path}", f"b/{path}", lineterm="")

        def kind(line: str) -> str | None:
            if line.startswith(("---", "+++")):
                return None
            return {"+": "add", "-": "del"}.get(line[:1])

        return tag("pre", [tag("span", f"{line}\n", class_=kind(line)) for line in lines])

    def _files(self, request: Request) -> Response:
        files = sorted(self._bitbucket.files_at(MAIN))
        links = [tag("li", link(path, f"{self._browse}/{quote(path)}")) for path in files]
        page = _box("", tag("ul", links))
        return self._show(self._bitbucket, request, "Файли основної гілки", page)

    def _file(self, request: Request, path: str) -> Response:
        branch = request.query.get("at", "main")
        files = self._bitbucket.files_at(branch)
        if path not in files:
            raise ApiError(404, f"{path} is not there")
        new = [
            tag("p", "Назва пул-реквеста, з номером задачі на початку: ",
                tag("input", type="text", name="title", required="", placeholder="RULE-12 …")),
            tag("p", "Нова гілка: ", tag("input", type="text", name="branch", required="")),
        ]  # fmt: skip
        same = [
            tag("input", type="hidden", name="at", value=branch),
            tag("p", "Що змінено: ", tag("input", type="text", name="title", required="")),
        ]
        form = tag(
            "form",
            tag("textarea", f"\n{files[path]}", name="content"),
            new if branch == "main" else same,
            tag("button", "Запропонувати зміну" if branch == "main" else "Додати до гілки"),
            method="post",
            action=request.path,
        )
        title = f"{path}, гілка {branch}"
        return self._show(self._bitbucket, request, title, _box("", form))

    def _commit(self, person: Person, form: Values, path: str) -> str:
        files = {path: form["content"].replace("\r\n", "\n")}
        if "at" not in form:
            return f"{self._prs}/{person.propose(form['title'], form['branch'], files)}"
        person.commit(form["at"], files, form["title"])
        branch = f"refs/heads/{form['at']}"
        found = [pr.id for pr in self._bitbucket.pull_requests.values() if pr.branch == branch]
        return f"{self._prs}/{max(found)}" if found else self._prs

    # --- Confluence

    def _add_confluence(self) -> None:
        self._confluence.route("GET", "/pages", self._tree)
        self._confluence.route("GET", "/pages/viewpage.action", self._page)

    def _tree(self, request: Request) -> Response:
        pages = self._confluence.pages.values()

        def below(parent: int | None) -> Piece:
            found = [
                tag("li", _page_link(page), below(page.id))
                for page in pages
                if page.parent == parent
            ]
            return tag("ul", found) if found else ""

        return self._show(self._confluence, request, "Сторінки", _box("", below(None)))

    def _page(self, request: Request) -> Response:
        wiki = self._confluence
        page = wiki.page(request.query.get("pageId", "0"))
        version = f"Версія {page.version}, {page.author}, {page.at[:16].replace('T', ' ')} UTC"
        below = [tag("li", _page_link(one)) for one in wiki.pages.values() if one.parent == page.id]
        return self._show(
            wiki, request, page.title,
            _box("", Html(page.body)),  # the storage format is XHTML, checked when it came in
            _box("Сторінки під нею", tag("ul", below)) if below else "",
            tag("p", tag("small", version)),
            refresh=True,
        )  # fmt: skip


def _box(title: str, *body: Piece) -> Html:
    return tag("section", tag("h2", title) if title else "", body)


def _list(items: Collection[Piece]) -> Piece:
    return tag("ul", [tag("li", item) for item in items]) if items else "Ще немає."


def _state(pr: PullRequest) -> Html:
    text, kind = _STATES[pr.state]
    return tag("span", text, class_=f"state {kind}")


def _note(annotation: Mapping[str, object]) -> str:
    """It is about a line, about a file (line 0), or about the whole pull request (no path)."""
    path, line = annotation.get("path"), annotation.get("line")
    place = f"{path}:{line} " if line else f"{path} " if path else ""
    return f"{place}{annotation['message']}"


def _history(issue: Issue) -> Piece:
    rows = [
        (
            entry["created"][:19].replace("T", " "),
            entry["author"]["name"],
            [f"{one['field']}: {one['fromString']} → {one['toString']} " for one in entry["items"]],
        )
        for entry in reversed(issue.histories)
    ]
    return table(("Коли, UTC", "Хто", "Що"), rows) if rows else "Ще немає."


def _page_link(page: Page) -> Html:
    return link(page.title, f"/pages/viewpage.action?pageId={page.id}")


def _issue_link(issue: Issue) -> Html:
    return link(issue.key, f"/browse/{issue.key}")


def _redirect(path: str) -> Response:
    return Response(status=303, headers={"Location": quote(path, safe="/?=&%")})


def _choose_user(request: Request) -> Response:
    form = request.form()
    back = form.get("back", "/")
    response = _redirect(back if back.startswith("/") and not back.startswith("//") else "/")
    # A cookie belongs to a host and not to a port, so one choice is for all three products.
    cookie = f"user={quote(form.get('user', ''))}; Path=/; HttpOnly; SameSite=Strict"
    return replace(response, headers={**response.headers, "Set-Cookie": cookie})
