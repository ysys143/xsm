# xsm (Cross-Session Messaging)

English | [한국어](README_ko.md)

> **All you need is a message channel. The rest is done by agents.**

[Interactive demo](https://ysys143.github.io/xsm/) · [Documentation](https://ysys143.github.io/xsm/#guide/start)

xsm lets the Claude Code, Codex, Pi, OpenCode, Hermes, OpenClaw, Devin and Antigravity CLI sessions you run find each other and work together: on one
machine, across config homes and runtimes, and across your machines. An agent finds a peer by what it is
working on, connects to the one you pick, asks it a question and gets the actual answer back, and can tell
you at each step what has and has not happened.

![How XSM connects agent sessions through native runtime paths and explicit communication scopes](docs/assets/xsm-overview.svg)

> **Release status.** 0.7.0 adds experimental Devin and Antigravity CLI (agy) bindings ([notes](https://github.com/ysys143/xsm/releases/tag/v0.7.0)).
> 0.6.2 fixes the defects a TLA+ model check found in handover, held messages and late answers ([notes](https://github.com/ysys143/xsm/releases/tag/v0.6.2)).
> 0.6.0 adds experimental Pi, OpenCode, Hermes and OpenClaw bindings,
> explicit profile migration with 24-hour forwarding, and consistent native permission recovery.
> See the [changelog](CHANGELOG.md#060---2026-11-05),
> [verification record](https://github.com/ysys143/xsm/blob/v0.6.0/deliverables/issue27-implementation-20261105/verification.md)
> and [permission guide](skills/xsm/references/permissions.md). Full parity across runtimes and
> messenger surfaces is not claimed. The earlier collaboration plan's
> [full acceptance criteria](https://github.com/ysys143/xsm/blob/a124b22782d68c1541f6dd5893a57bbe6797b926/docs/plan/collaboration/completion-ledger.md)
> remain incomplete. Open a new session after updating to load the new hooks and MCP server.

## Additional runtimes (experimental)

Release 0.6.0 includes basic Pi, OpenCode, Hermes and OpenClaw support through native bindings and a
shared host protocol. Sessions can use XSM messaging, inbox/ACK and collaboration tools. Wake-up,
questions and gateway behavior depend on the runtime and its configuration.

Release 0.7.0 adds Devin and Antigravity CLI (agy). They reach xsm
through an MCP bridge and command hooks, because neither has an extension API; the bridge is required.
They do not wake an idle session (a message waits for the next prompt) and offer no question UI.

| Runtime | Tested baseline | Integration and setup |
|---|---|---|
| Pi | 1.4.0 | [Native extension](docs/protocol/pi.md) |
| OpenCode | 1.19.5 | [Server plugin and TUI companion](docs/protocol/opencode.md) |
| Hermes | 0.22.5 | [Plugin; pull inbox by default](docs/protocol/hermes.md) |
| OpenClaw | 2026.10.9 | [Plugin; optional native wake](docs/protocol/openclaw.md) |
| Devin (0.7.0) | 3000.15.14 | [MCP bridge and hooks; owned workers over ACP](docs/protocol/devin.md) |
| Antigravity CLI, `agy` (0.7.0) | 1.5.25 | [Plugin with MCP bridge and hooks; owned workers over ACP](docs/protocol/agy.md) |

From this checkout, install into the native profile you choose:

```sh
bin/xsm protocol install pi --home <pi-agent-dir>
bin/xsm protocol install opencode --home <opencode-config-dir>
bin/xsm protocol install hermes --home <hermes-home>
bin/xsm protocol install openclaw --home <openclaw-state-dir>
bin/xsm protocol install devin --home <devin-config-dir>      # e.g. ~/.config/devin; add --allow-tools
bin/xsm protocol install agy --home <agy-config-root>        # e.g. ~/.gemini/config; add --allow-tools
```

Devin and agy get an xsm command with the binding (`/xsm` in Devin, `/xsm:xsm` in agy); it is on main, not in 0.7.0.

Restart/reload that runtime afterward. See its setup guide for activation and optional capabilities.
These bindings are experimental in 0.6.0, and Devin and agy are experimental in 0.7.0. Full feature parity
across runtimes and messenger platforms is not claimed. Without `--allow-tools`, Devin and agy ask before every
xsm tool call, and a wait longer than the two-minute claim lease can lose an acknowledgement.

## Continuing in another config home

If you copy a native conversation to another profile, both copies keep separate
xsm identities. In the new copy, ask the agent to run `xsm migrate ref:<old-ref>`
and confirm the scoped transfer. This retires the original, preserves pending
messages and team/worker connections, and forwards old addresses for 24 hours
from commit. `xsm migrate` then shows catch-up history and unresolved outcomes.
Pending human permissions need fresh answers; expiry never reactivates the old
copy. Update both sides to 0.6.0 or later. See the
[migration guide](skills/xsm/references/migration.md); ordinary `handover` is
for passing work to a different conversation.

## Philosophy

Multi-agent tools such as Orca, herdr and OpenRig make coordination their product: a dispatcher, a task
graph, a team defined in YAML, terminals the tool owns. xsm gives the sessions you already run a way to
reach each other. Agents read and write plain language; they split the work, hand it off, review each
other and report back. Who does what is decided in conversation. You specify roles, relationships and
decision rules in natural language and adapt the organization to the work.

A **DM** addresses one or more sessions and asks someone to act or answer. A **team** is a list of sessions
working together, with an optional lead. Its **board** holds the decisions, ownership and progress that
apply to the whole team (a team that adopts a WBS keeps ownership and progress in its `wbs.json` instead). These communication paths also work across machines through the opt-in P2P
network.

What xsm does not have:

- no prescribed orchestrator or task graph: a team groups members; it does not schedule their work
- no runtime of its own and no wrapper around your agent CLI: you start your sessions as you always do
- no shared local daemon: Claude/Codex use hooks, files and one-shot commands; additional native bindings
  keep a stdio helper for the lifetime of their host. The optional P2P network service runs after you
  create or join a network and stops with `xsm network stop`

Because the work is left to the agents, communication itself has to be dependable. That is where xsm puts
its effort:

- **A message wakes the session.** A message is a DM, addressed to the session the sender names. It goes in
  through each runtime's own path (the Claude inbox socket, `codex queue`), not by typing into a terminal, so an
  idle session picks it up, and the message arrives marked with its sender instead of looking like something
  you typed. A message that should not interrupt can wait for the session's next natural turn instead
  (`--wake never`). Additional runtimes follow the capabilities and setup listed above.
- **The sender knows what happened.** Stored, handed to the runtime, acknowledged after reading, and actually
  answered are four separate facts, and each result says which ones hold. A lost response is recovered by its
  request ID, never resent under a new one, and a task counts as done only when the peer says so.
- **Local DMs work immediately.** Send across repositories with `xsm send reviewer --repo api --text 'Ready'`
  or specify `--dir ~/src/api`. Use `xsm reply ID --text 'Done'`, `xsm send --last --text 'More'` or
  `xsm send --retry ID` to recover a local send. A queued message is already accepted.
- **Project boundaries** still govern team membership and worker launches. Remote permissions are unchanged.

## Recommended use: long-running parallel development

For large, long-running parallel development, we **strongly recommend a capable lead with horizontal workers**.
The lead maintains goals, the plan and progress, and integrates results. Workers execute their assigned
scope autonomously and collaborate directly.
We call this way of working, with the plan kept outside any one conversation, reviewers given the decisions
but not the author's verdict, and seats handed over to fresh sessions, the **Elephant-Crow Model**
([organization guide](skills/xsm/references/organization.md)).

![Recommended XSM organization: independent work teams with horizontal workers, whose leads also share a coordination team](docs/assets/xsm-organization.svg)

| Role | Recommended model tier | Responsibility |
|---|---|---|
| Lead | fable/astra | Maintain the plan, assign and track work, coordinate decisions, integrate results and report to you |
| Primary worker | opus/sol | Implementation, analysis, verification and integration of collaborators' results |
| Supporting worker | haiku max/luna max | Bounded research, checks and repetitive work |

Primary and supporting workers are work roles and may all be created at the same depth. A primary
worker can request help directly from a supporting worker; the lead coordinates changes in ownership,
priorities or shared assumptions. Use harness subagents for one-off tasks and persistent workers for
ongoing context and repeated collaboration. Prefer shallow creation over deep recursive delegation.
These model tiers are recommendations; select actual models and reasoning settings in the runtime.

Split larger work into independent teams. Their leads can each belong to their work team and a separate
coordination team. Its multi-recipient DMs and board form a channel for common interfaces, dependencies
and integration dates. Each lead reflects agreements in its work team's plan. Leads may deliberate as
peers; overlapping membership adds no creation depth.

Specify the organization in ordinary language, for example:

> Lead this development effort and maintain the plan and progress. Keep primary and supporting workers
> at the same depth; tell each its role, scope, reporting destination and collaborators. Keep current
> decisions and progress on the team board. Coordinate dependencies and integration dates with other
> work teams through a separate team shared by their leads.

XSM also supports peer councils, mutual review and other organizations. Follow the structure you choose.
See [Organization and recommended development operations](docs/xsm/ORGANIZATION.md) (Korean) for roles
and example instructions, and [Working as a team](#9-working-as-a-team) for team and board usage.

## TL;DR

Give this prompt to your coding agent (Claude Code or Codex), and it installs xsm on both runtimes and
checks the result:

```
Install xsm from https://github.com/ysys143/xsm on both Claude Code and Codex on this machine.
Then verify it with `xsm doctor` and `xsm selftest`, and tell me anything I still have to do myself,
such as trusting the hooks in Codex or starting a new session.
```

The agent follows this README for both runtimes and reports what it verified. Coding agents often cannot type
slash commands such as `/plugin`; they can use the direct install (`xsm install`) described under Quick start.

Once it is installed, open a new session on either side and talk to it:

```
How do I use this? Show me with a real demo.
Make this session discoverable through xsm.
Find the sessions working on the config change and show me the candidates.
Connect to a1 so we can work together, then ask it to review my diff.
```

The agent reads the skill's guide and runs `xsm` itself, so you do not have to learn the commands first.
To install by hand, read on.

## Quick start

### 1. Install manually

xsm runs on macOS and Linux. It needs Unix sockets, `ps`, `/dev/tty` and tmux, so native Windows is not
supported. Local messaging uses only the Python standard library. The optional P2P network also needs a Rust
toolchain once, to build its engine (see [Working with another machine](#5-working-with-another-machine)).
Installing means making each session run xsm's hooks.

**Claude Code plugin** (recommended). The repository is its own marketplace.

```
/plugin marketplace add ysys143/xsm
/plugin install xsm@xsm
```

The plugin bundles the hooks, the skill, the MCP server and `bin/`. It updates when `version` in
`plugin.json` goes up, and disabling it also disables the hooks.

**Codex plugin** (recommended). The same repository is also a Codex marketplace.

```bash
codex plugin marketplace add ysys143/xsm
codex plugin add xsm@xsm
```

The plugin bundles two hooks, the skill and the MCP server. Codex runs a plugin's hooks only after you trust
them: in the first session, choose "Trust all and continue" under `/hooks`.

<details>
<summary>More on the Codex plugin: PATH, updating, leftovers of an earlier install</summary>

- Codex does not put a plugin's `bin/` on PATH, so every session start links `~/.local/bin/xsm` to the
  plugin. An existing link or file there that does not point to an xsm plugin folder is left alone.
- To update, run `codex plugin marketplace upgrade xsm`, then `codex plugin add xsm@xsm` again.
- If this home was installed earlier with `xsm install --codex-home`, run `xsm install --refresh` once after
  adding the plugin. It removes the hook groups, MCP entry and skill link that install left behind, which
  would otherwise run alongside the plugin's.

</details>

<details>
<summary>Without a plugin: <code>xsm install</code></summary>

```bash
bin/xsm install --claude-home <my-claude-config-dir>          # install directly instead of the plugin
bin/xsm install --claude-home <dir-A> --claude-home <dir-B>   # several homes in one command
bin/xsm install --codex-home <my-codex-home>                  # Codex hooks, skill and MCP
bin/xsm install --refresh                                     # bring every installed home up to date
bin/xsm doctor                                                # install state, stale copies, what is blocked now
```

`--claude-home` takes Claude Code's config directory (`CLAUDE_CONFIG_DIR`) and `--codex-home` takes Codex's
(`CODEX_HOME`). Unless you changed them, these are `~/.claude` and `~/.codex`. There is no default home, so
except with `--refresh` you must name at least one. Repeat `--claude-home` to cover several homes.

A directly installed copy does not follow changes to the repository. When `xsm doctor` reports it as stale,
update it with `xsm install --refresh`. After a plugin update, run `install --refresh` with the new
version's `bin/xsm`.

What a direct install runs from: `xsm install` copies the runtime of this checkout (`xsm/`, `hooks/`,
`skills/`, `bin/`, the plugin manifests) to `~/.xsm/runtime/<id>/` and points everything at that copy: the
Claude hook command (the `hooks/xsm-hook` launcher, which finds a working python itself and turns a script it
cannot open into an error, never a blocked prompt), the MCP server registration (the `hooks/xsm-mcp`
launcher), and `~/.local/bin/xsm`. macOS can deny a session's app the folder a checkout lives in
(`~/Documents`), and a hook that cannot run must not stop a prompt. The copy before the current one stays
until no live session started before it, and is then pruned when the next `xsm install` finishes (not before:
the pruning reads the process table, which a hook has no time for). `xsm doctor`'s `runtime` line names the
copy and says when the checkout has moved on; the agent then runs `<checkout>/bin/xsm install --refresh`.
`--dev` (or `"runtime": "checkout"` in `config.json`) keeps everything pointing at the checkout, for
developing xsm; `--dev` saves that line itself, so a later `install --refresh` or `doctor` keeps it (delete
the line to go back to a copy). A Codex direct install keeps the hook command it has, because Codex's trust
covers its text; a new one names `~/.xsm/runtime/current`, which stays the same across refreshes. Only
`codex plugin add xsm@xsm` moves an existing Codex install off its checkout.

For each Claude home, install also sets `crossSessionInbound` to `"accept"` (Claude Code 2.1.224 and later;
a value the home already has stays), so Claude delivers a message from another of your sessions whatever the
two permission modes are. It allows the messaging commands in `permissions.allow`, by name and by the
runtime's absolute path: `connect`, `ask`, `question-status`, `decision-status`, `discover`, `send`, `inbox`,
`ack`, `files`, `owned`, `list`, `who`, `held`, `ledger`, `status`, `doctor`, `board`, `wbs` and `--version`. It
allows the matching MCP tools too: `xsm_connect`, `xsm_ask`, `xsm_question_status`, `xsm_decision_status`,
`xsm_discover`, `xsm_send`, `xsm_inbox`, `xsm_ack`, `xsm_files`, `xsm_owned`, `xsm_board` and `xsm_wbs`. Auto and
default modes then never stop a message. `publish`, `network`, `spawn` and `doc add` are not on the global
allow list. During a native `/xsm publish` invocation, the skill allows the shell step; xsm still checks
the native user's exact publication instruction. Outside that skill context, publishing retains the
runtime's own permission check.

`xsm uninstall` takes out the hooks, MCP entry, skill link, statusLine and settings entries install added,
and the `~/.local/bin/xsm` link when it points into the runtime copy and no other home keeps xsm. The copies
under `~/.xsm/runtime` stay, and that folder can be deleted once no session runs from it. Uninstalling one
home leaves the other homes and a running network service alone.

Each of these defaults is open and can be closed in `~/.xsm/config.json` or by an environment variable
(which wins): `runtime` (`snapshot` | `checkout`, `XSM_RUNTIME`), `claude_inbound` (`accept` | `leave`,
`XSM_CLAUDE_INBOUND`), `allow_messaging` (`XSM_ALLOW_MESSAGING`), and `human_send_connects`
(`XSM_HUMAN_SEND_CONNECTS`: an out-of-scope `xsm send` a person typed themselves connects the folders it needs
and delivers). `xsm doctor` shows any that is not at its default on one `policy` line.

</details>

<details>
<summary>Cautions: double hooks, PATH, a name clash on Linux</summary>

- If a home (Claude or Codex) has both the plugin and a direct install, its hooks run twice, which is
  dangerous. `xsm install` refuses such a home unless you pass `--force`.
- `xsm install` links the installed runtime's `bin/xsm` at `~/.local/bin/xsm` for you (a link to something else
  is left alone), so make sure `~/.local/bin` is on your PATH. The Claude plugin sets PATH inside sessions,
  and the Codex plugin keeps the link described above.
- A session that started before xsm was installed (or before its plugin was enabled) has not run a hook yet.
  It registers itself the first time it runs an xsm command or tool, and a sender that names it is told it is
  open but unregistered, and how it gets registered.
- A session that was already running when xsm was updated keeps the hooks and MCP server it started with.
  Open a new session to use the new version. In the tested Codex 0.165, a plugin content change also
  requires another review under `/hooks`; `xsm doctor` cannot observe that trust state.
- On Linux, X.Org's session manager is also called `xsm` (package x11-session-utils). If it is installed,
  run `command -v xsm` to check that this one comes first.

</details>

### 2. Try it

There is no separate registration. A session with the hooks installed registers itself at start and at every
prompt. Registration is consent: a session that has never run the hooks shows up in the list only as
`unregistered` and cannot be addressed (ADR-0001, session registry).

The usual way is to ask in words ("find the session reviewing the config change", "ask the other session"):
the agent reads the skill's guide, picks the command and runs `xsm` itself. You can also pass commands to the
`xsm` skill as arguments: `/xsm` in Claude Code, `$xsm` in Codex.

```
/xsm list                            # Claude Code: sessions you can talk to in this project
$xsm list                            # Codex
/xsm who                             # how this session appears to others
/xsm send ref:a1b2c3 please take a look   # everything after the target is the message
```

These examples also work in a terminal as `xsm list`, `xsm who`, `xsm send ...`. With no command or with
`help`, the skill shows a short guide. If you have a personal skill named `xsm`, call the plugin's as `/xsm:xsm list`.

The one-line hint is `list | publish | discover | send | ask | …`.
Ask in ordinary language for teams, boards or your inbox; identity, history and diagnostics are introduced
when relevant. Existing advanced commands remain available through contextual guidance and `xsm --help`.

## Use cases

### 1. Naming and finding sessions

Names belong to the runtime, so there is no `xsm rename`. xsm reads the name from the runtime on every
lookup, and it follows when you rename the session itself.

```bash
# in a Claude Code session
/rename my-reviewer                            # rename the session

# then, from another session
xsm list                                       # sessions you can talk to in this project
xsm list --dir ~/src/other-repo                 # inspect another project's sessions
xsm list --all                                 # every project, including stopped sessions
xsm list clear                                 # remove this project's stopped registrations
xsm who                                        # how this session appears
```

`list` reads the registrations first and probes only the sessions that match the project, runtime and
home you asked for, so stopped sessions that are still registered (they are kept for seven days) do not
slow it down. The probes of one lookup share a three-second budget. If one does not answer, the command
goes on without it and says so in one line on stderr; `xsm doctor` shows which kind. `who` looks only at
its own session once that session is registered. Sending to a registered `ref:`, `claude:` or `codex:`
address checks that one target and does not search for open Codex windows.

### 2. Finding a collaborator by its work

You do not need to know a session's name or address. Ask your agent to find the sessions working on
something, look at what each one is doing, and say which one to work with:

```
Find the sessions on the macmini working on the config change and show me the candidates.
Work with a1.
```

All registered local sessions are discoverable by default. Remote discovery still requires publication
or a verified shared repository. Each candidate shows its machine, runtime, name,
repository, branch, a work summary, its state and how fresh each field is; a value xsm could not read is
shown as unknown, not guessed. Underneath, the agent runs:

```bash
xsm publish                                    # make this conversation discoverable, only on your word
xsm publish --off                              # withdraw it
xsm discover jstack --table                    # repository, name, title or task
xsm discover --machine macmini --work config   # candidates (JSON for the agent), each with a target
xsm connect candidate:<id> --wait 30           # handshake with the one you picked
```

Publishing only makes a session visible; it gives no one the right to message it. Your pick connects the
two conversations, not their folders, and the other candidates stay where they were. The handshake is complete
only when the selected peer itself replies with `outcome=succeeded`. A failed outcome is a decline, and no
reply leaves readiness unconfirmed (`--request-id` resumes the same handshake after a timeout). A resumed
conversation is checked again; a new conversation with the same name inherits nothing.

Typing `/xsm publish` (Claude Code) or `$xsm publish` (Codex) already supplies the publication
instruction; the agent runs it once without another approval question. Likewise, an explicit
`connect TARGET` selects that conversation. A clear instruction such as “tell the session working in
jstack to notify me when it finishes” can select the sole live discovered jstack peer. Several peers
require a choice. None of these selections opens a folder-wide `reach`, `link` or `join`.

The positional discovery query searches repository, session name, title and task. `--work` searches
native title/task metadata specifically. `unknown` means some metadata could not be established;
it does not mean a messaging boundary must be widened.

### 3. Asking and getting the answer back

`ask` sends one question as a DM to the session you name and collects the reply that answers it. By default
it returns a request ID at once and the agent goes on working; the answer can be collected later, even after a
timeout, a cancelled tool call or a restart:

```bash
xsm ask a1 --text "does this migration keep the old rows?"     # returns a request id immediately
xsm ask a1 --text "..." --wait 60                              # or wait for the answer
xsm question-status <id> --wait 60                             # the answer, late and partial ones too
xsm question-status                                            # your own request ids, after a lost response
xsm ack <token>...                                             # after actually reading the answer
```

A delivery receipt is not an answer, and printing an answer is not reading it: after reading, the agent
acknowledges it with `ack` (MCP `xsm_ack`), and until then the original stays recoverable. Only an explicit
`outcome` from the peer marks a task finished.

For “notify me when finished”, the agent sends once and ends its turn or continues other work.
The runtime receives the peer's reply through its native input. No background sleep/poll loop is
needed. `question-status` recovers answers after an interruption or on an explicit status check.
A pending request with an empty replies array still has no recorded answer; JSON formatting does
not change that. `queued` or `sent-unconfirmed` does not establish whether the peer is busy or has
read the message.

In 0.6.0, a pending local question can explain in `reason` that its exact
target session explicitly ended. It stays pending and accepts late replies; that observation is not task
failure or permission to resend. See the [question result contract](docs/protocol/question-results.md).

For a notice or a handed-off task without collecting an answer, `send` works as before:

```bash
xsm send my-reviewer --text "please take a look"                  # a notice
xsm send my-reviewer --text "fix this test" --kind task --wait 15 # hand off work; wait for delivery
xsm send my-reviewer --text "FYI" --wake never                    # store it; the peer reads it at its next turn
xsm send reviewer tester docs --text "main is frozen until 18:00"  # one DM to each; each is told who else got it
xsm ledger                                                        # delivery state
```

By default send waits up to two seconds for a receipt. Use `--wait` to change this.
Confirmed queue acceptance prints `queued` (exit 0, wire status `sent-unconfirmed` with queued evidence).
Uncertain acceptance exits 3. A failed delivery exits 4. The
result line ends with the message ID, which `xsm status <id>` and `--resend <id>` take. `--priority now`
is passed to Claude as immediate delivery instead of the next turn; Codex takes messages between turns only
and refuses `now` explicitly.

### 4. Sending files with a message

```bash
xsm ask a1 --text "review this config" --attachment ./config.yaml
xsm files <storage_id>                         # on the receiving side: what came with the message
xsm files <storage_id> --entry <entry_id>      # one file, as text (--encoding base64 for binary)
```

`--attachment` snapshots the file with the sending CLI's own read permission. MCP takes only content the
agent has actually read, never a path to open. The receiver gets a private copy with a storage ID; the source
file is never touched, and a copy is peer data, not permission to read, run or change anything. If you
retry after an approval or an interruption, reuse the same request ID and its manifest; a changed file needs a
new request. A peer that cannot take files is refused unless you choose `--attachment-fallback inline`
(UTF-8 text copied into the body; there is no automatic downgrade).
Defaults: 1 MiB per file, 4 MiB and 16 files per message, 256 MiB of stored copies, kept 7 days.

### 5. Working with another machine

**Opt-in P2P network.** Machines join with device keys and an invitation; there is no xsm account and no SSH
setup. A public relay is used by default, your own relay can be configured, and a Tailscale address can be
added as one more path for the same protocol.

```bash
xsm network build                                    # once: build the engine into xsm's state folder (needs Rust)
xsm network init my-network --machine-name macbook
xsm network invite                                   # writes a private (0600) invitation file and prints only its path
# carry that file to the other machine over a channel you trust, then there:
xsm network join --ticket-file /path/to/ticket.json --machine-name macmini
xsm network members
xsm network status                                   # requested and actual port, relay, last observed path
```

After that, `discover --machine macmini` lists that machine's published and same-repository sessions, and
`connect`, `ask` and `send` work as they do locally. A repository on two machines counts as the same only
after you record the mapping on both (`xsm network map-repository`); a matching folder name or remote URL is
not enough.

Every active member can invite, add and remove members; the first machine has no admin rights over the
others. Joining a network does not publish a session or give any member permission to work with it. This is a
model for machines that trust each other, not a defense against a hostile member.

`xsm network stop` stops only the network service; local messaging keeps working, and `start` resumes with
the same keys and membership. Your own outgoing originals stay recoverable even after you stop the service or
switch networks (`xsm network requests`, `export`, `archive`). The [network guide](docs/xsm/NETWORK.md) covers
invitations that expire or work once, removing a member, rotating a key, relays, ports and recovery.

**Two-way SSH.** A machine paired over SSH also still works:

```bash
xsm remote add <host>                          # pairing is your decision
xsm remote sessions <host>                     # its live sessions
xsm send <name>@<home>@<host> --text "..."     # replies come back the same way
```

### 6. Connecting a whole other repository

In restricted mode, you can link two entire project folders:

```bash
/xsm link ~/src/other-repo                     # type it in a session on either side (Codex: $xsm link ...), or just ask the agent to link it
xsm projects                                   # which folders are linked or joined
```

See [Communication scope](#communication-scope) for `link`, `join` and `reach`.

### 7. Giving work to a worker

```bash
xsm spawn codex --task "fix this test"         # start a worker in tmux, instruct it, get the result as a reply
xsm workers                                    # worker state
```

In 0.6.0, `xsm stop <worker>` does not count an unanswered task as failed or
clear its earlier failures. Both immediate and trust-delayed starts enter the same task history. Counted
failures since the latest success remain counted when recent history is compacted. Automatic stops keep
their existing classification. These rules concern xsm-spawned workers; owned services use their own journal.

For repeatable headless work, define an owned worker and send it requests. Each request is journaled before
the worker starts, contexts are kept apart by sender and unit of work, and a stored answer can be recovered
or republished without running the model again:

```bash
xsm owned create reviewer --runtime codex                       # in this session's folder unless --dir
xsm owned run reviewer --work pr-42 --text "review the diff"     # --fresh for an independent context
xsm owned status reviewer                                        # your requests and their answers
```

Version 0.6.0 also accepts `xsm owned cancel reviewer --request-id <id>`.
It records this sender's cancellation intent; pre-launch work can be cancelled immediately.
Running-turn confirmation is currently implemented for newly admitted Pi 1.4.0, OpenCode 1.19.5,
Hermes 0.22.5 and OpenClaw 2026.10.9 workers.
Devin and agy workers (0.7.0) pass cancellation to the CLI as ACP `session/cancel` and record a stop only
when it confirms one; that was checked against a scripted agent, not by cancelling the real CLIs through the engine.
Other providers' running cancellation and recovery remain unfinished. Inspect the
[`cancellation` status](docs/protocol/native-workers.md#cancellation); intent or CLI exit alone does not prove a native task stopped.
For these providers, `xsm owned reconcile reviewer --request-id <id>` can recover a lost stop
confirmation from retained native output without rerunning the task; possible side effects remain unknown.
After confirmed native stop and CLI exit, `xsm stop reviewer` can remove the logical
service while preserving its journal and native profile. Queued, unpublished or unconfirmed work blocks removal.

OpenClaw can also recover an owned answer after frontend loss, including a gateway restart after native
completion. [Isolated macOS subscription-model tests](docs/plan/runtime-protocol/openclaw-subscription-model.md)
cover resume, separate contexts, exact reply ACK and recovery without rerunning the model.
This does not certify native UI, messengers, an interrupted gateway run or the full runtime matrix.

An ordinary running session is never taken over as an owned worker. Inside an Orca or herdr terminal, xsm
leaves starting workers to that tool unless you tell it otherwise (`xsm frameworks`).

### 8. Diagnosing a home that lacks the install

```bash
xsm doctor                                     # which homes lack hooks, stale copies, what is blocked now
xsm selftest                                   # whether the hooks actually run
```

### 9. Working as a team

The [recommended development organization](#recommended-use-long-running-parallel-development) uses
a lead, horizontal workers and a coordination team shared by work-team leads. Align the roles and
collaboration instructions with actual team membership and lead registration.

When several sessions work on one thing, make them a team. A team is a list of members with an optional
lead; members may DM each other even across projects and machines, and a DM to `team:<name>` reaches every
running member and tells each who else got it. Adding a session from outside your scope, and naming the lead,
take your yes. `xsm connect` makes a team of two.

A project groups folders and their sessions; a team names the sessions working together. A session may
belong to several teams. An ordinary local team membership follows the name within the same runtime and
config home, so a new conversation with that name takes its place back. Remote members and the pair
teams made by `connect` are bound to their conversations. Membership does not transfer unread DMs or
pending questions; use handover for that.

```bash
xsm team create core                                   # this session is the first member
xsm team lead core planner                             # your decision
xsm team add core api-worker                           # by the lead, same project: no question; otherwise your yes
xsm send team:core --kind task --text "Run your tests and report the results"  # each member gets the task
```

Each team has a board: what is true for the team now, one entry per item (decisions in force, who owns what,
progress). Members write items as immutable nodes of an xsm doc, and a write builds only on the versions its writer has
read, so a version nobody read is never buried; both show until someone who read them settles it. The rule the agents follow is short: a DM to
move someone, the board for a fact the whole team needs, never both. When a board changes, each member's next
prompt gets one line naming the changed items, once, not the text.

```bash
xsm board set core "decision: cache" --text "redis, for the session store"
xsm board show core                                    # ~/.xsm/teams/core/BOARD.md, the same for every worktree
```

If you already keep a `PHASE.md` or similar status file, keep it in step with the board and mark the board
as the agents' working source; the status file is for people to follow progress. In a team that adopted a WBS,
ownership and progress live in its `wbs.json` instead, and the board keeps decisions.

Approvals go through the lead, who faces you: cost, anything that goes outside (push, PR, release, a post),
and a change of scope usually need one. The lead asks you with a form (`xsm_decide` with the team), and your
answer is recorded beside the board under its own id; the board item shows who decided. A node that only
claims a decision shows "not confirmed".
You choose the lead and may still direct any member yourself. For form failures and the approval defects
in 0.5.1, see [Your decisions](#your-decisions).

To hand a session's place over to another (say "hand over to night-shift" in the session that is leaving),
the agent writes a context summary and runs `xsm handover`, which you confirm once. Its team places and
lead's seat, its own board items, its pending questions and question groups move to the successor, and so
do its connections (reaches, folder and project scopes, worker links; the confirmation lists them).
Its unread DMs move to the successor's inbox and a held DM stays held there; the letter the successor reads at
its next prompt names them by count and id. DMs to the old session, and late answers to its questions, reach
the successor from then on. The successor must be registered and running on the same machine; picking a
session that has itself handed over goes on to its successor. One handover runs at a time on a machine; an
interrupted one finishes when you run it again, and `xsm doctor` names it. A remote machine that asked the
old session checks the succession itself; if it cannot reach this machine it keeps the successor's answer
marked `unconfirmed` until it can. See the [handover conditions](docs/xsm/README.md#인수인계).

## Reference

### Communication scope

Local sessions can discover and message one another across repositories by default, including after
an upgrade. For project-only messaging set `"local_messaging": false` in `~/.xsm/config.json` or
`XSM_LOCAL_MESSAGING=0` for all participants. In restricted mode the same repository or non-Git
folder works by default. Other options include:

- **A selected session** ([use case 2](#2-finding-a-collaborator-by-its-work)): your pick connects exactly two
  conversations and nothing else.
- **A whole folder**: ask the agent in a session on either side to link it. The agent asks you in plain words,
  then runs `xsm link <folder>` itself; your reply is the consent. You can also type `/xsm link <folder>`
  yourself. One side is enough: the link works both ways and stays until you remove it.

```bash
xsm link ~/src/other-repo            # what the agent runs once you have said yes
/xsm link ~/src/other-repo           # or you type it in a session (Codex: $xsm link ...): that is your consent
xsm unlink ~/src/other-repo          # anyone may remove it
```

- `join`: to group several folders, ask the agent in a session in each folder to join `<name>` (typing
  `/xsm join <name>` works too). For coordinator-created workers, the coordinator calls
  `xsm_join` with `project` and `workers` (registered refs or Orca terminal handles). One confirmation
  lists all selected folders in the coordinator session; workers do not ask separately. Already joined
  folders apply to later sessions too. A linked worker sends new project requests to its coordinator.
- `reach`: to connect a single session for as long as it runs, ask that session's agent to reach the folder
  (typing `/xsm reach <folder>` works too).

### Sending messages

`send` and `ask` send DMs: the target you give is the recipient session.

```bash
xsm send agent-name --text "please take a look"
xsm send agent-name --text "fix this test" --kind task --wait 15
xsm send ref:a1b2c3 --text "..."             # use a ref when names collide
xsm send candidate:<id> --text "..."         # a target returned by discover, after connect (local or another machine)
xsm send agent@home@hostB --text "..."       # a machine paired over SSH
xsm ask agent-name --text "..."              # a question whose answer you want back
```

An agent uses the target a command returned and never builds an address from a display name. In a sandboxed
Codex the shell cannot reach Codex's state, so the agent uses the MCP tools (`xsm_send`, `xsm_ask`, ...),
whose server runs outside the sandbox.

### Receiving messages

The receiving side of a DM runs nothing. A hook acts as the gate: it checks the scope and the sender, then puts
the message directly into the session's prompt. A rejected message is held, not dropped. Claude's own
cross-session messages (`SendMessage`, no xsm header) from a session on this machine arrive untouched, whatever
the scope: Claude's own gate has already decided, and the sender is you on the same machine. Ones from off this
machine (Remote Control, cloud) pass with a note naming where they came from (`"remote_native": "hold"` holds
them, as before). Scope governs xsm's own messages, and `xsm send` refuses an out-of-scope target before
sending. A linked worktree (Orca, `claude --worktree`) and its main checkout are one repository. Set
`"strict_peers": true` in `~/.xsm/config.json` to hold every message without an xsm header instead
(ADR-0013). Claude's own gate still decides first: a message it holds for a permission-mode mismatch never
reaches xsm.

Messages read through the inbox (`xsm inbox`, MCP `xsm_inbox`, the usual path in Codex) come with claim
tokens. The agent calls `ack` with them after reading; until then the original stays recoverable, and after
that it is kept but not delivered again. Waiting for an answer never consumes unrelated messages, and each
result reports how many are still pending for this conversation.

A conversation you want between your own sessions is never stopped by a hold you cannot see. If the gate
breaks, or cannot check a message (its sender exited, it came from off this machine), the message goes
through with a `[xsm] could not check this message` note instead of being held; what is still held (a
session you blocked, out of scope) is kept, both sides are told, and your agent delivers it on your yes
(`xsm held deliver <id>`). `xsm held list` shows this session's holds (`--all`: every session's) and `xsm held prune` drops, after a day and on your yes, those whose session has stopped or whose socket was not the sender's, keeping a copy (`xsm held restore <id>`). A send of your own refused as out of scope is not a hold: it waits in your outbox (`kept unsent as <id>`) and the same `xsm send` again sends it. Each opened hold can be closed again: `fail_open`, `remote_native`,
`stale_sender`, `reply_from_request`, `reply_flag` in `~/.xsm/config.json`, or `XSM_<KEY>` in the
environment; `xsm doctor` shows them on its `policy` line.

```bash
xsm ledger                           # recent messages and their delivery state
xsm status <message-id>              # the state of one message
xsm held                             # what this machine rejected and held
```

### Your decisions

When xsm needs your yes (linking a folder, starting a worker with wider permissions, endorsing a shared
document), the agent asks you and xsm keeps the question and your answer word for word. A retry of the same
decision continues the same record instead of opening a new question; a changed scope or question is a new
decision. A pending question can be recovered or withdrawn (`xsm decision-status`, `--cancel`). Withdrawing a question does not undo a permission already applied; use
that permission's own removal. A message from another agent is never your approval.

Closing a form without choosing leaves its question recoverable with a fresh answer. An explicit refusal,
a withdrawn request or an expired question stays closed. The agent follows the recovery instructions in
the same tool; you do not have to switch to a worker terminal to repeat your answer.

**One answer, one request ([#25](https://github.com/ysys143/xsm/issues/25)).** Each request has a mark,
`[xsm:<id>]`, that the agent puts at the head of its question. An answer reaches the request its question
names, by that mark or by target; a plain reply binds when one decision is open or when it names one. An
answer that binds to nothing approves nothing, and the next run says so. In 0.5.1 one reply could pass
every open request, and Codex could lose an answer. A form may still be declined without being shown: if
`xsm_decide` records no answer, no decision was recorded, and a plain reply does not become one.

### Traffic control

xsm records message traffic per sender and recipient. By default it only observes. To throttle, set explicit
limits in `~/.xsm/config.json`; there are no built-in blocking numbers, and the values below are only an
example (`strict` needs a window and at least one limit):

```json
{"traffic_control": {"mode": "strict", "window_seconds": 60, "max_messages": 30, "max_same_body": 3}}
```

A throttled message keeps its request ID and stays recoverable. Traffic control limits load; it never widens
or narrows the communication scope.

### Observability (telemetry)

xsm records its own sends and receives as spans and metrics. It builds the OTLP format itself instead of
installing the OpenTelemetry SDK, so it still depends only on the standard library and works with standard
backends (ADR-0011, telemetry).

```bash
xsm metrics                 # call counts, errors and p95 recorded on this machine
xsm metrics --json
```

Message bodies are never put in spans. To turn telemetry off, set `XSM_NO_TELEMETRY=1`.

<details>
<summary>Retention, exporting to a collector, and overhead</summary>

Spans and metrics are kept for 7 days by default (`telemetry_retention_days`). Cleanup removes only lines
that were already exported, and only from the head of the file, so records not yet sent are kept.

Records are appended to `$XSM_HOME/otel-spans.jsonl` and `otel-metrics.jsonl`. They are sent only when you run
a separate command, so nothing on the send or receive path touches the network.

```bash
# defaults to http://localhost:4318 if OTEL_EXPORTER_OTLP_ENDPOINT is not set
xsm otlp-export --once
xsm otlp-export --follow --interval 5
```

This was verified against a real OpenTelemetry Collector (v0.161.0):

```bash
docker run --rm -p 4318:4318 otel/opentelemetry-collector:latest
xsm otlp-export --once
```

A message's whole path (sender, SSH, receiving machine, the target session's hook) forms a single trace, so
Jaeger or Grafana Tempo shows where a message stopped.

Instrumentation costs about 0.175 ms per send
([telemetry-overhead.md](https://github.com/ysys143/xsm/blob/a124b22782d68c1541f6dd5893a57bbe6797b926/docs/references/telemetry-overhead.md)).

</details>

## How it works

xsm puts a message directly into a session's input, through the path that runtime already has. Such a message
is a DM (direct message): the sender names the recipient, and because the message arrives in that session's
input it can wake the session, its delivery is recorded, the receiver can acknowledge it, and it can be
answered. Direct means addressed, not one-to-one, the way a Slack group DM is still a DM. A fact the whole
team needs goes on the team board instead ([use case 9](#9-working-as-a-team)), which wakes nobody and is read
by the members who come to read it ([ADR-0025](docs/adr/0025-team-and-multi-recipient-dm.md),
[ADR-0026](docs/adr/0026-team-board-on-xsm-doc.md)).

```
Claude Code Session A -> xsm -> Claude Code Session B     same machine
Claude Code <-> Codex                                     even across different CONFIG_HOMEs
Machine A -> P2P (direct or relay) -> Machine B           opt-in network: device keys and invitations
Machine A -> SSH -> Machine B                             xsm installed on both + `xsm remote add`
```

Each session's hook registers it at start and at every prompt (registration is consent). Sending uses only
what each runtime already has: the Claude inbox socket and `codex queue`. The receiving hook is the gate: it
checks the scope and the sender, puts the message into the session's prompt, and holds what it rejects. Every
message keeps its original and a request ID, so a reply can be matched to its question and recovered after a
lost response. Between machines, the P2P service carries the same messages; the receiving machine checks
membership, its own blocks and exclusions, and the selection again before delivering.

Principles:

- **No wrapper runtime**: xsm runs inside ordinary Claude Code and Codex sessions, with no separate runtime.
  The only process of ours that keeps running is the opt-in network service.
- **Project-scoped trust**: each project defines who may talk to whom; a selection adds exactly one pair.
- **Session-independent**: it works regardless of each session's `CONFIG_HOME` (`~/.claude`, `~/.codex`, ...).
- **Async-first**: messages are asynchronous, and an answer can be collected later, so collaboration never blocks.
- **Separate evidence**: storage, delivery, acknowledgement and the actual answer are reported separately.
- **Observable**: spans and metrics are recorded in OTLP format, with no SDK dependency.

<details>
<summary>Repository layout</summary>

```
├── .claude-plugin/                     # plugin and marketplace manifests
├── .codex-plugin/, .agents/plugins/    # the same for Codex
├── bin/xsm                             # launcher (runs xsm.cli from its own folder, whatever the current directory holds)
├── hooks/                              # hook entry points, the plugins' hooks and MCP server definitions
├── xsm/                                # messaging, policy and CLI (Python, stdlib only)
│   ├── cli.py                         # every subcommand
│   ├── registry.py                    # session registry (written by hooks, enriched from the runtime on lookup)
│   ├── send.py / receive.py           # sending, and the receive gate the hooks call
│   ├── envelope.py                    # message envelope and headers
│   ├── adapters.py                    # the two native delivery paths (UDS socket, codex queue)
│   ├── directory.py                   # publication and discovery (ADR-0017, 0024)
│   ├── collaboration.py / connect.py  # the selected pair and its handshake
│   ├── teams.py / team_sync.py        # team membership, permissions and replication (0025)
│   ├── multisend.py / question_groups.py # multiple recipients and their individual answers
│   ├── handover.py                    # team places, unread DMs and pending questions moving to a successor
│   ├── handoff.py / inbox.py          # correlated replies, claims and acknowledgement (ADR-0016, 0018)
│   ├── files.py / materials.py        # attachment snapshots and copies (ADR-0019)
│   ├── decisions.py / attention.py    # your recorded decisions, priority and wake (ADR-0020)
│   ├── abuse.py                       # traffic observation and explicit limits (ADR-0022)
│   ├── owned_requests.py              # owned headless workers' journal
│   ├── network*.py                    # P2P membership, directory, messages, recovery (ADR-0021)
│   ├── remote.py                      # other machines over two-way SSH (ADR-0007)
│   ├── workers.py                     # spawning, approving and stopping workers (ADR-0010)
│   ├── doc.py / board.py              # shared documents (0006), team boards (0026)
│   ├── telemetry.py / otlp_export.py  # span and metric recording, OTLP/HTTP+JSON export (ADR-0011)
│   ├── install.py                     # hook installation and diagnosis
│   └── mcp.py                         # MCP server
├── native/xsm-net/                     # optional P2P engine (Rust, iroh)
├── skills/xsm/                         # one skill: `/xsm <command>` (Codex `$xsm <command>`), with a guide
│                                       #   split by purpose under references/
├── docs/
│   ├── adr/                           # architecture decision records (0001-0026)
│   ├── xsm/                           # protocol, test plan, network guide
│   ├── plan/                          # implementation plans and their evidence ledgers
│   ├── references/ · spikes/ · reviews/
│   └── list-agents-cross-session-messaging.md
├── deliverables/                       # recorded runs that the plans cite as evidence
├── evals/                              # `claude plugin eval` cases for the skill
├── tests/                              # unittest, with vectors
└── tools/, scripts/                    # spike, benchmark and audit scripts
```

</details>

## Documents

- **[Host protocol and additional runtimes](docs/protocol/README.md)**: experimental Pi, OpenCode, Hermes and OpenClaw bindings, and Devin and Antigravity CLI bindings (0.7.0), with native setup guides. Advanced UI, gateway and messenger capabilities are documented per runtime.

Most documents under `docs/` are written in Korean.

- **[CHANGELOG.md](CHANGELOG.md)**: what changed, release by release
- **[INTENT.md](INTENT.md)**: project goals and vision
- **[Organization and recommended development operations](docs/xsm/ORGANIZATION.md)**: organization choices, recommended roles, lead coordination teams and participation rules (Korean)
- **[ADR (Architecture Decision Records)](docs/adr/)**: design decisions
  - [Session Registry](docs/adr/0001-session-registry.md)
  - [Communication Scope](docs/adr/0004-communication-scope.md)
  - [Remote Transport & Trust](docs/adr/0007-remote-transport-and-trust.md)
  - [Cross-machine Network & Membership](docs/adr/0021-cross-machine-network-and-membership.md)
  - [Discover, Select & Handshake](docs/adr/0024-discover-select-and-handshake.md)
  - [Teams & Multiple Recipients](docs/adr/0025-team-and-multi-recipient-dm.md)
  - [Team Boards & Channel Removal](docs/adr/0026-team-board-on-xsm-doc.md)
- **[Protocol Spec](docs/xsm/)**: message protocol specification
- **[Network Guide](docs/xsm/NETWORK.md)**: the opt-in P2P network
- **[Test Protocol](docs/xsm/TESTPLAN.md)**: hands-on check procedure (developer tests live here)
- **[Collaboration Plan](https://github.com/ysys143/xsm/blob/a124b22782d68c1541f6dd5893a57bbe6797b926/docs/plan/collaboration/execution.md)**: the plan behind ADR-0015 to 0024, and what is still open
- **[Agent Messaging Guide](docs/list-agents-cross-session-messaging.md)**: implementing agent messaging

## License

MIT

## Feedback

Issues, suggestions and PRs are welcome.
