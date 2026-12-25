# rule-desk

Changes to a bank's automatic posting rules, from the request in Jira to the watch after the rollout.

A bank posts most payment documents without a person. Rules decide which: this amount, this payee, this
time of day. A wrong rule pays money out within minutes, so a change of the rules gets the care that a
change of code gets: a check, a second pair of eyes, a trial, a rollout in a window, and a way back.

`make check` runs everything that the pipeline runs. `make help` lists the rest.
