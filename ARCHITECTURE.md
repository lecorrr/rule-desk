# Architecture

## What must never happen

- **Rules that nobody approved decide in production.** What runs is exactly the content that was approved,
  or it does not run.
- **Somebody approves their own change**, or brings along the policy that lets it through.
- **A document is decided twice, or past a daily limit**, however many engines work.
- **Bad rules stay in production because something else is down**: Jira, Bitbucket, Confluence, or the desk.
- **People hear of what has not happened, or hear the same thing twice.**

## In numbers

| | |
|---|---|
| Changes of the rules | a few in a week, a handful under way at the same time |
| Documents | 6,000 on a working day in the lab, and 130,000 in the month that a forecast replays |
| An engine | takes up to 200 documents of one client at a time, and looks for work every half second. 13,000 documents a second on a desktop |
| The desk | looks at everything once a minute, at once when a webhook wakes it, and every 5 s while a release is on trial or on watch |
| A forecast | About 4 s from the push to the report |
| The products may be away | for as long as they like: the desk asks again after 10 s, and then less and less often, down to every 10 min |
| The engines may be away | documents wait. On a watch the old rules come back after 10 min, because the policy says so |
| The desk may be away | for as long as it likes while nothing is on watch. During a watch nobody looks until it is back: seconds after a crash, two minutes when it froze |

## When something fails

The desk may be killed after it has done something and before it has written that down. Then it does it again.
So every call either has a key by which the other side knows it, or the desk looks first whether it was made.

| Call | The other side is down | It is slow | The call came through twice |
|---|---|---|---|
| Engine to the bank's database | Documents wait. The engine tries again after half a second, and up to 30 s. `/healthz` fails after a minute | It has 60 s for an answer, then it counts as down | A batch is one transaction, and a document has one decision by its key |
| Engine to one client's documents | One batch that fails lets its client rest, from a second up to 30 s, and the others go on. Three in a row are taken for the database. `/healthz` counts clients that have failed for a minute, and the log names them | A client that stays locked for five seconds is waited for, a second at a time. After a minute `/healthz` counts it too | The same |
| Desk to the bank's database | No engine decides anything either. The desk tries again every 5 s | 60 s | A release goes out once and comes back once. A repeated call gets the number of the first switch |
| Desk to its registry | **The desk ends, and nobody watches production until the registry is back.** A person can roll back with `rule-desk rollback`, which needs the bank's database alone | 60 s | A record is saved over the revision that was read, or not at all |
| Desk to Bitbucket | Checks and approvals wait. So does production, because nobody can read whether there is a freeze. A watch goes on | 5 s to connect, 20 s for each part of an answer, 60 s for all of it | Builds and the report have keys. The comment has a hidden mark, and the desk looks for it before it writes |
| Desk to Jira | The risk officer's approval waits. The issue hears everything later, in its order | the same | Comments and incidents carry marks too. An issue that has its status is not moved |
| Desk to Confluence | The pages stay as they are | the same | Each version says which content it has. The same content is not written again |
| Webhooks to the desk | Nothing is lost, the desk looks once a minute anyway | 10 s for a request, 100 at the same time | A webhook only wakes the desk |

**Freezing is worse than dying.** Oracle notices at once when a program is killed, and frees its locks. But an
engine that freezes in the middle of a batch, or loses its machine, keeps the rules locked, and a rollback has
to wait. So Oracle ends every session of these programs that says nothing for a minute. While the rollback
waits, the other engines wait behind it, and nobody decides by the bad rules. Measured: 109 s until the switch
got through, and 115 s until a second desk took over from a frozen one. After a kill it takes 5 s at most.

`make drill` kills the desk and the three products while bad rules are in production. The tests kill the
desk at every single write (`desk/test_kills.py`), and run random sequences of people, failures and kills
(`desk/test_any_order.py`).

What is left:

- Jira finds an incident by its label. A cluster of several nodes may find a new issue only after some seconds.
  A desk that dies right after it has opened an incident, and is back within them, opens a second one.
- A pull request that was opened, merged and gone while the desk was down never gets a record. Its rules do
  not go anywhere either: only a release puts rules in force.

## What it is made of

