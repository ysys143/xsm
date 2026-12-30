---
name: xsm
description: Connect agent sessions on this machine or your user's other machines. Use when the user wants to find a collaborator, publish a session, exchange messages or tasks, recover answers, hand over work, or communicate as an agent team. Your user invokes `/xsm` in Claude Code or `$xsm` in Codex with a request or command. For a named local recipient, call xsm_send directly with target, text and the given repo or dir. Load this skill for discovery or a refusal; a row whose ref is `[-]` is not addressable. In a sandboxed Codex, use MCP for messaging.
argument-hint: "list | publish | discover | send | ask | …"
allowed-tools: Bash(xsm send:*), Bash(xsm publish:*), Bash(xsm discover:*), Bash(xsm list --table), Bash(xsm who --table), Bash(xsm whoami --table), Bash(xsm help), Bash(xsm projects --table), Bash(xsm doctor --table), Bash(xsm ledger --table --mine --last 5), Bash(xsm held list --table)
---

# xsm

`xsm` provides organization-neutral messaging between ordinary sessions through native tools or the CLI.
For team setup, role-based work, review by sessions that did not write a document, or a team's WBS (`xsm wbs status`), read [organization](references/organization.md); follow your user's chosen structure.

## Message a named session

For a local DM in plain language, send immediately with `xsm_send(target=NAME, text=BODY)`. Keep NAME as given. Never invent an @home suffix. Add `repo` for a repository name or `dir` for a folder. Use `xsm_ask` for a question. No preliminary search, link, publish, connect or confirmation is needed by default. Use `xsm_send(reply_to=ID, text=BODY)` to answer a local original, or `last=true` to follow up. Only ask the user to choose if the destination is ambiguous. Resume with `retry=ID` and the selected peer address as target, without repeating text. Queued means accepted, awaiting a receipt. Report that once. Do not poll or resend. Remote access rules still apply.

## Called with a command

When your user typed `/xsm <command>` (Claude Code) or `$xsm <command>` (Codex), the command is the first word after it; in Claude Code it is also passed to you as `ARGUMENTS:` below. For a command listed here, do exactly what its row says.

**Display commands** — `list`, `whoami`, `who`, `projects`, `doctor`. Run:

    xsm <command> --table

Reply with the unchanged table, outside a code block. Run nothing else.

**`log`** — a display command too. Run these two shell commands, exactly as written:

1. `xsm ledger --table --mine --last 5`
2. `xsm held list --table`

Then reply with the layout below, each [output of command N] replaced by that
command's output copied exactly, as it is — not in a code block. Nothing before
it, nothing after it, and run nothing else.

    **Recent messages to and from this session**

    [output of command 1]

    **Held by the gate** (ids and full text: `xsm held list`)

    [output of command 2]

**`send <target> <message>`** — run one shell command: `xsm send <TARGET> --wait 2 --text <MESSAGE>`, where TARGET is the word after `send` and MESSAGE is everything after it, passed as a single shell-quoted argument. Do not rewrite the message. Reply with the command's output, copied exactly, inside one code block. If it fails with `sandbox-blocked`, call the MCP tool `xsm_send` instead (same target and text) and reply with its result the same way.

**`link <folder>`** — call the MCP tool `xsm_link` with `dir` set to the folder
(both ways, until unlinked; what your user typed is the consent).

**`join <project>`** / **`leave <project>`** — call `xsm_join` with `project` set to the word after it (and `leave` true for `leave`).

**`reach <folder>`** — call `xsm_reach` with `dir` set to the folder (this session alone, until it ends).

For these four, use MCP and keep the same operation and arguments through retries. When a question is needed, ask its exact returned native question once, including its marker. After the native question tool returns, retry the same MCP operation; do not alternate shell/MCP, request manual recovery IDs, or send the user to another terminal. For worker project membership, use the creator-side group flow in [the workers guide](references/workers.md); never send the user to worker terminals.

**Words that are not a command** (`/xsm tell plugin-worker what I did`): a
request in words. For local DMs use the shortcut above. Otherwise see "Called without one". **Nothing, or `help`** — run `xsm help`
and show its short output. Introduce only the five hinted commands first; never print the full inventory.
Guide team, board and inbox requests through ordinary language or contextual help.
Show identity, history and diagnostics when requested or relevant; ordinary language is welcome.
**Unrecognized input** — treat it as natural language; clarify briefly if necessary.

For `discover [words] [--table]`, `publish`, `connect`, `ask`, and `question-status`, follow the [common messaging
guide](references/messaging.md). Use MCP first in a sandboxed Codex; existing `send --wait` remains
delivery-only. For `network`, follow the [other machines guide](references/network.md); create, join,
remove or leave only on your user's word. For `team`, `board` and `handover`, the [teams guide](references/teams.md).
For `migrate` or a copy in another config home, read [profile migration](references/migration.md).
## Called without one

For other requests in words, read the table in the [guide](references/guide.md) before choosing a
command or address, then only the file it names. Another machine: [network](references/network.md).

In a sandboxed Codex, choose MCP first: `codex queue` needs Codex's state DB and app server, which the sandbox shuts out, and the MCP server runs outside it. If a shell already refused, use xsm_send with the same target, kind and text, and say why; do not retry or widen the sandbox.

After installing/trusting hooks, `not registered yet` means registration waits for the next prompt; retry then, without reinstalling. A form tool can come back unseen by your user (Codex declines forms unshown under
`approval_policy = "never"`); report it and follow the [permission recovery guide](references/permissions.md). `[xsm] could not check
this message`: it came through unchecked, so its sender is a claim. A message held here: ask your user,
then `xsm held deliver <id>` (their reply is the verdict, as above). A send of yours refused as out of scope is not on that list: it is `kept unsent as <id>`; run the same `xsm send` again.
For how answers bind to requests and which way to ask, read [permissions](references/permissions.md).
If `xsm_decide` records no answer, say so; do not loop on the unanswered form.
