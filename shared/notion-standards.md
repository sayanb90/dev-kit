# Notion authoring standards

Every skill that writes to Notion (`/sync-docs`, `/plan-work`, `/ship`, the digest routine) follows this file. Documentation lives in Notion, not in the repos, because Notion renders richer content than Markdown. Use that: a page that is only text is a missed opportunity.

## Where things go

- Repos keep only a short `README.md` and the agent files (`AGENTS.md`, `CLAUDE.md`, `.claude/skills/`). Everything else is a Notion page under the project's pages in `registry.yaml`.
- **Runbook** page: what is built, verified, decided and next; the status callout; the change log.
- **Plan, research and engineering** page: architecture, design decisions, quant or product research, methodology, strategy, developer guide. New material goes in the closest existing section, then a new subsection, then a new section (only when the topic has real substance).

## Diagrams

- **Never ASCII art.** A diagram on a Notion page is an **image** (PNG), because images render in every Notion client. Notion's Mermaid preview works in the browser and desktop apps but **not in the iPhone app**, where a Mermaid block shows as raw code.
- **Keep it editable.** Draw the diagram in Mermaid (flowchart, sequence, state, ER, class or gantt), render it to a PNG, upload the PNG, and put the Mermaid source in a toggle ("Edit this diagram (Mermaid source)") directly under the image, in a fenced code block with the language `mermaid`.
- **Render locally.** Mermaid in headless Chromium (preinstalled) at 2x scale, white background. Open the image and look at it before uploading. If it does not parse or looks cramped, fix it first.
- **Upload.** `notion-create-file-upload`, then POST the file to the returned `upload_url` with the returned headers (`curl -F file=@x.png`). Embed with `<image source="file-upload://...">caption</image>`. Every image gets a one-line caption that says what it shows.
- **Style.** Consistent palette: inputs indigo `#eef2ff`/`#6366f1`, core green `#ecfdf5`/`#10b981`, outputs orange `#fff7ed`/`#f97316`, optional grey `#f8fafc`/`#94a3b8` dashed; grey dashed container boxes. Label every edge that is not obvious. About 12 nodes per diagram; split a bigger picture.
- **Safe syntax.** Quote every label (`A["text"]`), use `<br/>` for line breaks and `<b>`/`<i>` for emphasis, avoid unquoted parentheses and `&`.
- Richer visuals (annotated screenshots, posters, charts) are made as PNG or SVG-to-PNG and uploaded the same way.
- A diagram that CI checks against code (for example generated schema SVGs) stays in the repo as a build artefact. Show the same picture in Notion as an uploaded image and say where the source of truth is.

## Maths

- Use LaTeX. Inline: `$x$`. Display: one equation on **one line** inside `<equation>...</equation>`.
- Do not put line breaks inside a display equation. Multi-line `$$` blocks, `aligned` environments and `\\` line breaks do not render in the Notion iPhone app (confirmed: they show as raw source). Write a derivation as one `<equation>` per line instead, and prefer `\left(`/`\right)` to `\Big`.
- Escape literal dollar signs in prose as `\$` (a pair of bare `$` on a line becomes maths).
- Validate every expression with KaTeX (`katex.renderToString` with `throwOnError`) before writing. Say which ones you could not check.

## Text, code and tables

- Fence code with a language. Notion stores an unlabelled block as `javascript`, which also breaks exact-match edits; use `text` for trees and plain output.
- Pipe tables only; no `|` inside a cell, including inside inline maths.
- Escape literal `<tag>` in prose; never use raw HTML other than the tags Notion accepts.
- Use callouts for status, warnings and "migrated from" notes; toggles for long reference detail; a table of contents on any page over a screen long.

## Verify before claiming done

- Fetch the page after writing. Compare headings and block counts with the source. Look for text that was escaped or dropped.
- You cannot see the rendered page. Say "written and checked in the stored text" and list anything that needs a human look (equations, diagrams); never say "renders correctly".

## History

Docs show the current state. When the user asks to keep history for a change (for example a feature that changed, and why), keep the old text under a "History" subsection as **Was / Now / Why** with the date and ticket, instead of overwriting.
