# Goal epics (SCRUM-303, SCRUM-302)

A goal epic is one large piece of work: several tickets that have to land in order, each merged and deployed before the next
starts. `/plan-work` creates goal epics by hand. The loop's planner (`loop/devkit_loop/planner.py`) reads them, creates the tickets
of an approved plan, labels each one ready when what blocks it is merged and deployed, runs the done check, and re-plans. Both use
the format on this page. Change it here first, then in `planner.py` (`goals.py` parses it), in the same PR.

## When work becomes a goal

| One task | A goal |
|---|---|
| fits in one PR | needs more than one PR |
| touches one zone (all green, or one red area) | has any red-zone part next to green work, or several red areas |
| nothing has to be deployed before something else can start | a step must be merged **and deployed** before the next can start (for example a data job that needs new code live first) |

The owner can override either way. A one-off task keeps the project's default epic (`epic` in `registry.yaml`) as its parent.

## Jira shape

Jira nests Epic > Task > Sub-task, so a goal cannot sit under the project's default epic. A goal is its **own epic**, next to it.
The project **label**, not the parent, is what ties a ticket to its project: every query that lists a project's tickets uses the
label (`project = SCRUM AND labels = <label>`), never `parent = <default epic>`.

**The goal epic.** Issue type Epic, labels `<project label>` and `loop:goal`, assigned to `jira.assignee` in `registry.yaml`. Its
description has these two sections; the done check is required, and a goal without one is never planned:

    ## Goal
    One paragraph: what is true when this is finished, and why it matters.

    ## Done check
    - Condition: <a measurable condition, e.g. "Track 1 coverage is at least 90% on every eligible signal">
    - Command: `<the exact command that measures it; exit code 0 means met>`
    - Runs on: ci          (ci: a GitHub Actions runner on the default branch, no secrets; vps: the production box, run by Vision)

**Its tasks.** Issue type Task, parent = the goal epic, labels `<project label>` plus:

| Label | Meaning |
|---|---|
| `loop:for-author` | code work the loop's author does in GitHub Actions |
| `loop:for-vision` | work that needs the production box (data jobs, reproductions, checks on real data): Vision or the owner does it |
| `loop:zone-red` | expected to touch red-zone paths, so its PR needs the owner's approval |

Order is a Jira **Blocks** link: "A blocks B" means B does not start until A is merged and deployed (or Done in Jira).

## The plan comment

The plan is one comment on the goal epic holding a JSON code block. Each revision is a new comment; the newest one counts.

```json
{
  "kind": "devkit-loop:plan",
  "version": 1,
  "goal": "SCRUM-400",
  "revision": 1,
  "status": "proposed",
  "statement": "What is true when the goal is met.",
  "done_check": {"condition": "...", "command": "python -m signals coverage --min 0.9", "runs_on": "ci"},
  "tickets": [
    {"id": "t1", "key": null, "summary": "Add the coverage flag", "acceptance": ["...", "..."], "zone": "green",
     "owner": "author", "files": ["signals/coverage.py", "tests/unit/test_coverage.py"], "blocked_by": [], "status": "planned",
     "why": "one line: why this ticket exists"},
    {"id": "t2", "key": null, "summary": "Backfill the missing months", "acceptance": ["..."], "zone": "green",
     "owner": "vision", "files": [], "blocked_by": ["t1"], "status": "planned", "why": "..."}
  ],
  "notes": "assumptions and open questions",
  "estimate": {"tickets": 2, "tokens": 400000}
}
```

| Field | Rule |
|---|---|
| `status` | `proposed`: waits for the owner's approval. `applied`: a re-plan small enough to apply without asking (see below) |
| `tickets[].id` | stable within the goal (`t1`, `t2`, ...); `blocked_by` names ids |
| `tickets[].key` | the Jira key once the ticket exists, else `null` |
| `tickets[].zone` | `green` or `red`; `owner`: `author` or `vision`; `status`: `planned` or `cancelled` |
| `tickets[].files` | paths or globs it is expected to touch; two tickets whose files overlap never run at the same time |
| `acceptance` | at least one criterion each, checkable against the code (what `/ship` and the reviewer check) |

`/plan-work` writes revision 1 with the keys it created. The planner writes later revisions. Both write the block as a fenced
```` ```json ```` block; read back through Jira's API it may come as `{code:json}`, and the parser accepts both.

## Approval

The owner approves the newest `proposed` revision by adding the label `loop:approved` to the epic **after** that revision was posted.
Only a label added by an account in `plan.approvers` (`.devkit/loop.toml`) counts; Jira's changelog says who added it. When the
planner posts a new `proposed` revision it removes `loop:approved`, so each approval is of one revision. Nothing is created or
labelled `loop:ready` before approval. `/plan-work` never adds `loop:approved`: the owner hands a goal to the loop by adding it.
The one place `/plan-work` adds `loop:ready` is a single green-only task it has just created, when the owner asks in the same
request for it to go to the loop ("hand it to the loop"); never a goal's tasks.

A re-plan is `applied` without asking only when it adds at most `plan.max_new_without_approval` tickets, cancels none that are in
flight, and changes neither the statement nor the done check. Anything bigger is `proposed`.

## Labels on the goal epic

| Label | Who | Meaning |
|---|---|---|
| `loop:goal` | `/plan-work` or the owner | the planner reads this epic |
| `loop:approved` | the owner | the newest proposed revision is approved |
| `loop:paused` | the planner or the owner | a limit was hit or the owner stopped it; the owner removes it to resume |
| `loop:goal-met` | the planner | the done check passed; the owner reviews the evidence and closes the epic |

No agent moves a goal epic or its tasks to Done.

## State and results

The planner keeps its own state in one more comment (`"kind": "devkit-loop:state"`, edited in place): when the plan was approved,
the tokens it has used, the last commit it checked, failures it has already re-planned for. Do not edit it by hand.

A done check that runs on the production box is reported back as a comment with this block, by an account in `plan.checkers`:

```json
{"kind": "devkit-loop:check", "goal": "SCRUM-400", "sha": "<deployed commit>", "passed": false, "output": "last lines of output"}
```
