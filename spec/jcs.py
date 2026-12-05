#!/usr/bin/env python3
"""Reference implementation of the sekisho action digest.

The action digest is SHA-256 over the RFC 8785 (JCS) canonical JSON
serialization of the action object ``{"method": ..., "name": ...,
"arguments": {...}}`` — the same construction the IETF WIMSE tool-call
proof draft uses for its Action Digest, so implementations can converge.

This module implements the subset of RFC 8785 needed for action objects:

- object keys sorted by UTF-16 code units, no whitespace;
- strings escaped exactly as JSON requires (``"``, ``\\``, and control
  characters; everything else emitted as-is and encoded UTF-8);
- booleans and null as literals;
- numbers: **integers only**. RFC 8785 number serialization follows
  ECMAScript ``Number::toString``, which is easy to get subtly wrong
  across languages; a normalization bug here is an approval bug (two
  different actions colliding on one digest). The sekisho spec
  therefore forbids non-integer numbers inside actions — put quantities
  that are not integers in strings. This module raises on floats.

Stdlib only.
"""

import hashlib
import json


def _escape_string(s: str) -> str:
    out = ['"']
    for ch in s:
        o = ord(ch)
        if ch == '"':
            out.append('\\"')
        elif ch == "\\":
            out.append("\\\\")
        elif ch == "\b":
            out.append("\\b")
        elif ch == "\f":
            out.append("\\f")
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\r":
            out.append("\\r")
        elif ch == "\t":
            out.append("\\t")
        elif o < 0x20:
            out.append("\\u%04x" % o)
        else:
            out.append(ch)
    out.append('"')
    return "".join(out)


def _utf16_key(s: str):
    # RFC 8785 sorts object keys by their UTF-16 code unit sequence.
    return s.encode("utf-16-be", "surrogatepass")


def canonicalize(value) -> str:
    """Return the RFC 8785 canonical JSON text for *value*."""
    if value is None:
        return "null"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, str):
        return _escape_string(value)
    if isinstance(value, int):  # bool handled above (bool subclasses int)
        return str(value)
    if isinstance(value, float):
        raise ValueError(
            "non-integer numbers are not allowed in sekisho actions; "
            "encode the quantity as a string instead")
    if isinstance(value, (list, tuple)):
        return "[" + ",".join(canonicalize(v) for v in value) + "]"
    if isinstance(value, dict):
        items = []
        for key in sorted(value.keys(), key=_utf16_key):
            if not isinstance(key, str):
                raise ValueError("object keys must be strings")
            items.append(_escape_string(key) + ":" + canonicalize(value[key]))
        return "{" + ",".join(items) + "}"
    raise ValueError(f"unsupported value type in action: {type(value).__name__}")


def action_digest(action: dict) -> str:
    """SHA-256 hex digest of the canonical form of an action object.

    The action must have exactly the keys ``method``, ``name`` and
    ``arguments`` (see PROTOCOL.md §2).
    """
    if not isinstance(action, dict) or set(action.keys()) != {"method", "name", "arguments"}:
        raise ValueError("an action has exactly the keys: method, name, arguments")
    canonical = canonicalize(action)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


if __name__ == "__main__":
    import sys
    action = json.load(sys.stdin)
    print(canonicalize(action))
    print(action_digest(action))
