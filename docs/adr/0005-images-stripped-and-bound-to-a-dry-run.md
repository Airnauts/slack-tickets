# ADR-0005 — A local file goes out only as a stripped image named in the conversation and bound to its dry run

Date: 2026-12-04
Status: accepted

## Context

A ticket needed a screenshot, and the agent had to go around the script to post it. Until then the skill sent only text
the user had read in a dry run. A file is different: its bytes can carry what nobody sees, such as a user name, a
machine's name, a place or a document's history, and the channel includes people from the client's organization.

## Decision

The script attaches one image per ticket or reply, and only a PNG or a JPEG whose first bytes and name agree, of at most
10 MB, a plain file with one name, read once, through no symbolic link and by no path with a part that starts with a dot
(inside the project only the parts below its top folder count, so a file in a Claude Code worktree is fine). It keeps
only the parts that draw the picture, by an allow-list, and sends the result as image-1.png or image-1.jpg. A JPEG stored
turned is refused, since without its Exif it would show sideways. The dry run shows facts about the file, never its
content, and a post code: a hash over every text and the exact bytes that will be sent. A post that carries an image
needs that code, so it sends what the dry run showed or nothing. The image is uploaded, still private, before any text
is posted, so a missing permission stops the run with nothing posted. It is shared into the thread last, and a batch
records that step before it is made, so it is never made twice. The bytes go only to an https address on slack.com that
Slack gave for that file, with no token and no redirect followed. The skill attaches an image only when the user named
the file or asked in the conversation for it to be made, and has the agent and the user look at it first.

## Consequences

Not PDFs or other files: a document can hold pages, layers, attachments, scripts and history that no short check can
show or remove, so a dry run could not say what it sends. An image's hidden parts can be listed and removed with the
standard library. What a picture shows cannot be checked by a script, which is why the agent and the user look at it.

It costs a new permission, files:write, which every existing app has to add and be reinstalled for, with an admin where
the workspace approves apps. It also costs a second host: the bytes go to an upload address Slack gives for each file,
on files.slack.com, without the token. An agent's sandbox has to allow it.

The code binds a post to a dry run, not to a user's look: an agent could run a dry run nobody saw. The user's go for
what was shown stays the gate, and with a broad allow rule it is the only one, as ADR-0002 says.

Removing the colour profile can shift colours slightly. When the text went out and the image did not, the script says
so and where to drag the file by hand, and a reply is never run again.
