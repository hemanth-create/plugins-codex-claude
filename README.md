# Recall

Persistent code and decision memory for AI coding agents.

Recall indexes your codebases into a queryable graph **and** remembers the things
a graph cannot hold — why you chose this design, what you already tried and
rejected, how you like code written. It exposes both over MCP, so Claude Code,
Codex, Cursor, or anything else that speaks the protocol can ask instead of
grepping.

## Why not just read the files?

Reading files to answer "what calls this?" costs thousands of tokens and misses
call sites in files the agent never opened. Recall parses once and answers from
an index, so structural questions cost a few hundred tokens and are complete.

## What makes it different

Two design choices separate Recall from a code indexer and from a notes file:

**One database, every project.** Everything you index lives in a single SQLite
database keyed by project. A memory stored without a project is *global*: it
applies everywhere. That is what lets a fix you worked out in one repository
surface while you are working in another, and what makes preferences stick
without repeating yourself every session.

**Memories anchor to code.** A decision is not a floating note — it attaches to
`src/auth/session.py::refresh_token`. Open that function and the reasoning comes
with it. Anchors are stored by *qualified name*, not row id, so they survive
re-indexing.

## Status

Early. The indexer, graph queries, and memory store work. The MCP server and
Claude Code plugin are in progress.

## Layout

```
src/recall/
├── config.py          paths and tunables
├── db.py              SQLite schema, migrations, identifier tokenising
├── index/
│   ├── discover.py    file walk, .gitignore/.recallignore, hashing
│   ├── languages.py   per-language node-type tables
│   ├── parse.py       generic tree-sitter walker -> definitions + edges
│   └── pipeline.py    discover -> parse -> store -> resolve
├── graph/query.py     search, trace, impact, architecture, dead code
└── memory/store.py    decisions, preferences, conventions, anchors
```

## Language support

Parsing is driven by [`tree-sitter-language-pack`][pack] (306 bundled grammars)
and a per-language table of node types rather than hand-written queries per
language. Tuned languages get the best results; untuned grammars still yield
definitions through the shared defaults, and adding a language is a dict entry.

[pack]: https://pypi.org/project/tree-sitter-language-pack/

## Call resolution is honest about itself

There is no type inference here, so calls are resolved by name with a confidence
score attached to every edge:

| Confidence | Meaning |
| --- | --- |
| 1.0 | `self.foo` matched to a method on the caller's own class |
| 0.9 | the name is unique across the project |
| 0.6 | several candidates, one in the caller's file |
| unresolved | kept as a text hint, never guessed at |

You can tell a fact from a guess, which matters more than a higher hit rate.

## Development

```bash
uv venv
uv pip install --python .venv/bin/python -e .
.venv/bin/python -m pytest
```

State lives in `~/.recall/recall.db`. Override with `RECALL_HOME` or `RECALL_DB`.

## Prior art

The code-graph half is modelled on
[codebase-memory-mcp](https://github.com/DeusData/codebase-memory-mcp), which
does this in C with vendored grammars and an embedded type resolver. Recall
trades that depth for a much smaller Python codebase you can extend in an
afternoon, and adds the memory layer on top.

## License

MIT
