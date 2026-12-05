#!/usr/bin/env python3
"""Reference implementation of the sekisho action digest.

The action digest is SHA-256 over the RFC 8785 (JCS) canonical JSON
serialization of the action object ``{"method": ..., "name": ...,
"arguments": {...}}`` — the construction the IETF WIMSE tool-call
proof draft uses for its Action Digest, restricted to the profile
below, so implementations can converge.

This module implements the subset of RFC 8785 needed for action objects.
It is the same construction as the WIMSE draft's Action Digest,
restricted to a profile (the fixed three-key action object and the
number rule below) so that independent implementations serialize
identically:

- object keys sorted by UTF-16 code units, no whitespace;
- strings escaped exactly as JSON requires (``"``, ``\\``, and control
  characters; everything else emitted as-is and encoded UTF-8);
- booleans and null as literals;
- numbers: **integers only, within ±(2^53−1)**. RFC 8785 number
  serialization follows ECMAScript ``Number::toString``, which is
  easy to get subtly wrong across languages; a normalization bug here
  is an approval bug (two different actions colliding on one digest).
  Integers within ±(2^53−1) are the range ECMAScript represents
  exactly, so every implementation emits the same decimal text for
  them. Beyond that range even integers diverge (Python prints the
  exact value, ECMAScript rounds), so the sekisho spec forbids them
  in actions — put quantities that are not small integers in strings.
  This module raises on floats and on out-of-range integers.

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
        if not (-(2**53) + 1 <= value <= 2**53 - 1):
            raise ValueError(
                "integer outside the exactly representable range "
                "±(2^53-1); encode the quantity as a string instead")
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
    if not isinstance(action["method"], str) \
            or not isinstance(action["name"], str) \
            or not isinstance(action["arguments"], dict):
        raise ValueError(
            "action method and name must be strings, arguments an object")
    try:
        canonical = canonicalize(action)
    except RecursionError:
        raise ValueError("action is nested too deeply") from None
    try:
        encoded = canonical.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError(
            "action contains lone surrogates, which cannot be encoded "
            "as UTF-8") from None
    return hashlib.sha256(encoded).hexdigest()


if __name__ == "__main__":
    import sys
    action = json.load(sys.stdin)
    print(canonicalize(action))
    print(action_digest(action))