```mermaid
flowchart TB
    engineers["Engineers"] -->|"pull request, review, merge"| bitbucket["Bitbucket"]
    officer["Risk officer"] -->|"approval"| jira["Jira"]
    everybody["Everybody"] -->|"which rules, and why"| confluence["Confluence"]
    bitbucket <-->|"rules and approvals, report and builds"| desk["The desk"]
    jira <-->|"approvals, status and incidents"| desk
    confluence <-->|"pages"| desk
    desk -->|"trial"| test
    desk <-->|"changes, checks, releases"| registry[("Registry")]
    desk -->|"forecast, rollout, watch, rollback"| production
    subgraph test ["Test"]
        direction LR
        documents1[/"documents"/] --> engine1["engine"] --> decisions1[/"decisions"/]
    end
    subgraph production ["Production"]
        direction LR
        documents2[/"documents"/] --> engine2["engines"] --> decisions2[/"decisions"/]
    end
```

The registry, test and production are Oracle databases.

Two programs in one package:

- **The engine** decides documents. It takes a client's waiting documents, asks the rules in force, and
  writes the decisions, the day's totals and the new status in one transaction.
- **The desk** changes the rules. It follows a pull request until its rules are kept in production, or
  rolled back.

They share the core, and nothing else. The engine does not know that the desk exists.

## The life of a change

| Stage | What happens | It moves on when |
|---|---|---|
| `checking` | The rules at the head of the pull request are read, linted, tried on the example cases, and replayed on 30 days of history | the check is posted to Bitbucket and Jira |
| `approval` | A second engineer reviews. If the change has a high impact, a risk officer approves in Jira | everybody the policy asks for has approved exactly this content. After seven days the check is made again, and the officer is asked again |
| `approved` | Bitbucket's required builds turn green | a person merges |
| `test` | The release is in force on test | enough documents were decided there exactly as a replay decides them |
| `scheduled` | It waits for a window, for the end of a freeze, or for the release before it. An emergency waits for none of them, only for a watch that is under way, and overtakes the others. What was overtaken is aborted when the emergency stays | the window opens |
| `watch` | The release is in force in production, and is compared with the forecast | enough time and documents went by without a surprise |
| `done`, `rolled_back`, `declined`, `aborted` | The end. `aborted` says what a person has to decide | |

## Modules

A row may use the rows below it and never one above. The engine and the desk do not use each other.

| Module | Owns |
|---|---|
| `lab/` | no part of the product: a simulated bank, fakes of the three products, the demo and the drill |
| `cli.py`, `engine_program.py` | the commands of the two programs: what a person asks, and the exit code |
| `wiring.py` | which parts are put together, and who closes them |
| `settings.py` | every setting, checked at the start |
| `serving.py`, `logs.py` | HTTP for webhooks, `/healthz` and `/metrics`; the log as JSON lines |
| `engine/` | the loop that decides documents (`loop`), one client's documents in one transaction (`batch`), its SQL (`store`) |
| `desk/` | three loops and the lock that makes this desk the only one (`service`, `loops`): before the merge (`reviewing`, `checking`), after it (`deploying`), what people get to read (`notifying`). Beside them the record of every step (`records`), webhooks (`webhooks`), and what a person does by hand (`operating`) |
| `adapters/` | one outside thing per file: `bitbucket`, `jira`, `confluence`, `environment` (a bank's database), `registry` (the desk's own). `rest` and `oracle` hold what those share, `replaying` spreads a replay over processes, `administration` sets the products up, `addresses` knows where people find a page, `terminal` prints |
| `ports.py` | what the desk needs from the outside, as protocols |
| `core/` | all that can be decided without asking anybody: the rule language (`model`, `reading`), a decision (`deciding`), the lint and the ceiling (`lint`), the replay (`replay`), the example cases (`examples`), the policy (`policy`), a whole check (`inspecting`), the verdict of a watch (`watching`), the next step of a change (`change`, `flow` until the merge, `releasing` after it), and every text that people read (`text`, `messages`, `answers`) |
| `errors.py` | the base of all errors that a person can do something about |

`import-linter` enforces it, with three rules more: the core has no input, output or clock; the desk knows its
ports and no adapter; and no adapter knows another one.

### If this changes, that is the place

