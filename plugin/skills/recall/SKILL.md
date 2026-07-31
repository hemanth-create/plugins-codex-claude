---
name: recall
description: Use the persistent code graph and decision memory. Trigger whenever a question is structural ("what calls this", "who uses X", "what breaks if I change Y", "how is this codebase laid out", "is this still used"), whenever something in the code looks deliberately strange and the reasoning would help, and whenever a decision, rejected approach, constraint, or standing preference emerges that should outlive this session. Also trigger on "why is this like this", "have we solved this before", "remember that", "what did we decide about".
---

# Recall

A queryable index of the codebase plus the things an index cannot hold: why
choices were made, what was tried and rejected, and how this person likes to
work.

## Querying instead of reading

For structural questions, the index answers completely and cheaply; reading
files answers partially and expensively. Reading finds call sites in the files
you happened to open — `trace_calls` finds them everywhere.

| Question | Tool |
| --- | --- |
| Where is X defined? | `search_code` |
| Who calls this? What does it call? | `trace_calls` |
| What breaks if I change these files? | `impact_of_change` |
| How is this codebase laid out? | `get_architecture` |
| Show me just this function | `get_snippet` |
| Is anything still using this? | `find_dead_code`, then verify |

Run `index_project` first in a codebase that has not been indexed. Re-indexing
is incremental, so it stays cheap.

Read the source directly when you need exact current text — to edit it, to
review a diff, or when the index may be stale. The graph tells you *where* to
look and *what connects to what*; it is not a substitute for the file when the
file itself is the answer.

## Trust the confidence scores

Every call edge carries one. `1.0` is a method matched on the caller's own
class, `0.9` a name unique in the project, `0.8` a dotted path matching a
qualified name, `0.6` a same-file disambiguation among several candidates.
Calls that leave the project are reported as unresolved text rather than
guessed at.

Treat `0.6` as a lead to verify, not a fact. If a conclusion rests on a
low-confidence edge, open the file and check.

## Recording what is worth keeping

Call `remember` when:

- A decision is made and the reasoning is not obvious from the result.
- An approach is tried and rejected — this is the highest-value thing to store,
  because the code shows what was chosen and never what was ruled out.
- A non-obvious constraint surfaces ("this must stay synchronous because the
  caller holds a lock").
- The user states a preference about how they want things done.

Do not record what the code or git history already says. "Added a retry to
`fetch_user`" is noise; "retries are capped at 3 because the upstream rate
limiter bans on the 4th" is worth keeping.

**Anchor it.** Pass `anchor_qnames` or `anchor_paths` so the note surfaces when
that code comes up again. An unanchored decision is one nobody finds. Anchors
key off qualified names, so they survive re-indexing.

**Scope it.** `scope="project"` for anything about this codebase.
`scope="global"` for how the user likes to work and for lessons that transfer —
those apply in every repository.

## Retrieving it

- `why(target)` — what was recorded about this symbol or file. Call it before
  changing code that looks odd, and when asked why something is the way it is.
- `recall(query)` — search across decisions, preferences, and gotchas.
- `recall(query, scope="everywhere")` — search every project ever indexed. Use
  it when a problem feels familiar; the answer may be in a different repository.
- `session_context()` — standing preferences plus this project's decisions.
  Injected automatically at session start, so call it manually only after
  a compaction or when you need it refreshed.

## Superseding rather than deleting

When a decision is revised, store the new one and archive the old with
`forget` — do not delete it. That a thing was once believed is part of the
record, and it stops the same rejected approach being proposed again.
