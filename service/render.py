#!/usr/bin/env python3
"""Authority-side rendering of approval material.

PROTOCOL.md §8: a decision is made from material the authority
renders from the frozen action's structured fields — not from
agent-authored free text — and rendering must escape the characters
that make a display lie about what it shows. This module is that
renderer for the reference service. It produces, for one pending
request, a summary plus a flat list of labelled fields, built:

- for an **action-bound** request, from the verified frozen action
  (the service recomputed its digest at intake), field by field;
- for a **free-form** (host-bound) request, from the agent's
  display text, labelled `agent-authored` — evidence, never
  presented as verified material.

Escaping — exactly this, no more is claimed:

- C0 controls (U+0000–U+001F), DEL (U+007F), and C1 controls
  (U+0080–U+009F) are replaced by their ``\\uXXXX`` literal text;
- bidirectional controls (U+200E, U+200F, U+202A–U+202E,
  U+2066–U+2069) are replaced the same way;
- zero-width characters (U+200B–U+200D, U+2060, U+FEFF) are
  replaced the same way.

Homoglyph / confusable *letters* are **not** detected or escaped:
a Cyrillic look-alike of a Latin letter renders as itself. The
list above is the whole claim.

The renderer never truncates. A surface with field limits refuses
material that does not fit (see HttpQueueSurface); it does not
show the keeper a shortened version of what they are approving.

Stdlib only.
"""

_ESCAPED = (
    set(range(0x00, 0x20)) | {0x7F} | set(range(0x80, 0xA0))
    | {0x200B, 0x200C, 0x200D, 0x200E, 0x200F, 0x2060, 0xFEFF}
    | set(range(0x202A, 0x202F)) | set(range(0x2066, 0x206A))
)


def escape_text(value: str) -> str:
    """Replace the escapable characters in *value* with their
    literal ``\\uXXXX`` spellings; leave everything else as-is."""
    return "".join(
        f"\\u{ord(ch):04x}" if ord(ch) in _ESCAPED else ch
        for ch in value)


def _render_value(value):
    if isinstance(value, str):
        return escape_text(value)
    if isinstance(value, dict):
        return {escape_text(str(k)): _render_value(v)
                for k, v in value.items()}
    if isinstance(value, list):
        return [_render_value(v) for v in value]
    return value


def render_material(rec: dict) -> dict:
    """Render one pending request's approval material.

    Returns {"kind", "summary", "fields", "digest"} where fields is
    a list of {"label", "value"} pairs in a stable order. For
    free-form requests the dict also carries
    "origin": "agent-authored".
    """
    digest = rec.get("action_digest") or ""
    action = rec.get("action")
    if isinstance(action, dict):
        fields = [
            {"label": "method", "value": _render_value(action.get("method"))},
            {"label": "name", "value": _render_value(action.get("name"))},
        ]
        arguments = action.get("arguments")
        if isinstance(arguments, dict):
            for key in sorted(arguments):
                fields.append({
                    "label": f"arguments.{escape_text(str(key))}",
                    "value": _render_value(arguments[key]),
                })
        summary = (f"{action.get('method', '')}/{action.get('name', '')} "
                   f"— digest {digest[:16]}…")
        return {"kind": "action", "summary": summary,
                "fields": fields, "digest": digest}
    display = rec.get("display")
    if not isinstance(display, dict):
        display = {}
    fields = [{"label": escape_text(str(k)),
               "value": _render_value(display[k])}
              for k in sorted(display)]
    summary = (f"[agent-authored] free-form request "
               f"— digest {digest[:16]}…")
    return {"kind": "free-form", "origin": "agent-authored",
            "summary": summary, "fields": fields, "digest": digest}
