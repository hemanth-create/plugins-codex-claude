---
description: Record a decision, preference, or gotcha so it survives this session
argument-hint: [what to remember]
---

Record `$ARGUMENTS` using the `remember` tool.

Work out the right shape before storing it:

- **kind** — `decision` for a choice and its reasoning, `preference` for how the
  user wants things done, `convention` for a project rule, `gotcha` for a trap,
  `fact` for a plain statement, `todo` for follow-up work.
- **scope** — `global` for preferences and lessons that transfer between
  projects; `project` for anything specific to this codebase.
- **anchors** — the qualified names or file paths this applies to. Look them up
  with `search_code` if the user named something informally. An unanchored
  decision is one nobody finds later.
- **body** — the reasoning, especially what was rejected and why. The code
  already records what was chosen.

If the user's phrasing is thin ("remember we use tabs"), store it anyway but
fill in the reasoning from what you know of the conversation. Do not
interrogate them for metadata.

Before storing, check with `recall` whether a memory already covers this. If one
does and this supersedes it, store the new memory and archive the old with
`forget` — do not leave two contradictory notes.

Confirm in one line: what was stored, its kind and scope, and what it is
anchored to.
