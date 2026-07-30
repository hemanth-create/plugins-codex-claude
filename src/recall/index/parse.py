"""Turn one source file into definitions and relationships.

The walker is generic: it is driven entirely by the :class:`LangSpec` tables, so
it behaves sensibly on grammars nobody has tuned yet instead of returning
nothing.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import lru_cache

from tree_sitter import Node
from tree_sitter_language_pack import get_parser

from .languages import (
    KIND_METHOD,
    KIND_MODULE,
    LangSpec,
    spec_for,
)

MAX_DEPTH = 240
MAX_SIGNATURE = 200
MAX_DOCSTRING = 600

#: Node types that carry an identifier we would accept as a definition name.
#: The spellings vary more than you would expect -- Kotlin and Swift use
#: `simple_identifier`, Zig shouts `IDENTIFIER`, Haskell says `variable`, and
#: Lua names a method with the whole `M.load` dot expression. Every one of these
#: was found by dumping real trees; a grammar whose name node is missing here
#: yields no definitions at all, silently.
_NAME_TYPES = frozenset(
    {
        "identifier",
        "type_identifier",
        "field_identifier",
        "constant",
        "property_identifier",
        "word",
        "name",
        "scoped_identifier",
        "qualified_identifier",
        "dotted_name",
        "simple_identifier",
        "IDENTIFIER",
        "variable",
        "dot_index_expression",
        "object_identifier",
        "alias",
        "variable_name",
    }
)

#: Fields consulted, in order, when looking for a definition's name.
_NAME_FIELDS = ("name", "type", "declarator", "path", "alias", "function")

#: Values of a variable declarator that make it a function definition.
_FUNCTION_VALUES = frozenset(
    {"arrow_function", "function_expression", "function", "function_definition"}
)


@dataclass(slots=True)
class RawNode:
    kind: str
    name: str
    qname: str
    signature: str
    docstring: str
    start_line: int
    end_line: int
    parent: int  # index into the file's node list, -1 for the module node


@dataclass(slots=True)
class RawEdge:
    src: int  # index into the file's node list
    kind: str  # CALLS | IMPORTS | INHERITS
    target: str  # raw text of the target as written
    line: int


@dataclass(slots=True)
class FileParse:
    nodes: list[RawNode] = field(default_factory=list)
    edges: list[RawEdge] = field(default_factory=list)
    error: str = ""


@lru_cache(maxsize=64)
def _parser(language: str):
    return get_parser(language)  # type: ignore[arg-type]


def _text(node: Node | None) -> str:
    if node is None or node.text is None:
        return ""
    return node.text.decode("utf-8", errors="replace")


def _module_qname(rel_path: str, sep: str) -> str:
    stem = rel_path.rsplit(".", 1)[0] if "." in rel_path.rsplit("/", 1)[-1] else rel_path
    return stem.replace("/", sep)


def _find_name(node: Node) -> Node | None:
    """Locate the identifier naming a definition.

    Tries the ``name`` field first, then a couple of language-specific fields,
    then falls back to the first identifier-ish child. C-style grammars bury the
    name inside nested declarators, so those are unwrapped.
    """
    for field_name in _NAME_FIELDS:
        candidate = node.child_by_field_name(field_name)
        if candidate is None:
            continue
        if candidate.type in _NAME_TYPES:
            return candidate
        # Unwrap declarator chains: function_declarator -> pointer_declarator -> identifier
        seen = 0
        cursor = candidate
        while cursor is not None and seen < 8:
            if cursor.type in _NAME_TYPES:
                return cursor
            inner = cursor.child_by_field_name("declarator") or cursor.child_by_field_name(
                "name"
            )
            if inner is None:
                for child in cursor.named_children:
                    if child.type in _NAME_TYPES:
                        return child
                break
            cursor = inner
            seen += 1

    for child in node.named_children:
        if child.type in _NAME_TYPES:
            return child
    return None


def _signature(node: Node, source: bytes) -> str:
    body = node.child_by_field_name("body")
    end = body.start_byte if body is not None else node.end_byte
    raw = source[node.start_byte : min(end, node.start_byte + MAX_SIGNATURE * 2)]
    text = raw.decode("utf-8", errors="replace")
    collapsed = " ".join(text.split())
    return collapsed[:MAX_SIGNATURE]


def _docstring(node: Node, spec: LangSpec) -> str:
    if spec.docstring_style != "python":
        return ""
    body = node.child_by_field_name("body")
    if body is None or not body.named_children:
        return ""
    first = body.named_children[0]
    if first.type != "expression_statement" or not first.named_children:
        return ""
    literal = first.named_children[0]
    if literal.type not in {"string", "concatenated_string"}:
        return ""
    return " ".join(_text(literal).strip("\"'").split())[:MAX_DOCSTRING]


def _keyword_kind(node: Node, spec: LangSpec) -> str | None:
    """Refine a kind from the declaration's leading keyword.

    Some grammars reuse one node type for several constructs: Swift parses
    `struct`, `enum`, and `actor` all as `class_declaration`, and Kotlin does the
    same for `interface`. Without this everything in those languages is reported
    as a class, which is worse than useless when filtering a search by kind.
    """
    if not spec.keyword_kinds or not node.children:
        return None
    return spec.keyword_kinds.get(node.children[0].type)


def _call_signature(node: Node) -> Node | None:
    """The argument holding a call-shaped definition's own name and parameters."""
    args = node.child_by_field_name("arguments")
    if args is None:
        # Elixir exposes the argument list as a plain child, not a named field.
        args = next((c for c in node.named_children if c.type == "arguments"), None)
    if args is None or not args.named_children:
        return None
    return args.named_children[0]


