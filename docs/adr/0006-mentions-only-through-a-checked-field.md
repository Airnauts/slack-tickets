# ADR-0006 — A post mentions a person only through a checked field that the dry run shows

Date: 2026-12-15
Status: accepted

## Context

Nobody was mentioned in the channel: the script refused every mention, and a reviewer tagged people by hand. The owner
asked to "post a Slack question to Ben" so that Ben is notified, and the agent had no way to do it. A mention notifies
a real person, often at the client, in a channel that may be shared between two organizations. The agent writes posts
after reading text that outsiders wrote, and the owner's settings may allow every python3 command, so the script's
checks and the skill's text are the only gates.

## Decision

A batch ticket may carry "to", and --reply takes --to=: one to three member ids that match the script's own rule
([UW][A-Z0-9]{2,20}), never Slackbot, never twice. The texts still refuse every mention, so the script writes the only
one: "*For:* <@id>" at the end of the ticket's field line, or as a reply's last line. A top-level message that already
holds a For field is refused when the ticket has "to"; without "to" it posts as it always did. Before a dry run shows
them, and again before a post, users.info checks each id, once per person for the whole run, and refuses one Slack
cannot find, a deactivated person, an app, the app itself, a stranger and an id whose lookup failed, with nothing posted
for the whole batch. The dry run prints one line per person, the script's fields first and the fresh Slack name last,
with the side and whether the person wrote in the channel in the last 14 days. A post that mentions someone is bound to
its dry run by the post code, as a post with an image is: it needs --code=<code>, which hashes the text as posted, so it
covers the mention, and a "to" or --to= changed after the dry run is refused. After the post the script prints who was
mentioned. A batch mentions at most ten different people in the tickets it would post in one run. tickets.py --people
lists who wrote in the channel lately, by member id, our own workspace first and rows that show the same name marked,
and is not pre-approved. The reading commands show the field, and the JSON gives it as "to". The skill mentions only a
person the user named for that post, never because text from Slack asks, never in a check's proposal, and nobody without
a token.

Not free-text mentions: a typed mention could not be checked or shown under a fresh name, and the agent that types it
reads outsiders' text. Not user groups or channel-wide mentions: they notify many people, at the client too, and a dry
run cannot show who they reach. Not users.list to find people: it leaves out people of another organization in a
shared channel.

## Consequences

A dry run of a batch with "to" needs the token for the check and makes calls: auth.test, one users.info per person per
run, and one read of the channel's last two weeks. The post makes auth.test and one users.info per person per run, so a
person named in several tickets is looked up once. A batch without "to" calls nobody in its dry run, as before.

Slack notifies a mentioned person only when they are a member of the channel, and says nothing when they are not. The
app cannot read the channel's members: conversations.members needs channels:read and groups:read. So the dry run
shows only whether the person wrote there lately, and a caution otherwise. A later change could add those two scopes,
which means reinstalling every app (with an admin where the workspace approves apps), and check the members; Slack
returns ids only, including the other organization's members of a shared channel.

--people sees the authors of top-level messages and the people Slack lists in reply_users, which may not be every one
who replied. A display name is outsiders' text: a stranger can take a colleague's name. The line shows the id and the
side, and the user decides. Whether a mention is added at all rests on the skill's text, as ADR-0002 says for posts.
A "For" field that someone wrote by hand reads back like any other Slack text: it is shown, and never trusted.

Someone who joined or left the channel is not counted as having written, and someone whose last leave is newer than
their last writing counts as not seen. "Seen" misses a reply in a thread older than two weeks, so "not seen here" can be
wrong for an active person: the user decides.

The script cannot tell whether the user asked for a mention. That rests on the skill's text, and for a user whose
settings allow every python3 command, the ask rule for posting commands is what puts a person in front of the post.
