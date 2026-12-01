"""Lossless reader/writer for KiCad s-expression files.

Every node remembers the whitespace that preceded it (``pre``) and every list
remembers the whitespace before its closing bracket (``tail``). Writing a
parsed document back out therefore reproduces the file byte for byte, and an
edit only changes the nodes it touches - the rest of the file keeps KiCad's
own formatting, so diffs stay small and reviewable.

New nodes built with :func:`build` are formatted like KiCad 10 writes them
(tab indentation, one sub-list per line).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterator, Union

__all__ = ["Atom", "SList", "Document", "Q", "parse", "load", "save", "build", "quote", "unquote", "fmt_num"]


# --------------------------------------------------------------------------- nodes

@dataclass(eq=False)
class Atom:
    text: str          # raw token text, including quotes for strings
    pre: str = ""      # whitespace before the token

    @property
    def is_string(self) -> bool:
        return self.text.startswith('"')

    @property
    def value(self) -> str:
        """Token value with string quoting/escaping removed."""
        return unquote(self.text)

    def __repr__(self) -> str:
        return f"Atom({self.text})"


@dataclass(eq=False)
class SList:
    items: list = field(default_factory=list)   # Atom | SList
    pre: str = ""                               # whitespace before '('
    tail: str = ""                              # whitespace before ')'

    # -- navigation ---------------------------------------------------------
    @property
    def head(self) -> str | None:
        if self.items and isinstance(self.items[0], Atom):
            return self.items[0].text
        return None

    def lists(self, head: str | None = None) -> Iterator["SList"]:
        """Direct child lists, optionally only those with the given head keyword."""
        for it in self.items:
            if isinstance(it, SList) and (head is None or it.head == head):
                yield it

    def first(self, head: str) -> "SList | None":
        return next(self.lists(head), None)

    def atoms(self) -> list[Atom]:
        """Atom children after the head keyword."""
        return [it for it in self.items[1:] if isinstance(it, Atom)]

    def values(self) -> list[str]:
        return [a.value for a in self.atoms()]

    def value(self, index: int = 0, default: str | None = None) -> str | None:
        vals = self.values()
        return vals[index] if index < len(vals) else default

    def get(self, head: str, index: int = 0, default: str | None = None) -> str | None:
        """Value of child list ``(head v0 v1 ...)`` at position ``index``."""
        child = self.first(head)
        return child.value(index, default) if child is not None else default

    def walk(self) -> Iterator["SList"]:
        """Depth-first walk over this list and every nested list."""
        stack = [self]
        while stack:
            node = stack.pop()
            yield node
            stack.extend(reversed([it for it in node.items if isinstance(it, SList)]))

    # -- editing --------------------------------------------------------------
    def set_value(self, index: int, value: str | float | int, string: bool | None = None) -> None:
        """Replace the atom at value position ``index`` (0 = first after the head)."""
        atoms = self.atoms()
        atom = atoms[index]
        if string is None:
            string = atom.is_string
        atom.text = quote(str(value)) if string else (fmt_num(value) if isinstance(value, (int, float)) else str(value))

    def remove(self, child: "SList | Atom") -> None:
        """Remove a child node. Keeps the following node's indentation intact."""
        idx = next(i for i, it in enumerate(self.items) if it is child)
        del self.items[idx]

    def newline(self) -> str:
        """Line ending already used around this list ("\\r\\n" on Windows checkouts, else "\\n")."""
        for ws in [self.pre, self.tail, *(it.pre for it in self.items)]:
            if "\r\n" in ws:
                return "\r\n"
            if "\n" in ws:
                return "\n"
        return "\n"

    def insert(self, index: int, child: "SList | Atom", depth: int) -> None:
        """Insert a node built with :func:`build` at ``index``; ``depth`` is this list's depth."""
        nl = self.newline()
        _format(child, depth + 1, nl)
        if isinstance(child, Atom):
            child.pre = " "
        self.items.insert(index, child)
        if isinstance(child, SList) and not self.tail:
            self.tail = nl + "\t" * depth

    def append(self, child: "SList | Atom", depth: int) -> None:
        self.insert(len(self.items), child, depth)

    def __repr__(self) -> str:
        return f"SList({self.head}, {len(self.items)} items)"


Node = Union[Atom, SList]


