# dev-kit

Shared agent tooling for my projects. Private.

| Path | What |
|---|---|
| `registry.yaml` | Which repo belongs to which Jira epic, label, base branch and runbook |
| `skills/plan/` | `/plan`: idea → runbook update + Jira tasks with acceptance criteria |
| `skills/ship/` | `/ship`: verify against the ticket, run checks, draft PR, move ticket to In Review |
| `reconciler/PROMPT.md` | Nightly cloud task: compare Jira, GitHub and runbooks; report drift |

## Principles

- Jira holds work state; each repo's runbook holds durable knowledge; this repo holds the tooling.
- Agents change runbooks only between `<!-- agent:status:start -->` and `<!-- agent:status:end -->`, and only through a PR.
- Agents never merge, approve, delete tickets or push to a base branch.
- Start in report mode; grant write access only after reviewing the reports.

## Status

Draft. Not yet verified: how the skills are made available in cloud sessions (plugin vs copied into each repo's `.claude/skills/`), and which connectors the scheduled reconciler is granted.
