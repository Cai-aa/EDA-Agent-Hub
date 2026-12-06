"""Read KiCad S-expressions and retain the original spans for narrow edits."""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Atom:
    value: str
    start: int
    end: int


@dataclass(slots=True)
class Form:
    items: list[Atom | Form]

    def atom(self, index: int) -> Atom:
        if index < len(self.items) and isinstance(item := self.items[index], Atom):
            return item
        raise ValueError("Expected an atom in the KiCad document")

    def forms(self, name: str) -> list[Form]:
        return [item for item in self.items if isinstance(item, Form) and item.items
                and isinstance(item.items[0], Atom) and item.items[0].value == name]

    def one(self, name: str) -> Form:
        matches = self.forms(name)
        if len(matches) != 1:
            raise ValueError(f"Expected exactly one ({name} …) entry, found {len(matches)}")
        return matches[0]

    def property(self, key: str) -> Atom:
        matches = [item for item in self.forms("property") if item.atom(1).value == key]
        if len(matches) != 1:
            raise ValueError(f"Expected exactly one {key!r} property, found {len(matches)}")
        return matches[0].atom(2)


_TOKEN = re.compile(r'\s+|[()]|"(?:[^"\\]|\\.)*"|[^\s()"]+', re.DOTALL)
_UNESCAPE = {"n": "\n", "r": "\r", "t": "\t", '"': '"', "\\": "\\"}


def parse(source: str, expected: str) -> Form:
    stack = [Form([])]
    position = 1 if source.startswith("\ufeff") else 0
    while position < len(source):
        match = _TOKEN.match(source, position)
        if match is None:
            raise ValueError(f"Invalid KiCad token at character {position}")
        token = match[0]
        position = match.end()
        if token.isspace():
            continue
        if token == "(":
            child = Form([])
            stack[-1].items.append(child)
            stack.append(child)
        elif token == ")":
            if len(stack) == 1:
                raise ValueError("Unexpected closing parenthesis in KiCad document")
            stack.pop()
        else:
            value = token
            if token.startswith('"'):
                value = re.sub(r"\\(.)", lambda item: _UNESCAPE.get(item[1], item[0]), token[1:-1])
            stack[-1].items.append(Atom(value, match.start(), position))
    if len(stack) != 1 or len(stack[0].items) != 1:
        raise ValueError("Expected one balanced KiCad document")
    return stack[0].one(expected)


def quoted(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def replace(source: str, changes: list[tuple[Atom, str]]) -> str:
    for atom, value in sorted(changes, key=lambda entry: entry[0].start, reverse=True):
        source = source[:atom.start] + value + source[atom.end:]
    return source
