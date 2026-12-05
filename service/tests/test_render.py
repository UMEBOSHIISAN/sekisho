#!/usr/bin/env python3
"""Tests for the authority-side approval-material renderer.

The renderer is what the keeper reads. Its claim is narrow and
exact: the C0/C1 control characters, the bidirectional controls,
and the zero-width characters are escaped to their literal
\\uXXXX spellings, and nothing else is promised — confusable
*letters* are not detected.

Run: python3 -m unittest discover -s service/tests -v
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import render  # noqa: E402

ACTION = {"method": "git", "name": "push",
          "arguments": {"repository": "example-org/example-repo",
                        "branch": "feature/x", "head_sha": "abc123"}}


class TestEscapeText(unittest.TestCase):
    def test_plain_text_untouched(self):
        self.assertEqual(render.escape_text("git push feature/x"),
                         "git push feature/x")

    def test_bidi_override_escaped(self):
        # U+202E RIGHT-TO-LEFT OVERRIDE can make a displayed name
        # read backwards; it must arrive as literal text.
        out = render.escape_text("safe\u202eevil")
        self.assertEqual(out, "safe\\u202eevil")
        self.assertNotIn("\u202e", out)

    def test_zero_width_escaped(self):
        self.assertEqual(render.escape_text("a\u200bb"), "a\\u200bb")
        self.assertEqual(render.escape_text("a\ufeffb"), "a\\ufeffb")

    def test_controls_escaped(self):
        self.assertEqual(render.escape_text("a\nb\tc\x00d\x7fe"),
                         "a\\u000ab\\u0009c\\u0000d\\u007fe")

    def test_c1_controls_escaped(self):
        self.assertEqual(render.escape_text("a\x85b"), "a\\u0085b")

    def test_confusable_letters_not_claimed(self):
        # A Cyrillic look-alike is NOT escaped: the renderer makes
        # no homoglyph claim (documented, not hidden).
        self.assertEqual(render.escape_text("\u0430dmin"), "\u0430dmin")


class TestRenderMaterial(unittest.TestCase):
    def test_action_shape_renders_from_the_action(self):
        rec = {"action": ACTION, "action_digest": "d" * 64,
               "display": {"command": "agent text, not the material"}}
        out = render.render_material(rec)
        self.assertEqual(out["kind"], "action")
        labels = [f["label"] for f in out["fields"]]
        self.assertEqual(labels, ["method", "name",
                                  "arguments.branch",
                                  "arguments.head_sha",
                                  "arguments.repository"])
        self.assertEqual(out["digest"], "d" * 64)
        self.assertIn("git/push", out["summary"])

    def test_action_values_are_escaped(self):
        evil = dict(ACTION, arguments={"branch": "main\u202e"})
        out = render.render_material(
            {"action": evil, "action_digest": "d" * 64})
        branch = [f for f in out["fields"]
                  if f["label"] == "arguments.branch"][0]
        self.assertEqual(branch["value"], "main\\u202e")

    def test_free_form_is_labelled_agent_authored(self):
        rec = {"action": None, "action_digest": "e" * 64,
               "display": {"command": "rm -rf /tmp/x"}}
        out = render.render_material(rec)
        self.assertEqual(out["kind"], "free-form")
        self.assertEqual(out["origin"], "agent-authored")
        self.assertIn("agent-authored", out["summary"])
        self.assertEqual(out["fields"],
                         [{"label": "command", "value": "rm -rf /tmp/x"}])

    def test_renderer_never_truncates(self):
        long_value = "x" * 100_000
        out = render.render_material(
            {"action": None, "action_digest": "e" * 64,
             "display": {"command": long_value}})
        self.assertEqual(out["fields"][0]["value"], long_value)


if __name__ == "__main__":
    unittest.main()
