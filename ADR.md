# Architecture decisions

Decisions that are hard to reverse are recorded one per file in `docs/adr/`, and this file is the index. A decision is
never rewritten: a later one supersedes it.

| ADR | Date | Status | Decision |
| --- | --- | --- | --- |
| [ADR-0001](docs/adr/0001-state-in-the-project.md) | 2026-11-26 | accepted | The script keeps what it has shown in the project |
| [ADR-0002](docs/adr/0002-only-exact-read-commands-run-unasked.md) | 2026-11-26 | accepted | Only exact commands that read run without asking |
| [ADR-0003](docs/adr/0003-conversation-through-the-script-as-the-app.md) | 2026-11-27 | accepted | Conversation goes through the script, as the app |
| [ADR-0004](docs/adr/0004-json-contract-and-named-state.md) | 2026-12-03 | accepted | Tools read JSON, and keep a state of their own |
