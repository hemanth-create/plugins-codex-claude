---
description: Show what Recall has indexed and remembered for this project
---

Report the current state of Recall for this working directory.

1. Call `list_projects` to see what is indexed.
2. Call `session_context` for this project's memory and shape.
3. If the working directory is not covered by an indexed project, say so and
   offer to run `index_project`.

Present it compactly:

- Which project covers this directory, its size, and when it was last indexed.
- Standing global preferences, if any.
- Recorded decisions, conventions, and gotchas for this project, with their
  anchors.
- Anything that looks stale — an index older than the most recent commit, or
  memories anchored to qualified names that `search_code` no longer finds.

Do not dump the whole database. If there are more than a dozen memories,
summarise by kind and show the highest-importance ones.
