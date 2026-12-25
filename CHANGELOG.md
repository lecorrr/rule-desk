# Changelog

## 0.1.0 (2026-12-25)

The first version.

- A language for posting rules in YAML, with lists, example cases and a policy. Mistakes come with file and
  line, and so do rules that can never apply.
- An engine on Oracle that decides documents: any number of them side by side, daily limits that hold, and a
  switch of rules that takes effect everywhere at once.
- A desk that carries a pull request to production: a replay of the last month as the forecast, approvals in
  Bitbucket and Jira by policy, a trial on test, windows and freezes, a watch, and the rollback.
- Reports, builds, statuses, comments, incidents and pages in Bitbucket, Jira and Confluence (Data Center).
- Commands for people: `status`, `why`, `check`, `rollback`, `abort`, `bootstrap`, `setup`.
- An alarm for rules that came into production past the desk.
- A lab in Docker Compose with an invented bank and fakes of the three products, a demo of two changes, and a
  drill that kills the desk and the products while bad rules are in production.
