"""Extraction across every tuned grammar.

Each case below was verified by dumping the real syntax tree, not by guessing at
node names. That matters because the failure mode is silent: a grammar whose
name node the walker does not recognise yields zero definitions and no error, so
a language can look supported while indexing nothing.
"""

from __future__ import annotations

import pytest

from recall.index.languages import EXTENSIONS, language_for_path, spec_for
from recall.index.parse import parse_file

# (language, filename, source, expected (kind, name) pairs, expected call targets)
CASES = [
    (
        "python",
        "m.py",
        '''
import os
class Store:
    def load(self, k):
        return self.helper(k)
    def helper(self, k):
        return os.environ.get(k)
def top(x):
    return x
''',
        {("class", "Store"), ("method", "load"), ("method", "helper"), ("function", "top")},
        {"self.helper", "os.environ.get"},
    ),
    (
        "go",
        "m.go",
        '''
package main
import "fmt"
type Store struct { name string }
func (s *Store) Load(k string) error { return helper(k) }
func helper(k string) error { fmt.Println(k); return nil }
''',
        {("type", "Store"), ("method", "Load"), ("function", "helper")},
        {"helper", "fmt.Println"},
    ),
    (
        "rust",
        "m.rs",
        '''
pub struct Store { name: String }
pub trait Reader { fn read(&self) -> bool; }
pub enum Mode { Fast }
impl Store { pub fn load(&self, k: &str) -> bool { helper(k) } }
fn helper(k: &str) -> bool { true }
''',
        {
            ("struct", "Store"),
            ("trait", "Reader"),
            ("enum", "Mode"),
            ("method", "load"),
            ("function", "helper"),
        },
        {"helper"},
    ),
    (
        "java",
        "M.java",
        '''
public class Store {
    public boolean load(String k) { return helper(k); }
    private boolean helper(String k) { return true; }
}
interface Reader { boolean read(); }
enum Mode { FAST }
''',
        {
            ("class", "Store"),
            ("method", "load"),
            ("method", "helper"),
            ("interface", "Reader"),
            ("enum", "Mode"),
        },
        {"helper"},
    ),
    (
        # The extension used to map to a grammar name that does not exist, so
        # every C# file failed to parse.
        "csharp",
        "M.cs",
        '''
public class Store {
    public bool Load(string k) { return Helper(k); }
    private bool Helper(string k) => true;
}
public interface IReader { bool Read(); }
''',
        {("class", "Store"), ("method", "Load"), ("method", "Helper"), ("interface", "IReader")},
        {"Helper"},
    ),
    (
        "typescript",
        "m.ts",
        '''
export class Store {
  load(k: string): boolean { return helper(k); }
}
export interface Reader { read(): boolean }
export function helper(k: string): boolean { return true; }
const handler = async (): Promise<void> => {};
type Alias = string;
''',
        {
            ("class", "Store"),
            ("method", "load"),
            ("interface", "Reader"),
            ("function", "helper"),
            ("function", "handler"),
            ("type", "Alias"),
        },
        {"helper"},
    ),
    (
        "tsx",
        "m.tsx",
        '''
export function Widget({ label }: { label: string }) {
  return <div>{format(label)}</div>;
}
export function format(s: string): string { return s.trim(); }
''',
        {("function", "Widget"), ("function", "format")},
        {"format"},
    ),
    (
        # Kotlin routes interfaces through class_declaration; only the leading
        # keyword distinguishes them.
        "kotlin",
        "M.kt",
        '''
class Store(val name: String) { fun load(k: String): Boolean = helper(k) }
interface Reader { fun read(): Boolean }
fun helper(k: String): Boolean = true
''',
        {
            ("class", "Store"),
            ("method", "load"),
            ("interface", "Reader"),
            ("function", "helper"),
        },
        {"helper"},
    ),
    (
        # Swift funnels struct, enum, and actor through class_declaration too.
        "swift",
        "M.swift",
        '''
class Store { func load(_ k: String) -> Bool { return helper(k) } }
protocol Reader { func read() -> Bool }
struct Config { let path: String }
enum Mode { case fast }
func helper(_ k: String) -> Bool { return true }
''',
        {
            ("class", "Store"),
            ("method", "load"),
            ("interface", "Reader"),
            ("struct", "Config"),
            ("enum", "Mode"),
            ("function", "helper"),
        },
        {"helper"},
    ),
    (
        "scala",
        "M.scala",
        '''
class Store(n: String) { def load(k: String): Boolean = helper(k) }
trait Reader { def read(): Boolean }
object Main { def helper(k: String): Boolean = true }
''',
        {("class", "Store"), ("method", "load"), ("trait", "Reader"), ("class", "Main")},
        {"helper"},
    ),
    (
        "ruby",
        "m.rb",
        '''
module App
  class Store
    def load(k)
      helper(k)
    end
  end
end
''',
        {("module", "App"), ("class", "Store"), ("method", "load")},
        {"helper"},
    ),
    (
        "php",
        "m.php",
        '''<?php
class Store {
    public function load($k) { return $this->helper($k); }
    private function helper($k) { return true; }
}
function topLevel($x) { return $x; }
''',
        {("class", "Store"), ("method", "load"), ("method", "helper"), ("function", "topLevel")},
        {"this.helper"},
    ),
    (
        "c",
        "m.c",
        '''
struct Store { char *name; };
enum Mode { FAST };
static int helper(int x) { return x * 2; }
int load(int k) { return helper(k); }
''',
        {("struct", "Store"), ("enum", "Mode"), ("function", "helper"), ("function", "load")},
        {"helper"},
    ),
    (
        # Elixir has no definition node: def/defp/defmodule are function calls.
        "elixir",
        "m.ex",
        '''
defmodule App.Store do
  def load(k), do: helper(k)
  defp helper(k), do: k
end
''',
        {("module", "App.Store"), ("function", "load"), ("function", "helper")},
        {"helper"},
    ),
    (
        # Haskell's type signature holds a node literally typed `function`.
        "haskell",
        "M.hs",
        '''
data Store = Store { name :: String }
helper :: Int -> Int
helper x = x * 2
load :: Int -> Int
load k = helper k
''',
        {("type", "Store"), ("function", "helper"), ("function", "load")},
        {"helper"},
    ),
    (
        "lua",
        "m.lua",
        '''
local M = {}
function M.load(k) return helper(k) end
function helper(k) return k end
''',
        {("function", "M.load"), ("function", "helper")},
        {"helper"},
    ),
    (
        "bash",
        "m.sh",
        '''
helper() { echo "$1"; }
function load() { helper "$1"; }
''',
        {("function", "helper"), ("function", "load")},
        {"helper"},
    ),
    (
        # Zig names functions through a `function` field on a CAPS node type.
        "zig",
        "m.zig",
        '''
pub fn load(k: u8) bool { return helper(k); }
fn helper(k: u8) bool { return true; }
''',
        {("function", "load"), ("function", "helper")},
        set(),  # SuffixExpr doubles as field access; see test below
    ),
]