def _call_def_name(node: Node, spec: LangSpec) -> str:
    """Extract the name from a definition written as a call.

    Elixir has no distinct definition node -- `def load(k)` is a call to `def`
    whose first argument is itself a call to `load`. The name is one level
    deeper than anywhere else.
    """
    first = _call_signature(node)
    if first is None:
        return ""
    if first.type in _NAME_TYPES:
        return _text(first)
    inner = first.child_by_field_name(spec.callee_field) or first.child_by_field_name(
        "function"
    )
    if inner is not None:
        return _text(inner)
    for child in first.named_children:
        if child.type in _NAME_TYPES:
            return _text(child)
    return ""


def _declarator_function(node: Node) -> bool:
    """True for ``const handler = () => {}`` style definitions."""
    if node.type != "variable_declarator":
        return False
    value = node.child_by_field_name("value")
    return value is not None and value.type in _FUNCTION_VALUES


#: Expressions that read as "member of something": ``a.b``, ``a::b``, ``a->b``.
_MEMBER_TYPES = frozenset(
    {
        "attribute",
        "member_expression",
        "field_expression",
        "selector_expression",
        "scoped_identifier",
        "qualified_identifier",
        "navigation_expression",
        "scoped_type_identifier",
        "member_access_expression",
        # PHP puts the receiver and the method name on the call node itself
        # rather than in a separate callee node.
        "member_call_expression",
        "nullsafe_member_call_expression",
        "scoped_call_expression",
    }
)

_OBJECT_FIELDS = ("object", "value", "operand", "path", "scope", "argument", "record")
_PROPERTY_FIELDS = ("attribute", "property", "field", "name", "selector")


def _callee_path(node: Node | None, depth: int = 0) -> str:
    """Build the dotted path a call refers to, straight from the tree.

    Reading this off the AST rather than slicing the call's source text matters
    for chained calls: in ``load(x).parse()`` the callee is ``parse`` on a value
    produced at runtime, not ``load``. A receiver we cannot name statically
    becomes ``?``, which keeps the target dotted so it can only ever match a
    qualified-name suffix -- never a bare project function that happens to share
    the method's name.
    """
    if node is None or depth > 12:
        return ""
    if node.type in _NAME_TYPES:
        # PHP spells the receiver `$this`; normalising it to `this` lets the
        # resolver treat it as a call on the caller's own class, which is both
        # correct and far more reliable than matching a bare method name.
        return _text(node).lstrip("$")
    if node.type in _MEMBER_TYPES:
        obj = next(
            (node.child_by_field_name(f) for f in _OBJECT_FIELDS
             if node.child_by_field_name(f) is not None),
            None,
        )
        prop = next(
            (node.child_by_field_name(f) for f in _PROPERTY_FIELDS
             if node.child_by_field_name(f) is not None),
            None,
        )
        right = _callee_path(prop, depth + 1) if prop is not None else ""
        if obj is None:
            return right
        left = _callee_path(obj, depth + 1)
        if not left:
            left = "?"  # dynamic receiver: call result, subscript, literal
        return f"{left}.{right}" if right else left
    return ""


