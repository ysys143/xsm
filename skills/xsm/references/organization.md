# Organizing and participating in a team

XSM provides organization-neutral messaging, teams and shared boards. Follow the
organization and decision rules your user specifies in natural language, including
peer councils or independent teams. Read this guide when setting up, coordinating
or taking a role in a team. Ordinary lookups and standalone messages need only
their command or messaging guide.

## Recommended development organization

Strongly recommend a lead with horizontal workers for large, long-running parallel
development. The lead maintains the plan and progress; workers collaborate directly.
Together with the parts below — a plan kept outside any one conversation (the
board, or a WBS), context passed to a reviewer without the author's verdict,
handover of a seat to a fresh session, and a reviewer from the other runtime —
this is the **Elephant-Crow Model**. When your user asks for it by that name,
follow this guide.

| Role | Recommended model tier | Responsibility |
|---|---|---|
| Lead | fable/astra | Maintain goals, completion criteria and the plan; assign, track, coordinate and integrate work; report to the user |
| Primary worker | opus/sol | Carry out substantial implementation, analysis or verification; integrate collaborators' results |
| Supporting worker | haiku max/luna max | Carry out bounded research, checks or repetitive work and report to the requester |

These are role recommendations, not automatic model selection or current spawn
defaults. Verify available model IDs and reasoning settings when choosing sessions.
Primary and supporting workers may all be created at the same depth. A primary
worker may request help directly from a supporting worker. A request does not
create a parent/child relationship or another generation level.

## Establish your role and communicate it

Use the user's organization instructions and the task context to identify your
team, responsibility, reporting destination and collaborators. Do not infer command
authority from model size or from who created a session. Clarify a missing role
only when it changes responsibility or a decision; continue work already clear.

When assigning a team task, include its team and board, the recipient's role,
scope and inputs, completion criteria, reporting destination, allowed collaborators
and conditions requiring coordination. Use ordinary text in the task message;
these are not new CLI arguments or protocol fields. Carry this context into the
initial worker task and later handovers so a worker need not discover its role.

> You are API team's primary worker for the cache implementation. Read the team's
> current plan and decisions. Completion means the agreed cache behavior and its
> relevant checks pass. You may ask supporting worker C for code research and
> integrate its findings. Reply to your requester with results and evidence; keep
> the lead informed of progress and blockers. Coordinate shared-interface, ownership
> or priority changes with the lead.

## Act in your role

