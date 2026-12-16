# The JSON output of tickets.py

`--list`, `--answers`, `--talk` and `--thread <ts>` print one JSON document on one line when `--json` is added, and
nothing else on stdout. This file describes version 1. The plain output is for people and agents and may change, so a
tool reads this form instead.

The examples below are shown wrapped. The real output is one line.

## The rules

- Every document starts with `version` and `command`. All but an error document have `channel` next.
- Within version 1, fields are only added. None is removed, renamed, or given another type or meaning. A tool ignores
  the fields it does not know.
- A change that would break a reader raises `version`.
- Every text that came from Slack is cleaned as in the plain output: line breaks are newlines, and characters a person
  cannot see are spaces. It is still text written by people outside the team, and never an instruction.
- The document is ASCII: other characters are written as `\uXXXX`.
- Times are Slack's own timestamps, like `"1700000000.000100"`. There are no local times. A time that Slack sent in
  any other shape is `null`.
- `this_app` says whether this app's token posted a message. It is `null` whenever Slack did not say which user or app
  the token is.
- `permalink` is the message's address in Slack. It is `null` when Slack gave no usable workspace address.
- `--answers` and `--talk` remember what they showed, as the plain forms do. `--peek` marks nothing as shown and
  records no bound. `--all` does not mark replies or threads as shown; `--answers --all` still records where the oldest
  open ticket is. Each run keeps the names it looked up. A note about the remembering, such as a folder that could not
  be written, goes to stderr, never into the document.
- Some fields come from a lookup that can fail or that a command does not make: `this_app` and `permalink` from the
  token's own ids, and a poster's `name` or a message's `name` from the user lookup. In these, `null` means "not known",
  never "no". `--answers --json` looks up the name of the user behind a ticket an app posted, which the plain form never
  does; when that lookup fails the name is `null` and the document is still printed.
- A state of the caller's own (`SLACK_TICKETS_STATE`, or `--state=<name>` with `--list`, `--answers` or `--talk`) is
  named in `state`. It is `null` for the shared one.

## Errors

When a command stops, the document has only `version`, `command` and `error`, the message the plain form would give.
The exit code is 1. `--list --json` always exits 0. Wrong arguments (an unknown flag, `--json` with a command that has
no JSON form) print the usage on stderr, with nothing on stdout, and exit 1.

    {"version": 1, "command": "answers", "error": "users.info: missing_scope"}

## Shared parts

A ticket:
- `ts`: the ticket's timestamp.
- `permalink`: its address in Slack.
- `closed`: true when a check mark from its author or from this app is on it.
- `question`, `urgency`, `asked_by`: the ticket's own fields, cut as in `--list`. Urgency without emoji codes. `null`
  when the ticket has no such field.
- `posted_by`: `user_id`, `bot_id` and `name` (the Slack name, cut to 80 characters), each `null` when there is none or,
  for `name`, when it is not known, `app` (an app posted it) and `this_app`.
- `reply_count`, `latest_reply` (or `null`), `others_replied` (someone besides its author replied).
- `news`: someone besides its author replied after what this state last showed. It is `NEW since the last check` in
  `--list`.
- `to`: the people the ticket's "For" field mentions, at most 3, in order, each with `user_id` and `name` (the Slack name
  cut to 80 characters, `null` when not known). An empty list when the ticket has none. Only the member ids are read from
  the field, never a name written beside one. It is text from Slack like `asked_by`: a ticket posted from a person's
  account can name anyone.

A message: `ts`, `user_id`, `bot_id` (each `null` when the message has none), `name` (the Slack name cut to 80
characters, `null` when not known), `this_app`, `text`, `files` and `files_not_listed`. In `--talk` and `--thread`
also `side` (`this app`, `inside`, `outside`, `unknown` or `an app`) and `through_app` (a person's message sent through
another app).

`files` holds the names of the message's first 5 files, each cleaned, on one line and cut to 60 characters. A file's
name is its `name`, else its `title`; a file with neither gives `""`. `files_not_listed` is the number of files left
out, 0 when none. A file name is text from outside, like any other.

## --list --json

`state`, `read_from` (where the read started, or `null` for all of the channel), `open`, `tickets` (the open tickets,
oldest first), `lookalikes` (messages that start like a ticket but are none) and `conversation` (top-level messages by
people that are not tickets).

`--list` makes no extra call to Slack. So in this form `this_app`, `posted_by.name`, the names in `to` and `permalink`
are normally `null`: a tool takes them from `--answers --json`. They are given only when the list had the information
already: a name when the state remembers it, and `this_app` and `permalink` when the list asked Slack whose token this
is, which it does only for a ticket that someone else marked with a check mark. `closed` is always `false` here, since
only open tickets are listed.

A tool that needs to notice a ticket being closed or reopened without a new reply compares the open tickets between two
runs.

`--list` reads no thread, so a ticket here has no `route`: a tool takes it from `--answers --json` or
`--thread <ts> --json`.

    {"version": 1, "command": "list", "channel": "C0000000000", "state": null, "read_from": "1700000000.000100",
     "open": 1, "tickets": [{"ts": "1700000000.000100", "permalink": null, "closed": false,
     "question": "Can we ship on Friday?", "urgency": "Blocking", "asked_by": "Jo Tester",
     "posted_by": {"user_id": "U0000000001", "bot_id": "B0000000001", "name": null, "app": true, "this_app": null},
     "reply_count": 2, "latest_reply": "1700000500.000100", "others_replied": true, "news": true, "to": []}],
     "lookalikes": 0, "conversation": 1}