| Change | Place |
|---|---|
| A new condition in the rules | a field in `core/model.py`, its test in `core/deciding.py`, its line in `core/lint.py` and in `core/messages.py`. Tests fail until all four know it |
| Another way for an old condition to work | nowhere. Add a new condition, because a replay has to decide the past as the engine did |
| A stricter check of the rules | `core/lint.py`, which looks at new rules. `core/model.py` also reads the stored ones, and a rollback needs those |
| Another threshold for approval | `policy.yaml` in the repository of the rules, not in this one |
| Jira's workflow has other names | the setting `RULE_DESK_JIRA_STATUSES` |
| Atlassian Cloud in place of Data Center | three new files in `adapters/`, behind the same ports |
| Another place for the documents | `adapters/environment.py` and `engine/store.py` |

## Decisions and their price

**The rules in force are a row, not a message.** An engine reads that row in the transaction in which it
decides. So a switch takes effect everywhere at once, no document is decided by a mixture, and after a rollback
no engine can still hold the old rules in a cache.
*Price:* a switch waits for the slowest engine, and the others wait with it.

**An engine takes a client, not a document.** Daily limits belong to a client. Whoever holds the lock on the
client's row decides its documents, in order. Two engines cannot both see room for the last payment under a
limit, and one lock per transaction cannot deadlock.
*Price:* a client who sends ten thousand documents at once is served by one engine. And a crash of Oracle can
leave the row locked by a transaction that nobody has any more. Oracle undoes it for whoever waits for the
row, so an engine that has passed a client over for five seconds waits for it once.

**One implementation decides, live and in a replay.** And the replay proves itself first: with the rules of that
time it has to come to every decision that the engine came to. If it does not, there is no forecast.
*Price:* a rule can only ask for facts that are stored with the decision, and never for an outside service.

**A replay only knows what has happened.** Raising a limit to five million changes nothing in a month without
such a payment. So the check also computes, from the rules alone, the largest payment that could pass without a
person, and the policy has a threshold for that too.

**Webhooks only wake.** They get lost, arrive twice and out of order. So the desk checks the signature, does not
even read the rest, and asks the products what is true. That is also the only way to learn that a pull
request was opened again, because Bitbucket sends nothing for it.
*Price:* some more requests, and a minute of delay after a lost one.

**One desk works, others stand by.** A lock in the registry lets one desk through. But what keeps the data right
is that every write names the revision it has read, and that production refuses a switch from other rules than
the expected ones. Two desks would be slower, not wrong.

**The next step is a pure function.** `core/flow.py` and `core/releasing.py` get all that is known about a
change and return one step. The desk carries it out and asks again. That is what makes every kill and every
order testable.

**Production first, people second.** The watch rolls rules back with the bank's database and the registry,
whatever the three products do. They hear of it when they answer again.

**What was approved is what runs.** Approvals belong to a digest of the content, and the merge commit is read
again before a release is made.
*Price:* when the main branch moves, every open change has to take it in, and is checked and approved anew.

**The desk cannot approve.** It reads who did, and checks them against the policy on the main branch.

**The desk never touches the main branch.** So after a rollback it still has the rules that did not stay, and
the next change brings them along without showing them in its diff. That is why every forecast compares with
production and not with the main branch, and why the report says when the two differ.
*Price:* somebody has to put the main branch right.

**After a rollback, test keeps the rules.** That is where somebody will look for the mistake. The next release
replaces them.

**`/healthz` is for alerts, not for restarts.** It fails when Jira is out of reach too, and a restart does not
bring Jira back.

Left out on purpose:

- **A message queue or Consul** between the desk and the engines. The rules have to change in the transaction
  that decides, and only the database is part of that.
- **Pages of its own.** People already work in Jira, Bitbucket and Confluence.
- **A rollout to a tenth of the clients first.** It would make a loss smaller still. But then two rule sets are
  in force, and everything that says "the rules" would have to say for whom.

## Threat model

What there is to win: rules that post a payment nobody would have let through. What there is to lose beside
money: bank secrecy, because documents name clients, accounts and purposes.

Trust ends where data comes in: from the repository (rules, lists, cases, policy, titles), from the products
(who approved, who pushed), from the network (webhooks), and from people with a command line.

