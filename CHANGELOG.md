# Changelog

## 0.2.0 (2026-12-25)

What a review and a stress test found. The desk and the engines have to be updated together.

New:

- The risk officer is asked when one client could get more past a person in a day than before. The threshold is
  `client_day_without_person` in the policy.
- An approval of the risk officer counts for one issue and one pull request at a time.
- An emergency overtakes what waits for a window.
- `make load` measures how fast the engines decide, and proves every decision after killing some of them.
- The lab takes ports that are free.

Fixed, engines:

- A client whose documents cannot be decided no longer holds the others up.
- A client that a crash of Oracle has left locked is decided again. Before, the engines passed it over without a
  word.

Fixed, desk:

- Only a merge into the main branch becomes a release.
- Only what the desk itself has written counts as its mark in an issue.
- Characters that nobody sees no longer hide a word of a purpose from a rule.
- What a client has written can no longer send commands to a terminal.
- A pull request that fails no longer holds the others up, and the health check says which one it is.
- A forecast that is older than seven days is made again before the release.
- Documents that were waiting when a release began have a budget of their own. One old document used to give bad
  rules room for thousands of payments.
- The average day of a bank with less than a month of history is taken from the days that it has.
- Rules that come back into force are watched again.
- Connections that never send a request can no longer use up the desk's file descriptors.

Before you update:

- The engine now reads purposes without invisible characters. If the last month has such a purpose, a replay can
  come to another decision than the old engine did, and then there is no forecast until that day is a month ago.
- 0.1.0 cannot read what 0.2.0 has stored with the new fields. To go back, finish the changes that are under way
  first, and take `client_day_without_person` out of the policy.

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
