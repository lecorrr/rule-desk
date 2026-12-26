# Rule Desk

[![CI](https://github.com/lecorrr/rule-desk/actions/workflows/ci.yml/badge.svg)](https://github.com/lecorrr/rule-desk/actions/workflows/ci.yml)

[Українською](README.uk.md)

A bank lets a rule engine post most payments without a person looking at them. Whoever changes those rules
moves real money, and often learns only afterwards what the change has done. This project is the whole way
of such a change: from the request in Jira through a pull request in Bitbucket and a test environment to
production, where the new rules are watched, and rolled back when they do something that nobody forecast.
Confluence always says which rules are in force, and why.

![What the desk writes in a pull request](docs/images/pull-request.png)

*A pull request wants to post payments up to 5,000 hryvnias to anybody, instead of 1,000. The desk has
decided last month again with the new rules: 5,343 of 128,104 documents would have gone another way.*

**Everything here is invented**: the bank, its clients, their payments and the people. The Oracle databases
are real. Jira, Bitbucket and Confluence are fakes that belong to this project, because the real ones need a
licence.

## Try it

You need Docker 25 with Compose 2.24, or newer ones, 5 GB of free memory and 15 GB on the disk. The first start
downloads 2 GB, most of it Oracle Free, and builds two images. After that the lab is up in about a minute, with
a month of history. It takes ports that are free, and says at the end which ones.

```bash
make up
```

```bash
make demo
```

The demo takes two changes through in five minutes and prints what happens:

1. **A change that is kept.** Payees that a client has paid for long may get 60,000 instead of 50,000. The
   first try has a mistake, and the desk names the file and the line. The corrected one changes little. So a
   second engineer is enough, and the change goes to test, to production, and stays there.
2. **A change that is rolled back.** The one in the picture changes 4.2 % of all decisions, and from 3.5 % on
   a risk officer has to approve too. In production, a thief with the stolen key of a client sends payments of
   almost 5,000 to strangers. The desk sees more pass than the forecast allows, rolls the rules back, and
   opens an incident in Jira.

![What the issue in Jira has heard](docs/images/rolled-back.png)

*The issue in Jira afterwards, the latest first: the old rules are in force again, because 188,782 hryvnias had
gone out without a person where the forecast allowed 183,670.*

```bash
make drill
```

The drill takes a minute and a half and picks the worst moment. Bad rules have just come into production,
clients lose money, and the desk, Jira, Bitbucket and Confluence are killed. The desk comes back first and rolls
the rules back while the three are still away. When they return, everybody hears of it, and hears of it once.

Then it is your turn. Open [Bitbucket](http://127.0.0.1:7990), [Jira](http://127.0.0.1:7991) and
[Confluence](http://127.0.0.1:7992), and choose at the top of a page who you are:

| Be | To |
|---|---|
| `i.bondar`, engineer | open an issue in Jira, change `rules.yaml` in Bitbucket, and name the pull request after the issue: `RULE-12 Raise the limit` |
| `o.koval`, engineer | approve that change, and merge it |
| `n.shevchuk`, risk officer | approve a large change in Jira, by moving the issue to «Погоджено» |

The main branch still has the rules that were rolled back. So your first change brings them along, and its
report says so.

What people read is in Ukrainian: pages, comments, commands. Code and documents are in English.

`make down` stops the lab and keeps its data, `make clean` deletes it.

## How it works

1. **The rules are files in Bitbucket.** The first rule that fits a document decides: post it, show it to a
   person, or reject it. [lab/rules](lab/rules) has the rules of the invented bank and explains the language.
2. **A pull request gets a check.** Mistakes come with file and line, and a rule that can never apply is one
   of them. Then the desk decides the last 30 days twice: with the rules of that time, where every decision
   has to come out as it did, and with the new ones. The report shows the difference.
3. **A policy says who has to approve.** Always a second engineer. A risk officer too, when many decisions
   change, when a larger payment or more for one client in a day could pass without a person, or in an
   emergency. Nobody approves a change of their own, and the policy that counts is the one on the main
   branch.
4. **The merge is the last thing that people do.** Test gets the rules first and has to decide real documents
   exactly as the replay does. Production gets them when a window is open and nothing is frozen.
5. **The desk watches.** More loosened decisions than in the worst such hours of the forecast, plus a
   reserve, and the old rules come back. Every engine reads the rules in the transaction in which it
   decides, so a switch takes effect everywhere at once.
6. **Everybody is told where they work.** Bitbucket gets a report and two builds that a merge has to wait
   for, Jira a status, comments and incidents, Confluence the rules in plain words and a journal of releases.
   If one of them is down, it hears everything later, and the watch goes on without it.

[ARCHITECTURE.md](ARCHITECTURE.md) says what must never happen, what happens when each part fails, why it is
built this way and at what price, and what an attacker could try.

People can ask, and can step in:

| Command | Does |
|---|---|
| `rule-desk status` | which rules are in force, and which changes are on their way |
| `rule-desk why 128344` | which rule decided this document, and what each one before it said |
| `rule-desk check FOLDER` | the check of rule files on one's own machine, without a database or a network |
| `rule-desk rollback --why INC-7` | the old rules in force again. Needs the bank's database and nothing else |
| `rule-desk abort 12 --why ...` | ends a merged change before it gets to production |

In the lab they run in the container of the desk:

```bash
docker compose exec desk rule-desk status
```

## What was measured

On a desktop with 24 threads and 30 GB, with everything in containers on it. A star marks what was measured on
a smaller machine, with four processors and 16 GB.

| Question | Result |
|---|---|
| How long does a forecast take? | About 4 s from the push to the report, for a month of 128,104 documents. For 770,000 documents the replay takes 15 s with two processes and 8 s with four\* |
| How many documents do the engines decide? | One 13,000 a second, two 17,000, four 22,000, and eight no more than four. One engine decides a month of this bank in ten seconds: **the second one is there for the day when the first one dies**. `make load` measures it on your machine |
| How fast are bad rules gone? | Within 10 s of the first stolen payment. Between 40 and 280 of them were posted by then: **the watch limits a loss, it does not prevent one** |
| And if the desk and the three products were just killed? | The old rules are back about 2 s after the desk's start, without waiting for the products |
| What if a program does not die, but freezes with a lock in its hands? | A rollback gets through after 109 s, and a second desk takes over after 115 s\* |
| Can a client get past a daily limit when several engines work at once? | No. `make load` kills one of eight engines every half second while the rules change every second. Afterwards it decides all 60,000 documents again, and each one has exactly the decision that the rules of its moment give |
| What if Oracle is killed while the engines work? | They go on 5 s after it is back. Three times out of three, every one of 40,000 documents was decided once and rightly\* |
| What if the desk is killed, or an answer gets lost? | Nothing is lost and nothing happens twice. The tests kill it at every single write, and 4,900 random sequences of people, failures and kills all end with everybody knowing the same |
| Would the tests notice a mistake in the logic? | They notice 97.6 % of 2,548 deliberate ones. The others change wording, or nothing at all |

## What has not run

- **Jira, Bitbucket and Confluence themselves.** The fakes follow the interfaces of the Data Center versions
  11.3, 10.2 and 10.2, and every kind of call between them and the desk was compared with the description of
  the interface that Atlassian publishes. The tests of these interfaces can run against real products too, and
  have not yet: that needs a licence.
- **A bank.** The documents are a table of this project. In a bank, `adapters/environment.py` is where the
  desk would meet the bank's own engine.
- **TLS and a reverse proxy.** The port for webhooks speaks plain HTTP and belongs behind one.

## With products of your own

1. Give the desk an ordinary account in each product, and list its settings as `x-desk-settings` in
   [compose.yaml](compose.yaml) does. A secret can also be a file in `/run/secrets` with the name of its
   variable. The desk names every setting that is missing or wrong.
2. `rule-desk setup` turns on the webhooks, the required builds and the check of who commits. It needs
   tokens of administrators, once. With `--check` it only looks.
3. `rule-desk bootstrap` puts the rules of the main branch in force where there are none yet.
4. `rule-desk run` works until it is stopped. `/healthz` says what is wrong, `/metrics` is for Prometheus.
   A second desk may run beside the first one, and takes over when that one is gone.

The databases and their users are made by [db/setup](db/setup) and by Flyway from [db](db).

## Working on it

You need [uv](https://docs.astral.sh/uv/) and, for the tests on Oracle, Docker.

```bash
make databases
```

```bash
make check
```

`make load` measures the engines, and `make` lists the other commands.

| Folder | Holds |
|---|---|
| `src/ruledesk/core` | everything that can be decided without asking anybody: rules, replays, policy, the next step of a change |
| `src/ruledesk/desk` | the program that carries a change through |
| `src/ruledesk/engine` | the program that decides documents |
| `src/ruledesk/adapters` | what the programs meet outside: Oracle, Jira, Bitbucket, Confluence |
| `db` | tables, packages and rights of the bank's databases and of the desk's own |
| `lab` | the invented bank, the fakes, the demo and the drill |
| `tests` | one folder per part, and `contract` for what a fake and the real thing both have to do |

MIT licence, see [LICENSE](LICENSE).