def _callee_text(node: Node, spec: LangSpec) -> str:
    # Member-call forms keep the receiver and the method name on the call node
    # itself, so there is no separate callee child to look up.
    if node.child_by_field_name("object") is not None:
        direct = _callee_path(node)
        if direct:
            return direct

    callee = node.child_by_field_name(spec.callee_field)
    if callee is None:
        callee = node.child_by_field_name("function") or node.child_by_field_name("name")
    if callee is None and node.named_children:
        callee = node.named_children[0]

    # Curried application nests: Haskell's `f a b` is apply(apply(f, a), b), so
    # the callee of the outer node is another call. Descend to the real name.
    seen = 0
    while callee is not None and callee.type in spec.calls and seen < 8:
        inner = (
            callee.child_by_field_name(spec.callee_field)
            or callee.child_by_field_name("function")
            or (callee.named_children[0] if callee.named_children else None)
        )
        if inner is None:
            break
        callee = inner
        seen += 1

    path = _callee_path(callee)
    if path:
        return path
    # Unknown callee shape: fall back to source text, minus any argument list.
    return " ".join(_text(callee).split()).split("(", 1)[0]


def parse_file(source: bytes, rel_path: str, language: str) -> FileParse:
    """Extract definitions and relationships from one file."""
    result = FileParse()
    spec = spec_for(language)
    try:
        tree = _parser(language).parse(source)
    except Exception as exc:  # a missing or broken grammar must not kill the run
        result.error = f"parse failed: {exc}"
        return result

    def_kinds = spec.def_kinds()
    module_name = rel_path.rsplit("/", 1)[-1]
    result.nodes.append(
        RawNode(
            kind=KIND_MODULE,
            name=module_name,
            qname=_module_qname(rel_path, spec.sep),
            signature="",
            docstring="",
            start_line=1,
            end_line=max(1, source.count(b"\n") + 1),
            parent=-1,
        )
    )

    #: Node ids whose subtree the walker must not visit, populated as it goes.
    suppressed: set[int] = set()

    def add_node(child: Node, kind: str, name: str, scope: int) -> int:
        parent_qname = result.nodes[scope].qname
        qname = f"{parent_qname}{spec.sep}{name}" if parent_qname else name
        result.nodes.append(
            RawNode(
                kind=kind,
                name=name,
                qname=qname,
                signature=_signature(child, source),
                docstring=_docstring(child, spec),
                start_line=child.start_point[0] + 1,
                end_line=child.end_point[0] + 1,
                parent=scope,
            )
        )
        index = len(result.nodes) - 1

        bases = child.child_by_field_name("superclasses") or child.child_by_field_name(
            "interfaces"
        )
        if bases is not None:
            for base in bases.named_children:
                base_name = " ".join(_text(base).split())
                if base_name:
                    result.edges.append(
                        RawEdge(
                            src=index,
                            kind="INHERITS",
                            target=base_name[:200],
                            line=child.start_point[0] + 1,
                        )
                    )
        return index

    def walk(node: Node, scope: int, scope_type: str, depth: int) -> None:
        if depth > MAX_DEPTH:
            return
        for child in node.named_children:
            ntype = child.type

            if ntype in spec.skip or child.id in suppressed:
                continue

            if ntype in spec.passthrough:
                walk(child, scope, scope_type, depth + 1)
                continue

            if ntype in spec.imports:
                result.edges.append(
                    RawEdge(
                        src=0,
                        kind="IMPORTS",
                        target=" ".join(_text(child).split())[:200],
                        line=child.start_point[0] + 1,
                    )
                )
                walk(child, scope, scope_type, depth + 1)
                continue

            if ntype in spec.calls:
                target = _callee_text(child, spec)

                # A call that is really a definition (Elixir's def/defmodule).
                declared = spec.call_defs.get(target) if spec.call_defs else None
                if declared is not None:
                    name = _call_def_name(child, spec)
                    if name:
                        index = add_node(child, declared, name, scope)
                        # The definition's own signature sits in the argument
                        # list; walking it would record the function as calling
                        # itself. Suppress just that node -- Elixir's `do:`
                        # shorthand keeps the body in the same argument list.
                        signature = _call_signature(child)
                        if signature is not None:
                            suppressed.add(signature.id)
                        walk(child, index, ntype, depth + 1)
                        continue

                if target:
                    result.edges.append(
                        RawEdge(
                            src=scope,
                            kind="CALLS",
                            target=target[:200],
                            line=child.start_point[0] + 1,
                        )
                    )
                walk(child, scope, scope_type, depth + 1)
                continue

            kind = def_kinds.get(ntype)
            if kind is None and _declarator_function(child):
                kind = "function"
            if kind is None:
                walk(child, scope, scope_type, depth + 1)
                continue

            name_node = _find_name(child)
            name = _text(name_node)
            if not name:
                walk(child, scope, scope_type, depth + 1)
                continue

            kind = _keyword_kind(child, spec) or kind
            if kind == "function" and scope_type in spec.method_scopes:
                kind = KIND_METHOD

            index = add_node(child, kind, name, scope)
            walk(child, index, ntype, depth + 1)

    walk(tree.root_node, 0, "", 0)
    return result