@pytest.mark.parametrize("lang,path,source,expected_defs,expected_calls", CASES)
def test_definitions_and_calls(lang, path, source, expected_defs, expected_calls):
    result = parse_file(source.encode(), path, lang)
    assert not result.error, result.error

    found = {(n.kind, n.name) for n in result.nodes[1:]}
    assert expected_defs <= found, f"{lang}: missing {expected_defs - found}"

    targets = {e.target for e in result.edges if e.kind == "CALLS"}
    assert expected_calls <= targets, f"{lang}: missing calls {expected_calls - targets}"


@pytest.mark.parametrize("lang,path,source,_defs,_calls", CASES)
def test_a_module_node_is_always_produced(lang, path, source, _defs, _calls):
    result = parse_file(source.encode(), path, lang)
    assert result.nodes
    assert result.nodes[0].kind == "module"


def test_no_definition_is_left_unnamed():
    for lang, path, source, _d, _c in CASES:
        result = parse_file(source.encode(), path, lang)
        for node in result.nodes:
            assert node.name, f"{lang} produced an unnamed {node.kind}"
            assert node.qname, f"{lang} produced a {node.kind} with no qualified name"


def test_elixir_definition_does_not_call_itself():
    """`def load(k), do: ...` must not record `load` calling `load`."""
    result = parse_file(
        b"defmodule A do\n  def load(k), do: helper(k)\nend\n", "m.ex", "elixir"
    )
    by_index = {i: n for i, n in enumerate(result.nodes)}
    for edge in result.edges:
        if edge.kind == "CALLS":
            assert edge.target != by_index[edge.src].name


def test_haskell_type_signature_is_not_a_definition():
    """`helper :: Int -> Int` must not yield a function named after its type."""
    result = parse_file(b"helper :: Int -> Int\nhelper x = x\n", "M.hs", "haskell")
    names = {n.name for n in result.nodes[1:]}
    assert "helper" in names
    assert "Int" not in names


def test_zig_calls_are_deliberately_unresolved():
    """Zig's SuffixExpr covers calls and field access alike.

    Recording it as a call would manufacture edges for every `a.b`, so Zig is
    definition-only. This test exists so the tradeoff is visible rather than
    looking like an oversight.
    """
    result = parse_file(b"fn a() u8 { return b(); }\nfn b() u8 { return 1; }\n", "m.zig", "zig")
    assert {n.name for n in result.nodes[1:]} == {"a", "b"}
    assert not [e for e in result.edges if e.kind == "CALLS"]


def test_every_mapped_extension_resolves_to_a_loadable_grammar():
    """A typo in the extension table makes every file of that type fail to parse."""
    from tree_sitter_language_pack import get_parser

    for ext, lang in EXTENSIONS.items():
        try:
            get_parser(lang)
        except Exception as exc:  # pragma: no cover - only fires on a bad mapping
            pytest.fail(f"{ext} -> {lang!r} is not a loadable grammar: {exc}")


def test_extension_lookup():
    assert language_for_path("src/app/main.tsx") == "tsx"
    assert language_for_path("Foo.cs") == "csharp"
    assert language_for_path("notes.rst") is None


def test_unknown_language_falls_back_to_the_shared_tables():
    """An untuned grammar still gets the common definition types."""
    spec = spec_for("some-language-nobody-tuned")
    assert spec.def_kinds()["function_definition"] == "function"


def test_a_broken_grammar_does_not_raise():
    result = parse_file(b"x = 1", "m.py", "no-such-language")
    assert result.error
    assert result.nodes == []
