# ADR-0004 — Tools read JSON, and keep a state of their own

Date: 2026-12-03
Status: accepted

## Context

A session watched a tickets channel for a week through a wrapper around the script. The wrapper parsed the plain
output. When a later version added text after a ticket's `ts`, 9 of 44 tickets fell out of its watch with no error. It
also could not use the fast check: every session of a project shares `.slack-tickets/state.json`, so one session's
check marked replies as shown and hid them from another. It read the whole channel with `--answers --all` every 30
minutes instead, which took minutes.

## Decision

The plain output is for people and agents and may change. `--json` on `--list`, `--answers`, `--talk` and
`--thread <ts>` prints one JSON document with a version number, built from the same data as the plain output. Within a
version, fields are only added; a change that would break a reader gets a new version. A test pins every field and its
type, and another checks that `docs/json.md` names each one.

A caller that checks on its own names a state of its own, with `SLACK_TICKETS_STATE` or `--state=<name>`. It is a second
file beside the shared one, `.slack-tickets/state-<name>.json`, with everything the shared one holds. A run reads and
writes only its own state, except that `--reopen` lowers the read bound of every state, the shared one and each named
one, in every place it is kept, and changes nothing else in them; `--thread` and `--reply` take remembered names from it
and write none. The name is a short word, never a path.

## Consequences

The JSON still reaches agents, so every text in it is cleaned as in the plain output, a file name is cut and at most
five are listed per message, and `--talk` keeps its limits. Replies under a ticket are whole, as in the plain output.

A state is not a boundary between people: anyone in the project can read or plant one. It is untrusted like the shared
file, with the same checks, and since a run never reads another state (`--reopen` lowers the read bound of every state,
the shared one and each named one, in every place it is kept, and changes nothing else in them), it cannot make another
caller read less of the channel.

Each state keeps its own read bound. `--reopen`, which takes the app's check mark off a ticket, moves every state's
bound back to the ticket it opens, so each caller whose state has a bound lists it at once. States past the cap of 50
are named in the output. A state whose first check is still running when the reopen happens records its own bound
afterwards and may miss a reopened ticket older than two weeks until `tickets.py --answers --all`. It is the one command
that writes into other states, and there it changes only that channel's bound, and only downward. A check that began
before it keeps the lowered bound when it saves.

No JSON form is pre-approved, so ADR-0002 stands as it was. A tool runs the JSON forms itself, as a subprocess, which no
permission rule gates. In Claude Code an agent that runs one by hand is asked first.