@dataclass(eq=False)
class Document:
    items: list           # top-level nodes (normally a single list)
    tail: str = ""        # trailing whitespace at end of file

    @property
    def root(self) -> SList:
        for it in self.items:
            if isinstance(it, SList):
                return it
        raise ValueError("document has no top-level list")

    def dumps(self) -> str:
        out: list[str] = []
        for it in self.items:
            _dump(it, out)
        out.append(self.tail)
        return "".join(out)


# --------------------------------------------------------------------------- strings / numbers

class Q(str):
    """Marks a value passed to :func:`build` as a quoted string."""


def quote(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n") + '"'


def unquote(text: str) -> str:
    if not (len(text) >= 2 and text[0] == '"' and text[-1] == '"'):
        return text
    body = text[1:-1]
    if "\\" not in body:
        return body
    out, i = [], 0
    while i < len(body):
        c = body[i]
        if c == "\\" and i + 1 < len(body):
            n = body[i + 1]
            out.append({"n": "\n", "t": "\t", "r": "\r"}.get(n, n))
            i += 2
        else:
            out.append(c)
            i += 1
    return "".join(out)


def fmt_num(x: float | int) -> str:
    """Format a number the way KiCad does (no trailing zeros, no exponent)."""
    if isinstance(x, bool):
        return "yes" if x else "no"
    if isinstance(x, int) or float(x).is_integer():
        return str(int(x))
    s = f"{x:.6f}".rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


# --------------------------------------------------------------------------- parsing

def parse(text: str) -> Document:
    """Parse KiCad s-expression text into a lossless :class:`Document`."""
    top: list = []
    stack: list[SList] = []
    pending_ws = ""
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c in " \t\r\n":
            j = i
            while j < n and text[j] in " \t\r\n":
                j += 1
            pending_ws += text[i:j]
            i = j
            continue
        if c == "(":
            node = SList(pre=pending_ws)
            pending_ws = ""
            (stack[-1].items if stack else top).append(node)
            stack.append(node)
            i += 1
            continue
        if c == ")":
            if not stack:
                raise ValueError(f"unbalanced ')' at offset {i}")
            node = stack.pop()
            node.tail = pending_ws
            pending_ws = ""
            i += 1
            continue
        if c == '"':
            j = i + 1
            while j < n:
                if text[j] == "\\":
                    j += 2
                    continue
                if text[j] == '"':
                    break
                j += 1
            if j >= n:
                raise ValueError(f"unterminated string at offset {i}")
            tok = text[i : j + 1]
            i = j + 1
        else:
            j = i
            while j < n and text[j] not in ' \t\r\n()"':
                j += 1
            tok = text[i:j]
            i = j
        atom = Atom(tok, pending_ws)
        pending_ws = ""
        (stack[-1].items if stack else top).append(atom)
    if stack:
        raise ValueError(f"{len(stack)} unclosed '(' at end of input")
    return Document(top, pending_ws)


def load(path) -> Document:
    with open(path, encoding="utf-8", newline="") as f:
        return parse(f.read())


def save(doc: Document, path) -> None:
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(doc.dumps())


# --------------------------------------------------------------------------- writing

def _dump(node: Node, out: list[str]) -> None:
    # iterative to avoid deep recursion on large boards
    stack: list = [node]
    while stack:
        it = stack.pop()
        if isinstance(it, str):
            out.append(it)
        elif isinstance(it, Atom):
            out.append(it.pre)
            out.append(it.text)
        else:
            out.append(it.pre)
            out.append("(")
            stack.append(it.tail + ")")
            stack.extend(reversed(it.items))


def build(spec) -> Node:
    """Build nodes from Python data: lists become s-lists, :class:`Q` strings become
    quoted strings, numbers are formatted KiCad-style, other strings are bare atoms.

    >>> build(["at", 0, 1.27, 0])
    """
    if isinstance(spec, (list, tuple)):
        return SList([build(x) for x in spec])
    if isinstance(spec, Q):
        return Atom(quote(str(spec)))
    if isinstance(spec, (int, float)):
        return Atom(fmt_num(spec))
    return Atom(str(spec))


def _format(node: Node, depth: int, nl: str = "\n") -> None:
    """Give a freshly built node KiCad-style whitespace for nesting level ``depth``."""
    if isinstance(node, Atom):
        return
    node.pre = nl + "\t" * depth
    has_lists = False
    for k, it in enumerate(node.items):
        if isinstance(it, Atom):
            it.pre = "" if k == 0 else " "
        else:
            has_lists = True
            _format(it, depth + 1, nl)
    node.tail = nl + "\t" * depth if has_lists else ""