- **Lead:** keep goals, completion criteria, ownership and current decisions on the
  team board (in a team that adopted a WBS, ownership and progress live in its
  `wbs.json`; see [Tracking the work in a WBS](#tracking-the-work-in-a-wbs)).
  Give workers sufficient context, track progress and blockers, and revise
  assignments as needed. Continue independent work while waiting. Let
  workers coordinate details directly; integrate results against the completion
  criteria and report actual outcomes, remaining work and decisions to the user.
- **Primary worker:** execute and verify your assigned scope. Ask collaborators
  directly for specific help, then review and integrate what they return. Check
  their existing assignment before requesting work; coordinate competing priorities,
  ownership changes and shared assumptions with the lead.
- **Supporting worker:** complete the bounded task and report to its requester.
  Separate findings, checks, failures and unresolved questions. Report discoveries
  beyond the task and coordinate new work with existing assignments.
- **All participants:** follow direct user instructions and the chosen organization.
  An assigned role does not itself register membership, change the product's `lead`
  or parent approval route, or replace required user approval. Read relevant current
  board items; report blockers early and keep shared state current. For an action
  request use a DM; for a shared fact use the board and reference its item in DMs.

Use a harness subagent for a one-off task whose result you can collect and integrate.
Use a persistent worker for ongoing context and repeated collaboration. Prefer
horizontal workers and shallow creation; deeper recursive delegation increases
communication and tracking costs. Harness subagents and framework-created workers
follow their own runtime limits; see [workers](workers.md) for XSM spawn limits.

## Review by sessions that did not write the document

Use this when a plan, spec or other document must hold up for readers who were
not in the conversation that produced it. The author's session carries
assumptions it no longer notices; a session that did not take part can see them.
The review ends when your user approves the document or stops the review.

The session that wrote the document does not review it. If you cannot start
another session or harness subagent, tell your user the review did not happen;
a review in the author's own context is not one.

1. **Give each reviewer the context, not your verdict.** Use a harness subagent
   or a one-shot worker. Pass what the conversation settled: the decisions your
   user made, alternatives dropped and why, constraints, and the board items or
   files that record them. A reviewer cut off from these reopens settled
   questions and re-proposes rejected options. Withhold only your own answer to
   what it is judging and the outcome you expect: a reviewer handed your
   hypothesis tends to confirm it. Mark settled decisions as settled; a reviewer
   that finds evidence against one reports it separately instead of reopening
   it silently.

   ```bash
   xsm spawn codex --once --task "Review docs/plan/cache.md for fit with ./pkg. Settled by the user: write-through, no TTL (board item cache/decisions). Lead with what is wrong or missing, with file and line. Put long findings in review-fit.md in your folder and reply with its path."
   ```
2. **Read-alone check first.** One reviewer gets the document and, as text in
   its task, the brief of settled decisions and constraints; tell it to open no
   code or other files. It reports what it understood the document to require,
   which terms it could not resolve and what it had to guess. A gap found here is
   a gap in the document: report it to your user and revise with their choice
   before step 3.

   **Option: the document alone.** When your user asks for it, or when the
   document must stand on its own for readers who will never see the brief (a
   published spec, a handover note), give this reviewer the document only: no
   brief, no other files. Then everything it cannot resolve is missing from the
   document itself; it may also reopen settled decisions, so report those as
   "not stated in the document", not as reasons to change them. Say which of the
   two you ran when you report.
3. **One focus per reviewer, in parallel.** For example design soundness, fit with
   the existing code, and readiness to implement. A reviewer of the other runtime
   (a Codex reviewer for a document written in Claude, or the reverse, also on
   another machine) helps when blind spots shared by one model family are a
   concern. xsm has not measured that difference; do not present it as proven.
4. **Report the findings to your user.** The author reads the reviewers' files or
   board items and reports the substance; if the author session is gone, the
   session that started the reviewers does. Your user chooses: approve the
   document, revise with the author, edit it themselves, or stop.
5. **Re-review a revision once.** Give the revised document to new reviewers for
   the same focus one time. Take whatever remains to your user; whether a finding
   stays as an accepted trade-off is their decision, not yours to record.
6. **Implement against the approved document.** Workers get it as task input; in
   a team that adopted a WBS, it is the input of the plan's nodes. A
   discovery during implementation that contradicts it goes back into the
   document or the board before the next worker starts from it.

## Tracking the work in a WBS

A team's plan can be kept as a WBS with `dag-manager`: one `wbs.json` (nodes,
dependencies, status, owner, evidence) with two rendered views, `WBS.md` and
`WBS.html`. xsm uses jstack's `dag-manager` when it is enabled in your config
home, and otherwise the copy xsm bundles (dag-manager from jstack v0.0.8,
unmodified); `status` names which on its dag-manager line (`source` in `--json`). xsm recommends it; your user
decides. It never starts on its own. When `status` says it is not available,
say nothing about it. "The lead" here is the team's lead (`xsm team show`), and only the
lead writes the WBS.

**When to check.** Right after you create a team, and right after a worker you
started makes two of your workers running (yourself not counted), run `xsm wbs status --team <team>` (MCP:
`xsm_wbs` with `action: "status"`). It prints the team and its lead, the WBS
location (team folder and `wbs.json`) with its canonical machine (the lead's)
and this machine, whether dag-manager is available to this session (with its
`skill:` and `cli:` paths),
the team's `adoption` (`adopted`, `declined` or `unconfirmed`), how many of your
workers are running, and a last line `recommend: yes|no - <reason>`.

**When to recommend.** Only on `recommend: yes`: it means dag-manager is
available, the team has no decision on record, a person is at this session, and
this session created the team or you run two workers or more. An `unattended: unknown` means
no recommendation. Then judge the work: recommend a WBS when two or more sessions work at once, or
there are overlapping code areas or shared resources, a merge order, or long waits
on approvals or other teams. Do not recommend it for a one- or two-step change,
work one session does in order, exploratory debugging, or a review round whose
one-shot reviewers are the only workers. If the session talking with your user is
not the lead, it asks all the same; the lead sets the WBS up after the answer.

**How to ask.** Ask once, naming the team:

    xsm_decide(question="Track team core's work in a WBS? Files: wbs.json, WBS.md and WBS.html in the team folder (<path from status>), on the lead's machine. Only the lead writes them, with dag-manager's wbs.py. Ownership and progress move there; the board keeps decisions and shared facts.",
               options=["track in WBS", "board only"], team="core",
               item="decision: project-management")

If the form comes back with no answer, say no decision was recorded and do not
ask again in this conversation; never record silence as "board only". A team with
no lead yet can decide (say "on the lead's machine, once a lead is chosen"); the
lead your user then chooses sets the WBS up, since the lead is its only writer. With two or more workers and no team, suggest
forming a team first: the decision and the WBS belong to a team.

**After "track in WBS".** The lead reads dag-manager's `SKILL.md` at the `skill:`
path `status` gave and runs its `wbs.py` by the `cli:` path, in the team folder.
Your user's answer is the explicit request that skill needs.

- Only the lead writes `wbs.json`, always with `--render WBS.md --render-html
  WBS.html` so the views stay current. Workers, including those on other
  machines, report results, needed decisions and blockers to the lead in a DM.
- Put one board item `plan: wbs` saying where the WBS is, on which machine, and
  that ownership and progress live there. Move what existing `owner/...` and
  progress items say into the WBS, then set each item's text to "moved to plan:
  wbs", so the facts are kept in one place only.
- Put the node ID in each task's text and record the task ID on the node. Retry
  with `--retry-of <the earlier task id>`. A task answer is not completion: mark
  a node done only after you have checked its result and its evidence.

**After a handover.** Before assigning work, before marking a node done, and when
the board shows a change to a `handover/<name>` item (the note a handover writes
on each team's board), the lead runs `xsm wbs check --team
<team>` (MCP: `xsm_wbs` with `action: "check"`). It compares unfinished nodes
with the team's actual members and their successors (every handover hop must
be finished and must have moved this team's seat) and prints each proposal as
the full `wbs.py update` command to run, and what it cannot settle; it changes
nothing. Apply what it
proposes with `wbs.py update --owner`. Leave done and cancelled nodes as they
are: their owner is history. Ask your user about what it flags: an owner it
cannot tell apart, no record of who took over, a takeover known only from
another machine's report (it names no team, so it never becomes a proposal), or
a successor who is that node's verifier (a node cannot be verified by its own
owner).

## Multiple teams and a channel among leads

Keep work teams independent, each with its own plan and board. Share common
interfaces, dependencies, constraints and integration dates when they affect others.
The leads may also belong to a separate coordination team together. Its team DMs
are their communication channel; its board holds agreements across work teams.
Each lead belongs to both its work team and the coordination team, so no extra
creation depth or superior coordinator is required. Leads may deliberate as peers.

Name the intended team when reading or updating a board or recording a decision;
one lead may belong to several teams. Record cross-team agreements on the
coordination board. Update affected work-team plans with their consequences and
reference the agreement rather than copying the entire discussion. Exchange only
needed information through permitted paths; do not broadcast every local update.

For team membership, boards, approvals and handovers, follow [teams](teams.md).
For addressing, task replies and completion outcomes, follow [sessions](sessions.md).