| What can go wrong | What stands against it | Tested |
|---|---|---|
| An author approves their own change | An approval counts only from the people the policy names, and never from the author or anybody who pushed to the branch | `core/test_flow.py`, `desk/test_before_the_merge.py` |
| A pull request makes its author a reviewer, or lifts a threshold | The policy that counts is the one on the main branch. A change of the policy always has a high impact | the same |
| Two pull requests on one issue, so that the officer's approval of one lets the other through | An issue belongs to the first one until that has ended | `desk/test_before_the_merge.py` |
| Something else is merged than was approved | Approvals belong to a digest of the content, and the merge commit is read again before a release is made | the same |
| Somebody merges past the check | Bitbucket requires two builds of the desk. Whoever can switch that off can merge, but the desk makes no release of it | `core/test_flow.py` |
| Somebody commits as somebody else | `rule-desk setup` turns on Bitbucket's hook that refuses it. Who pushed counts as an author too | `contract/test_bitbucket.py`, on the fake |
| A stranger sends webhooks | HMAC over the body, compared in constant time; at most 1 MB and 10 s. A webhook can only make the desk look | `test_serving.py` |
| Somebody holds many connections open | The desk takes 100 and sends the others away, closes one that says nothing for 10 s, and never holds more than 200, because it needs its file descriptors for the database. It works without webhooks too. The port speaks plain HTTP and belongs behind a reverse proxy with TLS | `test_serving.py` |
| A rule file that ruins the parser | Only text, lists and mappings: no tags, anchors or aliases, 12 levels at most, 2 million characters at most | `core/test_reading.py` |
| An issue or a comment with the desk's own mark, so that an incident is never opened | Only what the desk's own account has written counts | `contract/test_jira.py`, `contract/test_bitbucket.py` |
| An approved pull request that is redirected to another branch before the merge | Only a merge into the main branch becomes a release | `desk/test_before_the_merge.py` |
| A title full of markup in a comment or a page | Text becomes blocks, and each adapter escapes for its own product | `adapters/test_markup.py` |
| A change that no month of history shows | The largest payment that could pass without a person is computed from the rules, and has a threshold | `core/test_lint.py`, `core/test_policy.py` |
| Many small payments, each under its limit | Daily limits are counted while the client's row is locked | `engine/test_engine.py` |
| Somebody uses the desk's password for the bank to put rules in force | **Not prevented, but noticed.** The bank's database keeps every switch, and that password cannot remove one. The desk compares them with its releases: `/healthz` fails within a minute, and `rule-desk status` says what to do | `core/test_releasing.py`, `desk/test_any_order.py` |
| A rollback brings back something else | The database refuses rules other than those the release has replaced | `contract/test_environment.py` |
| Somebody uses the desk's token for the products | It can turn the builds green, and somebody could merge. The desk makes no release of what it has not let through itself. Keep its account off the lists in the policy | `core/test_flow.py` |
| A setting points test and production at one database | The desk refuses to start | `test_settings.py` |
| A secret in a log or an error | Secrets are typed as such, and errors name the variable and never its value | `test_settings.py` |

Rights in the databases, each checked on a real Oracle (`engine/test_schema.py`,
`adapters/test_oracle_registry.py`):

- `ENGINE` decides documents and cannot change rules.
- `DESK` reads documents and decisions, and changes rules only through a package that checks the expected
  ones. It cannot touch a document or a decision.
- `REGISTRY_APP` adds to the history and to the checks and cannot change them.
- `BANK_APP`, in the lab, is the bank's own application: it brings documents in.
- Nobody can log in as the owner of the tables.

What people can read, and where:

- **Bitbucket, Jira and Confluence** get counts, sums, and the largest payments that would change sides: the
  number of the document, its amount, and the payee cut down to `UA…6001`. No client, no purpose.
- **The log** has numbers of pull requests and releases, codes of clients, and the reasons people gave.
- **`rule-desk why`** shows a whole document. It runs with the desk's password for the bank, so it is as open
  as that password is.

What is accepted:

- A database administrator of the bank can do everything. That is so without this program too.
- A risk officer and a reviewer who agree to cheat get their change through. The report, their names and the
  switch stay on record.
