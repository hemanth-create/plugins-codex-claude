---
description: Search remembered decisions and the code graph for something
argument-hint: [what to look for]
---

Look up `$ARGUMENTS` across everything Recall knows.

Run these together, since they answer different halves of the question:

1. `recall` with the query — decisions, preferences, conventions, and gotchas.
2. `search_code` with the query — where it is defined.
3. If step 2 returns a clear single match, `why` on that qualified name, to
   surface anything recorded against it specifically.

If nothing comes back from step 1, retry once with
`recall(query, scope="everywhere")`. A problem that feels familiar may have
been solved in a different repository.

Answer in prose. Lead with what was recorded and why it matters here, then
where the relevant code is. Cite qualified names and file paths so they can be
opened. If the memory and the code disagree — a decision references a symbol
that no longer exists — say so plainly; that is a sign the note is stale and
worth updating.

If nothing matches anywhere, say so in one line rather than padding.
