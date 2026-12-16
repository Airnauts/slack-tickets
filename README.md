# slack-tickets

An agent skill for asking a client questions through a Slack channel. It ships as a Claude Code plugin, and
`skills/ticket` follows the open [Agent Skills](https://agentskills.io) format, so other agents that read it can use
it too.

- One message per question: the question, an urgency, who asked, our own decision, a short context. By default nobody is
  tagged, and a reviewer tags the right person in the thread. When you ask for a question to go to a person you name,
  the script mentions them, after a check you see in the dry run.
- The details go in the first reply of the thread.
- Claude drafts a batch, shows it, and posts it on one go. A script checks the channel for replies and prints only what
  is new.
- When a new document from the client contradicts an earlier one, Claude proposes a ticket for each conflict.
- A decision we make after a ticket is posted is added to that ticket's thread, so the thread stays the record.
- With the token set, Claude also answers ordinary conversation in the channel, as the app and on your go, and can
  check the channel on a schedule for new replies and for threads that may be waiting on us.

The skill is `/slack-tickets:ticket`. Claude also uses it on its own when a question for the client comes up. Each
time the skill loads in Claude Code it reads the list of open tickets from Slack, so Claude knows what is already
asked. Another agent runs the same command as its first step.

## Install

```
/plugin marketplace add Airnauts/slack-tickets
/plugin install slack-tickets@airnauts
```

The repository is its own marketplace (named `airnauts`), so Claude Code pulls the plugin straight from it. If the
first command fails with a git error, for example because you have no SSH key for GitHub, start Claude Code with
`CLAUDE_CODE_PLUGIN_PREFER_HTTPS=1` set.

To get updates automatically, open `/plugin`, go to Marketplaces, and turn auto-update on for `airnauts`. To update by
hand: `/plugin marketplace update airnauts`, then `/reload-plugins`.

### Other agents

Copy or symlink `skills/ticket` into the agent's skills folder. For Codex that is `.agents/skills/` in the project,
or `~/.agents/skills/` for every project.

The setup steps say what such an agent needs as well: the variables in the shell it starts from, and network access
to `slack.com`.

## Set up

Ask Claude, or your agent, to "set up the tickets". It leads you through the steps one at a time, shows the Slack app
manifest for you to copy, and checks the result in the same session. It never asks for the token: you store it
yourself, from your own terminal. The steps are in [`skills/ticket/references/setup.md`](skills/ticket/references/setup.md),
and the manifest is [`skills/ticket/assets/slack-app-manifest.yaml`](skills/ticket/assets/slack-app-manifest.yaml).

In short: once per workspace, someone creates the Slack app from the manifest and shares its bot token through a
password manager. Once per person, the token goes into the macOS Keychain. The app is invited to each tickets
channel, and each project gets its channel's id, for one session or for good in `.claude/settings.local.json`.

## Without the channel id or the token

The skill still works with less set up, for a question or two:

- **No channel id.** Claude asks which channel the tickets go to, once per session, and passes it to the script with
  `--channel=<id>`. It never picks a channel itself. The flag only works in a project that has no channel set.
- **No token.** With a Slack connector in the session, Claude reads and posts through it, under your own name and one
  message at a time. In a channel shared with another organization the connector cannot send, so Claude creates one
  draft at a time and you send each from "Drafts & Sent" in Slack.
- **Neither a token nor a connector.** Claude says what is missing and offers to lead you through the setup.

For more than a couple of tickets, set the token up: the script posts a whole reviewed batch in one run and remembers
which replies it has shown.

## The register of client documents (optional)

A project with many client documents can keep a register of them, so Claude compares new material against the current
ones. Put it at `.claude/slack-tickets/sources.md` in the project, or at `~/.claude/slack-tickets/<channel id>/sources.md`
to keep it on your machine. A template is in
[`skills/ticket/assets/sources-template.md`](skills/ticket/assets/sources-template.md). Claude gets it with
`tickets.py --sources-template`. Claude reads it with `tickets.py --sources`. That command needs no go from you, also for
the register in your home folder. It prints at most 1 MB, and nothing when the register or its folder is a link. In a
git worktree it also finds a register that is only in the main checkout.

## A channel that is not only tickets

A ticket is a top-level message that starts with `*Q:` and has an `Urgency:` or an `Asked by:` field, bold or not.
Older tickets have a plain `Urgency:` line and no "Asked by", and still count. A message that only starts like a ticket
is left out, and `--list` and `--answers` say how many there were.

A ticket is closed by a check mark from its author or from the app's own token. Anyone else's check mark, a client's
"seen" for example, leaves it open. A ticket the app posted and a person closed by hand from their own account shows as
open again; Claude tells you, and closes it with `tickets.py --close <ts>` on your go.

A closed ticket's thread can still get replies, and `--answers` shows them. When a client asks something new there,
Claude tells you, and on your go reopens the ticket with `tickets.py --reopen <ts>` or proposes a new one. `--reopen`
takes off only the app's check mark; a check mark that the ticket's author added stays until they take it off.

When a client answers in the channel instead of the thread, `--answers` shows the first three messages that other
people posted after an unanswered ticket and before the next one, each shown once, marked as not in its thread. An
answer posted after three other messages is not shown; the ticket stays at no reply yet. Claude treats what is shown as
hints and asks for the answer in the thread.

When the channel also carries conversation, `--list` says so, and Claude ends each new ticket with one line asking for
the answer in its thread. Tickets in a channel of their own do not change.

After the first `tickets.py --answers`, the script reads the channel from the oldest ticket that was open at the last
check, and never less than the last two weeks. It cannot see a ticket closed before that and opened again by removing
its check mark in Slack, or a reply added to a ticket that was closed more than two weeks ago. A ticket opened again
with `tickets.py --reopen <ts>` is read again at once. `tickets.py --answers --all` reads everything and starts over.

A ticket posted from a person's account, not by an app, is marked so in `--list` and `--answers`: anyone
in the channel can post a message shaped like a ticket.

When you ask Claude to answer an ordinary message or thread in the tickets channel, it finds it with
`tickets.py --talk --all`, writes the reply, and shows it with the message it answers in a dry run. On your go the
script posts it in that thread as the Tickets app. The reply starts with your name (`*Reply* (Jo Tester): ...`), since
otherwise the client sees only the app's. Without a token, Claude does the same through the Slack connector under your
own name; in a channel shared with another organization the connector can only create a draft, for you to send.
Without a connector it gives you the text to paste. `--talk` reads only the last two weeks: a thread started before
that is not seen, even when someone replies in it.

## Watching the channel

Ask Claude to check the tickets channel, or call the skill with `check`: `/slack-tickets:ticket check`. It runs
`tickets.py --answers` and `tickets.py --talk` and reports new replies on tickets, then the threads whose last word came
from outside the app's workspace or from someone Slack did not place, each with a proposed reply built from what the
project shows, or with what Claude needs from you. A check with nothing new says so in one line. It never posts, replies
or closes anything: each reply needs your go after you have seen its text. A go is yours, typed after you saw the text,
for one reply at a time: Claude declines a standing "answer these as they come in". In Claude Code the dry run and the
post each ask you too, unless your own settings already allow them. A reply posts as soon as you approve it, with no
draft to send by hand, so if your settings allow every `python3` command, nothing else asks before a post. To keep an
ask, add `Bash(python3 *tickets.py* --post*)` under `permissions.ask` in your own settings; an ask rule wins over a
broader allow rule. With image attachments this rule is what makes sure a person sees the dry run before a file leaves
the machine, for a user whose settings allow every `python3` command; the rule shown already covers a post with an
image, since it has `--post`. The rule catches the usual spelling of a post only, so treat it as a second look, not a
lock, and add rules for `--close` and `--reopen` too. A check marks what it reports as shown; if nobody read that
report, `tickets.py --answers --all` and `tickets.py --talk --all` show it again.

To repeat it in Claude Code, for example every 30 minutes: `/loop 30m /slack-tickets:ticket check`. The loop runs only
while that session is open, and ends after 30 days. Another agent runs the same check from its own scheduler. Without a
token the check reads through the Slack connector, which may ask for each read and remembers nothing between sessions.
When the project has no channel set, every command names it with `--channel=<id>` and so asks each time, unless your
own settings allow it; set `SLACK_TICKETS_CHANNEL` (the setup's last step) for a check that runs without asking.

## The work item of a ticket

A batch ticket may carry `"route"`: the issue or pull request the question belongs to, like `app#882` or `ENG-1405`. The
script checks it against one strict pattern and adds it as the Details' last line, `*Tracked in:* app#882`. The client
sees that line, so it is a label and never a secret, a link or a path, and Claude sets it only for a work item you or
the conversation name. `--answers` shows it after the ticket's `ts` as `| route app#882`, and shows nothing for a ticket
that has none. `--answers --json` and `--thread <ts> --json` give it as `route`, a string or `null`, so a session that
watches the channel can bring an answer back to its issue, also when the session that asked has ended or the ticket came
from another machine.

## Mentioning a person

By default a ticket mentions nobody. When you ask Claude to post a question to a person you name ("post a Slack question
to Ben about the export formats"), the script mentions that person, and Slack notifies them. A mention reaches a real
person, possibly at the client, so it is your call each time, and the script makes it one way only:

- **Only through a field.** A batch ticket takes `"to": ["U0123ABCD"]`, a list of one to three different Slack member
  ids, and `--reply` takes `--to=U0123ABCD` (several separated by commas, and `--to=` only with `--reply`). The script
  adds `*For:* <@U0123ABCD>` at the end of the ticket's field line, after `Asked by`, or as the reply's last line. The
  texts still never hold a mention or a broadcast, so no channel-wide mention and no user group can be posted. An id is
  `U` or `W` followed by 2 to 20 capital letters or digits, the script's own rule; Slackbot is refused. A top-level
  message that already holds a `For` field is refused only when the ticket has `to`; without `to`, a plain `For: Ben`
  line posts as it always did.
- **What is checked.** Before a dry run shows them, and again before the post, the script asks Slack (`users.info`)
  about each id. It refuses, with nothing posted and a line that starts with `Not posted:`, an id Slack cannot find, a
  deactivated person, an app, this app itself, a person in another workspace who shares no channel with the app, and an
  id whose lookup failed. One failing person stops the whole batch, before anything is uploaded or posted. The dry run
  of a ticket that is already posted does not check anyone again.
- **What the dry run shows.** One line per person, for example
  `Mention: U0000000003 (inside, wrote here in the last 14 days): Ben Ours`, with the name Slack gives now, last.
  `outside` is another workspace or a guest, seen from the app's workspace. Slack notifies a mentioned person only when
  they are a member of the channel, and the app's permissions cannot read the members. So the line says whether the
  person started a thread in the channel in the last two weeks, or replied in one started then; when not, it says
  `not seen here`, and a line below says that Slack may notify nobody. Someone who joined or left has not written, and
  someone whose last leave is newer than their last writing counts as not seen. A reply in an older thread does not
  count either, so `not seen here` can be wrong for an active person. For a reply, the people of its own thread count as
  seen only when the thread began in the last two weeks. The dry run of a batch with `"to"` needs the token for this;
  without it, it shows `Mention: <id> (not checked)` and says so.
- **The post code.** A post that mentions someone needs `--post --code=<code>`, the post code its dry run printed, as a
  post with an image does (see "Images"). A `to` or `--to=` that changed after the dry run makes the old code wrong, and
  a wrong or missing code posts nothing. A ticket whose top-level message is already posted mentions nobody again, so
  it alone needs no code, and its dry run says that its `"to"` is not used. Once a ticket's top-level message is posted
  the script prints a line `Mentioned: <member id> (<side>): <name>` for each person, just before that ticket's link, or
  before a reply's result lines.
- **A limit.** A batch mentions at most ten different people in the tickets it would post in one run; more is refused
  before any lookup, and the batch is posted in parts. Each person is looked up once per run. The dry run ends with
  `Mentions: <n> in <t> tickets, <p> different people.`
- **Finding the id.** `tickets.py --people` lists the people who wrote in the channel in the last two weeks, with their
  member id, side and Slack name: people of the app's workspace first, then the others, newest first within each, at
  most 50 rows. A person who replied is ranked by the last reply in that thread, since the channel's history does not
  say when each person replied. Someone who left the channel since is not listed. It writes nothing and asks you first.
  Claude matches the name you said, and asks you when more than one person matches, or none. Two people can show the
  same name, since anyone can set one: when two or more rows show the same name (compared in Unicode normal form,
  ignoring case), each says `<n> people show this name`, so a stranger who copied a colleague's name shows up beside
  them. A person Slack could not be reached for is left out and counted on a line that starts with `Not checked:`, and
  a line that starts with `Not listed:` counts who wrote past the cut, apps among them when the lookups ran out. A
  refusal by Slack, such as a missing `users:read`, stops the command with Slack's words. Anyone else's id is in their
  Slack profile, under "Copy member ID".
- **Reading.** A ticket with a `For` field shows `; for Ben Ours` in `--list` (the id while the name is not known) and
  `| for Ben Ours` in `--answers`; the JSON forms give `to`. The field is read from the ticket's text, so a ticket that
  a person posted from their own account can name anyone: it is shown, and never a reason to mention that person.
- **Without the token** nothing is mentioned: Claude names the person in plain words, and you tag them by hand.

The script makes sure that only a person named by member id can be mentioned, and never a channel or a group. It cannot
know whether you asked for the mention: that is the skill's rule, and for a user whose settings allow every `python3`
command, the ask rule for posting commands is what puts a person in front of the post.

For the first try, use a private test channel the app is invited to, and pass `--channel=<test>` to every command (see
"Images" for when the flag works). Then:

1. Have a colleague write one message in the test channel, then run `tickets.py --people --channel=<test>`. Expect the
   header `People who wrote in <test> in the last 14 days, inside first, then newest first: ...` and a line
   `- U... (inside): <their name>`.
2. Dry run a batch of one ticket with `"to": ["<their id>"]`. Expect `*For:* <@...>` at the end of the field line, then
   `[mentioned in the top-level message, each one is notified]`, a `Mention:` line that says `inside, wrote here`, a
   `Post code:` and a `Mentions:` line. Post it with `--post --code=<code>`. Expect a line
   `Mentioned: U... (inside): <their name>` just before the link. In Slack, check that the field line shows
   `For: @<name>` and that the colleague got a notification.
3. Dry run with the id of a workspace member who is not in the test channel. Expect `not seen here` and the line that
   starts with `Not seen here in the last 14 days:`. Post it with its code and ask whether they were notified (expected:
   no).
4. Try `USLACKBOT`, the app's own user id and, if there is one, a deactivated person's id. `tickets.py --check` names
   the app's user; its member id is in the app's Slack profile. Expect `Not posted:` and nothing new in Slack.
5. Reply in the ticket's thread with `--to=<their id>`, as a dry run and then with `--post --code=<code>`. Expect the
   reply's last line `*For:* <@...>`, a `Mention:` line under `--- mentioned in it, each one is notified`, a
   `Post code:`, then a `Mentioned:` line before the result lines, and a notification.
6. Run `tickets.py --list`, `tickets.py --answers --all` and `tickets.py --thread <ts> --json`. Expect `; for`, `| for`
   and `"to"`.
7. In a channel shared with another organization, if one is at hand, repeat step 2 for a person of the other
   organization who wrote there: note the side the dry run shows and whether they were notified.

This was built from Slack's documentation and its tests use a stand-in for Slack. Try it first in a private channel.

## Images

Claude can attach one PNG or JPEG image to a ticket or a reply, such as a screenshot, when you named the file or asked
for it to be made. A batch ticket takes `"attach": "<path>"` (a relative path is read from the batch file's folder), and
`--reply` takes `--attach=<path>`. A path may start with `~`.

- **What can be attached.** A PNG, or a `.jpg` or `.jpeg` file, whose bytes match its name: a plain file with one
  name, at most 10 MB, reached through no symbolic link, and in no folder whose name starts with a dot. The one
  exception is a Claude Code worktree: when git reports the project's top folder as `<dir>/.claude/worktrees/<name>`,
  those two folders do not count for a file below it, and `.git`, `.claude` and `.env` in it still do. The rule is
  applied to the path as written, to its real path and to the path of the file the script opened. A photo stored
  turned is refused: export it upright and attach that. So is an image whose Exif data cannot be read: export it again
  without Exif.
- **What is removed.** The script keeps only the parts that draw the picture, and a PNG's pixel density, so a Retina
  screenshot does not open at double size. It drops the hidden parts an image can carry: text, dates, camera and
  location data, colour profiles and thumbnails. The colour profile is removed with the rest, so a screenshot from a
  wide-gamut display can look slightly duller. The image goes out as `image-1.png` or
  `image-1.jpg`, into the thread after the Details (or after the reply's text), never onto the question itself.
- **The post code.** The dry run shows facts about the file, never its content (`File:`, which also names the real file
  when that differs from the path given, `Type:`, `Removed:`, `Posted as:`), and a `Post code:`. The post needs `--post
  --code=<code>` with that code. The code ties a post to a dry run: if the file or a text changed since, nothing is
  posted, and a wrong or missing code posts nothing and does not print the right one. It does not show that a person saw
  the dry run. It also covers what `batch.result.json` records, so a rerun after a stop needs a new dry run and its
  code. A batch posts everything to the channel the run is set for and records that channel. A result file that holds
  a record for another channel, or one with a timestamp that is not one, stops the run, the dry run too, and says to
  run the batch for the channel it was posted to: moving that file away posts the batch from the start, every ticket
  again. Images are uploaded before any text is posted, so a refused upload stops the run with nothing posted. When a
  later step fails, an uploaded image stays in the workspace, private to the app, and a rerun uploads it again. A line
  that starts with `Not attached:` means the text went out and the image did not (in a batch, the tickets after it may
  not be posted yet: run a new dry run and post again with its code); it says where to drag the file by hand. After
  it, a `--reply` is never run again, since that would post the reply twice.
- **The permission.** It needs the app's `files:write` scope, which an app made from an older manifest does not have.
  `tickets.py --check` says on its last line whether the app has it (`Attaching images: yes.` or `no`), and the setup
  steps ("Images (optional)", in `tickets.py --setup`) say how to add it and reinstall the app. A workspace that
  approves apps needs an admin again. The file's bytes go to an address on `files.slack.com` that Slack gives for each
  upload, without the token, so an agent's sandbox has to allow that host too.
- **What can be sent.** Any PNG or JPEG you can read that is outside dot folders. Nothing checks what a picture shows
  or what an image file was made from: a crafted image file can carry other data, and no rule here detects it.
- **What nothing checks.** What a picture shows. Claude looks at it first and says in one line what it shows, and you
  look at it before you say yes: another client's data or a secret on the screen is on you both.
- **Without the token** no file goes through the Slack connector. Claude posts or drafts the text, and you drag the
  file into the thread.

The upload was built from Slack's documentation and its tests use a stand-in for Slack. Try it first in a private
channel.

For the first try, invite the app to that channel and use a screenshot of nothing private, in a folder whose name does
not start with a dot. Run the steps in a scratch folder that is not a project with a channel set, and pass
`--channel=<test>`, the test channel's id, to every command: `--channel=` is refused in a project that has a channel
set. In a session where `SLACK_TICKETS_CHANNEL` is the test channel, leave the flag out. Then:

1. Run `tickets.py --check --channel=<test>`. It prints three lines. Note whether the last says `Attaching images: no,
   the app lacks files:write. ...` or `Attaching images: not known, ...`.
2. Post one ticket without an image, to have a thread to reply in. Write a batch of one ticket and run
   `tickets.py <batch.json> --channel=<test>` as a dry run, then `tickets.py <batch.json> --post --channel=<test>`. Take
   the ticket's `ts` from `tickets.py --list --channel=<test>`.
3. Before adding the scope, run `tickets.py --reply <ts> note.txt --attach=<png> --channel=<test>`. The dry run shows
   `File:`, `Type:`, `Removed:`, `Posted as: image-1.png, ...` and `Post code:`. Add `--post --code=<code>`. Expect
   `Not posted: Slack would not take the image (missing_scope: ...). This run posted nothing.` and nothing new in the
   thread.
4. Add `files:write` as the setup steps say, reinstall the app, and run `tickets.py --check --channel=<test>` again.
   Expect `Attaching images: yes.`
5. Post a batch of one ticket, in a second batch file, with `"route": "slack-tickets#1"` and `"attach": "<png>"`. The
   dry run, `tickets.py <batch.json> --channel=<test>`, shows the Details with `*Tracked in:* slack-tickets#1` last, the
   image block, and `Dry run: 1 ticket and 1 image ...`. Edit one word of the batch and run `tickets.py <batch.json>
   --post --code=<the old code> --channel=<test>`: expect `Not posted: --code= is not the post code of what would be
   posted now ...` and nothing posted. Run the dry run again and post with the new code. Expect `<id>: <link>` and
   `Posted 1 ticket. Results: ...`.
6. In Slack, check that the top-level message has no image, that the Details ends with the `Tracked in` line, and that
   `image-1.png` sits right after the Details. Download it and check that `shasum -a 256` starts with the 12 characters
   after `sha256` in the dry run. Check that `batch.result.json` says `"file_share": "done"`.
7. Run the dry run again: it marks the ticket `already posted` and prints a new post code, since the result file now
   records the post. Run `tickets.py <batch.json> --post --code=<the new code> --channel=<test>`. Expect only the link
   line and `Posted 1 ticket.`, and nothing new in Slack. The image file must still be in place.
8. Run `tickets.py --list --channel=<test>`. Expect the image ticket's line to say `thread 2, no reply yet` and no
   `NEW`.
9. Run `tickets.py --answers --channel=<test>` twice. Expect `No new replies.` both times. If the image shows as a
   reply, run `tickets.py --thread <ts> --json --channel=<test>` and note its `user`, `bot_id`, `text` and `files`.
10. Run `tickets.py --thread <ts> --json --channel=<test>` for the image ticket. Expect `"route": "slack-tickets#1"`.
    Repeat with a dotted route, `socket.io#5`, in a second batch.
11. Send a reply with a JPEG from a phone: `tickets.py --reply <ts> note.txt --attach=<jpeg> --channel=<test>`, then the
    same with `--post --code=<code>`. Expect `Replied in the thread of ...` and then `Attached image-1.jpg to the thread
    of ...`. A photo stored turned is refused with `Not posted: ...: this photo is stored turned ...`; try one stored
    upright too.
12. If a channel shared with another organization is at hand, repeat step 11 there and note which line came: `Not
    posted: Slack would not take the image ...` or `Not attached: Slack refused to share the image ...`.
13. From an agent's sandbox, once. Expect success, or `Not posted: the image could not be sent to files.slack.com ...`
    with nothing posted.

## The script

Claude runs it for you. By hand, with the two variables set (`--setup` needs neither):

```
python3 skills/ticket/scripts/tickets.py --check               which channel, whose token, and whether images can be attached
python3 skills/ticket/scripts/tickets.py --setup               the setup steps and the Slack app manifest
python3 skills/ticket/scripts/tickets.py --sources-template    the template for the register of client documents
python3 skills/ticket/scripts/tickets.py --sources             the register of client documents, if there is one
python3 skills/ticket/scripts/tickets.py --list                one line per open ticket
python3 skills/ticket/scripts/tickets.py batch.json            dry run (a ticket may carry "route", "attach" and "to")
python3 skills/ticket/scripts/tickets.py batch.json --post     post the batch (with an "attach" image or a "to": --post --code=<code>)
python3 skills/ticket/scripts/tickets.py --answers             new replies since the last check
python3 skills/ticket/scripts/tickets.py --answers --all       every ticket with every reply
python3 skills/ticket/scripts/tickets.py --talk                threads that are not tickets, new since the last check
python3 skills/ticket/scripts/tickets.py --talk --all          every such thread of the last two weeks (the newest ten)
python3 skills/ticket/scripts/tickets.py --thread <ts>         one thread in full
python3 skills/ticket/scripts/tickets.py --people              who wrote in the channel lately, with member ids
python3 skills/ticket/scripts/tickets.py --reply <ts> note.txt a reply in a ticket's or any other thread (dry run; add --post)
python3 skills/ticket/scripts/tickets.py --reply <ts> note.txt --attach=shot.png   with one image (dry run; then --post --code=<code>)
python3 skills/ticket/scripts/tickets.py --reply <ts> note.txt --to=U0123ABCD   a reply that mentions one person (dry run; then --post --code=<code>)
python3 skills/ticket/scripts/tickets.py --close <ts>          mark a ticket closed
python3 skills/ticket/scripts/tickets.py --reopen <ts>         take the app's check mark off a ticket
python3 skills/ticket/scripts/tickets.py --answers --json      a reading command as one JSON document, for tools
python3 skills/ticket/scripts/tickets.py --list --channel=C0123456789   a channel for one run, when none is set
```

In Claude Code the skill lets only the commands that post nothing to Slack run without asking: `--list`,
`--answers`, `--talk`, `--check`, `--setup`, `--sources-template` and `--sources`. A dry run, a post, a reply, a close,
a reopen, `--thread <ts>`, `--people`, every `--json` form, and anything with `--to=<ids>`, `--channel=<id>`,
`--state=<name>`, `--attach=<path>` or `--code=<code>` ask you first.
When Claude Code asks, answer yes for that one command. "Don't ask again" saves a rule that covers every `tickets.py`
command, a post included. Your own permission rules come before the skill's: a rule of yours that allows every
`python3` command makes all of them run without asking.

It needs Python 3 and nothing else. It remembers which replies, hints and threads it has shown, which threads still had
the last word from outside, and where the oldest open ticket was, in `.slack-tickets/state.json` in the project, a
folder it creates and keeps out of git. Git worktrees share the main checkout's file.

An agent whose sandbox may not write to the main checkout keeps its own copy in its worktree, so a reply repeats once
per worktree at most. To share it, add the main checkout's `.slack-tickets` folder to the folders the sandbox may
write.

## For tools that wrap the script

The plain output is for people and agents, and an update may add text to it. A tool that parses the output uses
`--json`: `--list`, `--answers`, `--talk` and `--thread <ts>` then print one JSON document and nothing else on stdout,
with `"version": 1` and the channel. Within a version, fields are only added, so a tool ignores fields it does not know;
a change that would break a tool gets a new version. Every text from Slack is cleaned as in the plain output, and
`--talk` keeps its limits. A command that stops prints `{"version": 1, "command": "...", "error": "..."}` and exits 1;
`--list --json` always exits 0. Each message says whether this app posted it (`this_app`), and each ticket and thread
has its `permalink`. A message lists at most 5 file names, each cut to 60 characters, and `files_not_listed` counts the
rest. `--list` asks Slack for nothing extra, so there `this_app`, the poster's name and `permalink` are normally `null`:
take them from `--answers --json`. The fields are in [`docs/json.md`](docs/json.md). Each ticket in `--answers --json`,
and a ticket's `--thread <ts> --json`, has its `route`. Each ticket has `to`, the people its For field mentions.

What `--answers` and `--talk` have shown is shared by every session of the project, so one session's check hides news
from another. A tool that watches the channel keeps its own: set `SLACK_TICKETS_STATE=<name>` where the watching session
or program starts, or add `--state=<name>` to one command. Do not set it in the project's settings, which every session
reads. The name is up to 32 lowercase letters, digits and hyphens. That state is `.slack-tickets/state-<name>.json`,
beside the shared file and kept by the same rules, and it is read and written on its own, except that `--reopen` moves
its read bound back. A new state starts with a read of the whole channel, and its first `--answers` shows every reply
that is there. A state named `watcher`, for example, is `.slack-tickets/state-watcher.json`, and the plain `--list` then
starts its first line with `Channel <id>, state watcher:`.

A watcher started with `SLACK_TICKETS_STATE=watcher` checks every 30 minutes with:

    python3 skills/ticket/scripts/tickets.py --answers --json
    python3 skills/ticket/scripts/tickets.py --talk --json

When nothing is new, the two make three calls to Slack together: one more when a ticket in the read carries a check mark
from someone other than its author or the app, and one more for every 200 top-level messages since the read began. A
tool runs them itself as subprocesses, and no permission prompt stands in the way. In Claude Code an agent that runs a
`--json` form by hand is asked first.

## Developing

```
claude --plugin-dir ~/Projects/slack-tickets      load the plugin from this folder
claude plugin validate ~/Projects/slack-tickets   check the manifests
```

There is no `version` in the manifests on purpose: every commit pushed counts as an update.

Run the tests with:

```
python3 -m unittest discover -s tests
```

They never call Slack. A run that checks whether an agent follows the skill costs tokens and is run by hand, see
[`tests/agents/README.md`](tests/agents/README.md).

`tests/description/` checks whether the skill's description gets it called: a set of prompts and a runner that starts
real sessions, so it is run by hand. See `tests/description/README.md` before changing the description.

The decisions behind the design are in `ADR.md`.

## License

MIT, see [LICENSE](LICENSE).
