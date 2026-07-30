"""Language registry.

Tree-sitter grammars are independent projects, but they converge hard on naming:
a function is nearly always some ``function_*`` node with a ``name`` field, a
call is a ``call``/``call_expression``. That regularity means one generic walker
plus a small per-language table covers a large fraction of the 306 bundled
grammars, and supporting a new language is a data change rather than a new set
of hand-written queries.
"""

from __future__ import annotations

from dataclasses import dataclass, field

# Structural kinds we record. Anything not in here is ignored by the extractor.
KIND_MODULE = "module"
KIND_CLASS = "class"
KIND_FUNCTION = "function"
KIND_METHOD = "method"
KIND_INTERFACE = "interface"
KIND_STRUCT = "struct"
KIND_ENUM = "enum"
KIND_TYPE = "type"
KIND_TRAIT = "trait"
KIND_IMPL = "impl"

#: Node types that introduce a definition, mapped to our kind vocabulary.
#: Shared across grammars; per-language specs extend or override it.
COMMON_DEFS: dict[str, str] = {
    "function_definition": KIND_FUNCTION,
    "function_declaration": KIND_FUNCTION,
    "function_item": KIND_FUNCTION,
    "function_signature": KIND_FUNCTION,
    "generator_function_declaration": KIND_FUNCTION,
    "method_definition": KIND_METHOD,
    "method_declaration": KIND_METHOD,
    "method_signature": KIND_METHOD,
    "class_definition": KIND_CLASS,
    "class_declaration": KIND_CLASS,
    "class_specifier": KIND_CLASS,
    "interface_declaration": KIND_INTERFACE,
    "struct_item": KIND_STRUCT,
    "struct_specifier": KIND_STRUCT,
    "struct_declaration": KIND_STRUCT,
    "enum_item": KIND_ENUM,
    "enum_declaration": KIND_ENUM,
    "enum_specifier": KIND_ENUM,
    "trait_item": KIND_TRAIT,
    "impl_item": KIND_IMPL,
    "type_alias_declaration": KIND_TYPE,
    "type_item": KIND_TYPE,
    "type_declaration": KIND_TYPE,
}

COMMON_CALLS: tuple[str, ...] = (
    "call",
    "call_expression",
    "function_call",
    "function_call_expression",
    "method_invocation",
    "invocation_expression",
    "macro_invocation",
)

COMMON_IMPORTS: tuple[str, ...] = (
    "import_statement",
    "import_from_statement",
    "import_declaration",
    "import_spec",
    "use_declaration",
    "preproc_include",
    "using_directive",
    "require_statement",
)


@dataclass(frozen=True)
class LangSpec:
    """How to read one language's syntax tree."""

    name: str
    #: Node types that introduce definitions, merged over COMMON_DEFS.
    defs: dict[str, str] = field(default_factory=dict)
    calls: tuple[str, ...] = COMMON_CALLS
    imports: tuple[str, ...] = COMMON_IMPORTS
    #: Node types that are transparent wrappers around a definition
    #: (Python's ``decorated_definition``, TS's ``export_statement``).
    passthrough: tuple[str, ...] = ()
    #: Subtrees not to walk at all. Haskell's ``signature`` holds a type
    #: expression whose node type is ``function``, which would otherwise be
    #: recorded as a definition named after the return type.
    skip: tuple[str, ...] = ()
    #: Field name holding the callee inside a call node.
    callee_field: str = "function"
    #: Node types whose immediate function children are methods, not functions.
    method_scopes: tuple[str, ...] = (
        "class_definition",
        "class_declaration",
        "class_specifier",
        "impl_item",
        "trait_item",
        "interface_declaration",
    )
    #: Set when a docstring is the first string expression in the body.
    docstring_style: str = ""  # "" | "python" | "jsdoc"
    #: Separator used when building qualified names.
    sep: str = "."
    #: Leading keyword -> kind, for grammars that reuse one node type across
    #: several constructs (Swift's class_declaration covers struct and enum).
    keyword_kinds: dict[str, str] = field(default_factory=dict)
    #: Callee name -> kind, for grammars where definitions are calls (Elixir).
    call_defs: dict[str, str] = field(default_factory=dict)

    def def_kinds(self) -> dict[str, str]:
        merged = dict(COMMON_DEFS)
        merged.update(self.defs)
        return merged


