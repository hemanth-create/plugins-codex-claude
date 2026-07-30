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

## Install

```bash
uv venv && uv pip install --python .venv/bin/python -e .
```

### As a Claude Code plugin (recommended)

The plugin bundles the MCP server and adds the hooks that make it automatic.

```bash
claude plugin validate ./plugin   # optional sanity check
```

Then add this repository as a plugin source and enable `recall`. There is
nothing else to set up:

- **First session in a project** — it indexes automatically, provided the
  directory has a project marker (`.git`, `pyproject.toml`, `package.json`, …)
  and fewer than 2000 indexable files. Neither guard is decoration: the first
  keeps a session started in your home directory from walking all of it, the
  second keeps a monorepo from stalling a session start. Anything larger asks
  you to run `index_project` once. Disable with `RECALL_NO_AUTO_INDEX=1`.
- **Every session** — injects your standing preferences and this project's
  recorded decisions before the first prompt, refreshing a stale index on the way.
- **After every edit** — re-indexes in the background, so later answers reflect
  what just changed.

Three commands: `/recall <query>`, `/remember <thing>`, `/recall-status`.

### As a plain MCP server

Works with anything that speaks MCP — Codex, Cursor, Windsurf:

```json
{
  "mcpServers": {
    "recall": { "command": "recall-mcp" }
  }
}
```

### From the shell

```bash
recall index .
recall search handler --kind function
recall trace src.app.login --direction callers
recall remember "Rejected JWT rotation" --kind decision \
  --body "Clients cannot retry, so rotation would strand them." \
  --anchor src.auth.session.refresh
recall why src.auth.session.refresh
```

## The 13 MCP tools

| | |
| --- | --- |
| `index_project` `list_projects` | Build and inspect the index |
| `search_code` `trace_calls` `get_snippet` | Find and read definitions |
| `impact_of_change` `get_architecture` `find_dead_code` | Reason about the whole |
| `remember` `recall` `why` `forget` | Store and retrieve knowledge |
| `session_context` | Preferences plus this project's decisions |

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
├── memory/store.py    decisions, preferences, conventions, anchors
├── mcp_server.py      13 tools over stdio
├── hooks.py           Claude Code session-start and refresh handlers
└── cli.py             everything above, from a terminal

plugin/
├── .claude-plugin/plugin.json
├── .mcp.json          bundles the MCP server
├── hooks/hooks.json   SessionStart injection, PostToolUse refresh
├── skills/recall/     when to query, when to record
├── commands/          /recall, /remember, /recall-status
└── scripts/           interpreter resolution
```

## Language support

Parsing is driven by [`tree-sitter-language-pack`][pack] (306 bundled grammars)
and a per-language table of node types rather than hand-written queries per
language. Adding a language is a dict entry.

These are verified by a test corpus that asserts on the exact definitions and
call edges extracted, because the failure mode is silent — a grammar whose name
node the walker does not recognise yields zero definitions and no error:

| | Definitions | Calls |
| --- | :---: | :---: |
| Python, TypeScript, TSX, JavaScript | ✅ | ✅ |
| Go, Rust, Java, C#, C, C++ | ✅ | ✅ |
| Ruby, PHP, Kotlin, Swift, Scala | ✅ | ✅ |
| Elixir, Haskell, Lua, Bash | ✅ | ✅ |
| Zig | ✅ | — |

Zig is definition-only on purpose. Its `SuffixExpr` node covers function calls
and field access alike, so recording it as a call would invent an edge for every
`a.b`. Same principle as the resolver: a lower hit rate you can trust beats a
higher one you cannot.

Grammars outside this list still yield definitions through the shared node-type
tables — they are just untested.

Three quirks worth knowing about, all found by dumping real syntax trees rather
than assuming:

- Swift routes `struct`, `enum`, `protocol`, and `actor` through one
  `class_declaration` node; Kotlin does the same for `interface`. The leading
  keyword is what distinguishes them.
- Elixir has no definition node at all — `def`, `defp`, and `defmodule` are
  function calls whose first argument holds the name.
- Haskell's type signature contains a node literally typed `function`, which
  would otherwise be recorded as a definition named after the return type.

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
The plugin's launcher script finds an interpreter that can import `recall`; set
`RECALL_PYTHON` to point it at a specific one.

## Prior art

The code-graph half is modelled on
[codebase-memory-mcp](https://github.com/DeusData/codebase-memory-mcp), which
does this in C with vendored grammars and an embedded type resolver. Recall
trades that depth for a much smaller Python codebase you can extend in an
afternoon, and adds the memory layer on top.

## License

MIT