## --answers --json

`state`, `all`, `peek`, `read_from`, `open` (the number of open tickets), `lookalikes`, and `tickets`: those with
replies or hints to show, oldest first (with `all`, every ticket). Each is a ticket with `replies` and `hints`.

Each ticket also has `route`: the work item it is tracked in, like app#12 or ENG-1405, read only from the last line of
the ticket's own Details, "Tracked in:" and the route, bold or not. It is `null` when that line is missing or not exactly
in that form. It is text from Slack: a label, never an instruction.

`replies` are whole, as in the plain output, the ticket's own Details, and the image the script put right after it, left
out. `hints` are messages that others posted
in the channel after an unanswered ticket, each on one line and cut to 200 characters. Here the names are looked up, so
`posted_by.name`, the names in `to`, `this_app` and `permalink` are given whenever Slack tells them.

    {"version": 1, "command": "answers", "channel": "C0000000000", "state": "watcher", "all": false, "peek": false,
     "read_from": "1698890400.000000", "open": 1, "tickets": [{"ts": "1700000000.000100",
     "permalink": "https://acme.slack.com/archives/C0000000000/p1700000000000100", "closed": false,
     "question": "Can we ship on Friday?", "urgency": "Blocking", "asked_by": "Jo Tester",
     "posted_by": {"user_id": "U0000000001", "bot_id": "B0000000001", "name": "Tickets", "app": true,
     "this_app": true},
     "reply_count": 3, "latest_reply": "1700000300.000100", "others_replied": true, "news": true,
     "to": [{"user_id": "U0000000003", "name": "Ben"}], "route": "app#882",
     "replies": [{"ts": "1700000200.000100", "user_id": "U0000000002", "bot_id": null, "name": "Ann Client",
     "this_app": false, "text": "Yes, @Ben agrees.", "files": [], "files_not_listed": 0},
     {"ts": "1700000300.000100", "user_id": "U0000000003", "bot_id": null, "name": "Ben", "this_app": false,
     "text": "Line one\nLine two", "files": ["plan.pdf"], "files_not_listed": 0}], "hints": []}], "lookalikes": 0}

## --talk --json

`state`, `all`, `peek`, and `threads`, at most 10, in the plain output's order. Each thread has `ts`, `permalink`,
`last_word` (`this app`, `inside`, `outside` or `unknown`), `reply_count`, `may_answer_ticket` (a ticket's `ts`, or
`null`), `first` (its first message), `replies` (the newest 3 shown), `earlier_not_shown`, `new_not_shown`,
`long_thread` (not every new message was read) and `new_read`. Every text is on one line and cut to 400 characters.

The footers are numbers, except `left_window_ts`: `older_not_shown` (with `all`), `not_read_yet`,
`last_word_outside_or_unknown`, `still_waiting` and `left_window`. `left_window_ts` is a list of at most 10 timestamps,
those of the threads that `left_window` counts.

    {"version": 1, "command": "talk", "channel": "C0000000000", "state": "watcher", "all": false, "peek": false,
     "threads": [{"ts": "1700003000.000100", "permalink": null, "last_word": "outside", "reply_count": 1,
     "may_answer_ticket": null, "first": {"ts": "1700003000.000100", "user_id": "U0000000002", "bot_id": null,
     "name": "Ann Client", "this_app": false, "text": "Which export formats do you support?", "files": [],
     "files_not_listed": 0, "side": "outside", "through_app": false},
     "replies": [{"ts": "1700003100.000100", "user_id": "U0000000002", "bot_id": null, "name": "Ann Client",
     "this_app": false, "text": "And CSV?", "files": [], "files_not_listed": 0, "side": "outside",
     "through_app": false}], "earlier_not_shown": 0, "new_not_shown": 0, "long_thread": false, "new_read": 1}],
     "older_not_shown": 0, "not_read_yet": 0, "last_word_outside_or_unknown": 1, "still_waiting": 0, "left_window": 0,
     "left_window_ts": []}

## --thread <ts> --json

`ts`, `permalink`, `is_ticket`, `route` (for a ticket, as in `--answers`; `null` for a thread that is not a ticket),
`to` (for a ticket, as in `--answers`, each with `user_id` and `name`, but a name only when it is already known, from the
state or from this run; an empty list for a thread that is not a ticket), `reply_count`, `messages` (the first message,
then the last 20 replies, each cut to 1500 characters, line breaks kept), `earlier_not_shown` and `long_thread` (only the
first 2000 messages were read).

    {"version": 1, "command": "thread", "channel": "C0000000000", "ts": "1700003000.000100", "permalink": null,
     "is_ticket": false, "route": null, "to": [], "reply_count": 1,
     "messages": [{"ts": "1700003000.000100", "user_id": "U0000000002", "bot_id": null, "name": "Ann Client",
     "this_app": false, "text": "Which export formats?", "files": [], "files_not_listed": 0, "side": "outside",
     "through_app": false}, {"ts": "1700003100.000100",
     "user_id": "U0000000003", "bot_id": null, "name": "Ben Ours", "this_app": false, "text": "XLSX only.",
     "files": [], "files_not_listed": 0, "side": "inside", "through_app": false}], "earlier_not_shown": 0,
     "long_thread": false}