_SPECS: dict[str, LangSpec] = {
    "python": LangSpec(
        name="python",
        passthrough=("decorated_definition",),
        docstring_style="python",
    ),
    "javascript": LangSpec(
        name="javascript",
        passthrough=("export_statement",),
        docstring_style="jsdoc",
    ),
    "typescript": LangSpec(
        name="typescript",
        defs={"abstract_class_declaration": KIND_CLASS},
        passthrough=("export_statement", "ambient_declaration"),
        docstring_style="jsdoc",
    ),
    "tsx": LangSpec(
        name="tsx",
        defs={"abstract_class_declaration": KIND_CLASS},
        passthrough=("export_statement", "ambient_declaration"),
        docstring_style="jsdoc",
    ),
    "go": LangSpec(name="go", defs={"type_spec": KIND_TYPE}),
    "rust": LangSpec(name="rust", sep="::"),
    "java": LangSpec(name="java", callee_field="name"),
    "csharp": LangSpec(name="csharp"),
    "c": LangSpec(name="c"),
    "cpp": LangSpec(name="cpp", sep="::"),
    "ruby": LangSpec(
        name="ruby",
        defs={"method": KIND_METHOD, "class": KIND_CLASS, "module": KIND_MODULE},
        method_scopes=("class", "module"),
        sep="::",
    ),
    "php": LangSpec(
        name="php",
        calls=COMMON_CALLS + ("member_call_expression", "scoped_call_expression"),
        sep="\\",
    ),
    "bash": LangSpec(name="bash", calls=COMMON_CALLS + ("command",)),
    "lua": LangSpec(name="lua"),
    # Kotlin and Swift both funnel several constructs through class_declaration;
    # the leading keyword is what tells them apart.
    "kotlin": LangSpec(
        name="kotlin",
        keyword_kinds={"interface": KIND_INTERFACE, "object": KIND_CLASS},
        method_scopes=("class_declaration", "object_declaration"),
    ),
    "swift": LangSpec(
        name="swift",
        defs={
            "protocol_declaration": KIND_INTERFACE,
            "protocol_function_declaration": KIND_METHOD,
        },
        keyword_kinds={
            "struct": KIND_STRUCT,
            "enum": KIND_ENUM,
            "protocol": KIND_INTERFACE,
            "actor": KIND_CLASS,
            "extension": KIND_IMPL,
        },
        method_scopes=("class_declaration", "protocol_declaration"),
    ),
    "scala": LangSpec(
        name="scala",
        defs={
            "class_definition": KIND_CLASS,
            "trait_definition": KIND_TRAIT,
            "object_definition": KIND_CLASS,
            "function_definition": KIND_FUNCTION,
            "function_declaration": KIND_FUNCTION,
            "type_definition": KIND_TYPE,
        },
        method_scopes=("class_definition", "trait_definition", "object_definition"),
    ),
    # Elixir has no definition node at all: def/defp/defmodule are calls.
    "elixir": LangSpec(
        name="elixir",
        callee_field="target",
        call_defs={
            "defmodule": KIND_MODULE,
            "def": KIND_FUNCTION,
            "defp": KIND_FUNCTION,
            "defmacro": KIND_FUNCTION,
            "defstruct": KIND_STRUCT,
            "defprotocol": KIND_INTERFACE,
        },
    ),
    "haskell": LangSpec(
        name="haskell",
        defs={"function": KIND_FUNCTION, "data_type": KIND_TYPE, "class": KIND_CLASS},
        calls=COMMON_CALLS + ("apply",),
        skip=("signature",),
    ),
    "ocaml": LangSpec(name="ocaml"),
    # Zig spells its node types in caps and names functions via a `function` field.
    "zig": LangSpec(name="zig", defs={"FnProto": KIND_FUNCTION}),
}

#: Fallback for grammars we have not tuned. The common tables alone still pull
#: out most definitions.
DEFAULT_SPEC = LangSpec(name="default")


#: Extension to grammar name. Kept explicit rather than guessed: a wrong guess
#: produces a confidently malformed graph, which is worse than no graph.
EXTENSIONS: dict[str, str] = {
    ".py": "python",
    ".pyi": "python",
    ".js": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".jsx": "javascript",
    ".ts": "typescript",
    ".mts": "typescript",
    ".cts": "typescript",
    ".tsx": "tsx",
    ".go": "go",
    ".rs": "rust",
    ".java": "java",
    ".cs": "csharp",
    ".c": "c",
    ".h": "c",
    ".cc": "cpp",
    ".cpp": "cpp",
    ".cxx": "cpp",
    ".hpp": "cpp",
    ".hh": "cpp",
    ".rb": "ruby",
    ".rake": "ruby",
    ".php": "php",
    ".sh": "bash",
    ".bash": "bash",
    ".zsh": "bash",
    ".lua": "lua",
    ".kt": "kotlin",
    ".kts": "kotlin",
    ".swift": "swift",
    ".scala": "scala",
    ".sc": "scala",
    ".ex": "elixir",
    ".exs": "elixir",
    ".hs": "haskell",
    ".ml": "ocaml",
    ".mli": "ocaml",
    ".zig": "zig",
    ".sql": "sql",
    ".proto": "proto",
    ".tf": "hcl",
    ".hcl": "hcl",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".toml": "toml",
    ".json": "json",
    ".md": "markdown",
}

#: Languages we record as files but do not walk for definitions.
DATA_LANGUAGES = frozenset({"yaml", "toml", "json", "markdown"})


def language_for_path(path: str) -> str | None:
    """Grammar name for a file path, or None if unsupported."""
    lowered = path.lower()
    for ext, lang in EXTENSIONS.items():
        if lowered.endswith(ext):
            return lang
    return None


def spec_for(language: str) -> LangSpec:
    return _SPECS.get(language, DEFAULT_SPEC)
