# dev-kit

Shared agent tooling for my projects. Private.

| Path | What |
|---|---|
| `shared/notion-standards.md` | How every skill writes to Notion: Mermaid diagrams, LaTeX, code, verification |
| `registry.yaml` | Which repo belongs to which Jira epic, label, base branch and runbook |
| `skills/plan-work/` | `/plan-work`: idea → runbook update + Jira tasks with acceptance criteria |
| `skills/ship/` | `/ship`: verify against the ticket, run checks, draft PR, move ticket to In Review |
| `reconciler/PROMPT.md` | Nightly cloud task: compare Jira, GitHub and runbooks; report drift |
| `.claude/skills/reconcile/` | `/reconcile`: run the reconciler by hand in any session that has dev-kit, the project repos and Jira |
| `.claude/skills/sync-docs/` | `/sync-docs`: in a session on one project repo, compare Jira with what the repo shows, update that repo's runbook through a draft PR and the engineering status block in Notion |
| `loop/` | The agent loop (find, author, review, merge, deploy, verify): base config, the `devkit_loop` package each repo vendors, prompts. See `loop/README.md` |
| `.github/workflows/loop-*.yml` | Reusable workflows for the loop: path guard, test integrity, reviewer |
| `routines/sprint-digest.md` | Prompt and settings for the scheduled sprint digest: Jira to a polished update in Notion. Pasted into a scheduled task, since a task cannot read this repo |

## Principles

- Jira holds work state; each repo's runbook holds durable knowledge; this repo holds the tooling.
- Agents change runbooks only between `<!-- agent:status:start -->` and `<!-- agent:status:end -->`, and only through a PR.
- Agents never merge, approve, delete tickets or push to a base branch.
- Start in report mode; grant write access only after reviewing the reports.

## How the skills reach each environment

Checked against the Claude Code docs (2026-10-30):

| Mechanism | Mac / terminal | Cloud sessions and scheduled tasks |
|---|---|---|
| Repo `.claude/skills/` | yes | **yes** (part of the clone) |
| Plugin from a marketplace declared in a repo's `.claude/settings.json` | yes | **no**: cloud sessions do not install `enabledPlugins` or `extraKnownMarketplaces` |
| `~/.claude/skills/` (personal) | yes | no |
| Skills enabled on the claude.ai account | yes | yes (not yet tried) |

So a plugin alone cannot serve cloud sessions. The skills therefore live here as the source of truth and are copied into each repo's `.claude/skills/` by `scripts/sync-skills.sh`. The skills read per-project facts (epic, label, runbook) from the repo's own "Agent contract" section, so each copy is self-contained.

A scheduled task runs on each repo's default branch, so changes here and in the repos only take effect once merged.

## Status

Draft. Not yet done: `scripts/sync-skills.sh` and the copies in each repo; the scheduled reconciler (needs a decision on its connectors).
