#!/usr/bin/env python3
"""Unit tests for the pure parts of neoizelib (output parsing, product resolution). The cypher() call
needs a live container and is exercised by the integration smoke test, not here."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
import neoizelib  # noqa: E402


class TestRowParsing(unittest.TestCase):
    def test_rows_parses_plain_output(self):
        text = 'product, label, n\n"Binary", "Lesson", 2\n"cff", "Topic", 1'
        self.assertEqual(
            neoizelib.rows(text),
            [{"product": "Binary", "label": "Lesson", "n": "2"},
             {"product": "cff", "label": "Topic", "n": "1"}],
        )

    def test_rows_handles_comma_inside_quoted_value(self):
        text = 'id, title\n"t1", "a title, with a comma"'
        self.assertEqual(neoizelib.rows(text), [{"id": "t1", "title": "a title, with a comma"}])

    def test_rows_unescapes_embedded_quote(self):
        # cypher-shell escapes a quote inside a value as backslash-quote, not CSV quote-doubling.
        text = 'id, text\n"t1", "a \\"quoted\\" word"'
        self.assertEqual(neoizelib.rows(text), [{"id": "t1", "text": 'a "quoted" word'}])

    def test_rows_keeps_row_with_quote_then_comma(self):
        # Regression: a value holding a quote followed by a comma used to parse to the wrong field
        # count and be silently dropped, so the DONE gate could miss an acceptance criterion.
        text = ('id, text, kind\n'
                '"a", "says \\"hi\\", then go", "test"\n'
                '"b", "plain", "test"')
        self.assertEqual(
            neoizelib.rows(text),
            [{"id": "a", "text": 'says "hi", then go', "kind": "test"},
             {"id": "b", "text": "plain", "kind": "test"}],
        )

    def test_rows_keeps_literal_backslash(self):
        # cypher-shell --format plain does NOT double a backslash: a value holding one backslash
        # is emitted with one backslash (verified against the live shell). So a single backslash
        # must round-trip as a single backslash, not be halved as CSV backslash-escaping would.
        text = 'id, path\n"t1", "a\\b"'
        self.assertEqual(neoizelib.rows(text), [{"id": "t1", "path": "a\\b"}])

    def test_rows_roundtrips_real_criterion_with_backslash_quote_and_commas(self):
        # Regression for the wf done / wf pack crash (ValueError: row parsed to N fields, header
        # has M) on a real acceptance criterion. The exact cypher-shell --format plain
        # serialization of a value that holds literal backslash-quote pairs plus several commas:
        # the quote is escaped as \" and the backslash is left literal, so the stored \" prints
        # as \\". The embedded commas must stay inside the one quoted field, not split it.
        serialized = ('id, text\n'
                      '"ac-a3bc0f58", ".claude-plugin/plugin.json parses against the Claude Code '
                      'plugin schema: name is \\\\"plainvoice\\\\", version 0.1.0, and author, '
                      'homepage and repository carry no personal name and no product name."')
        self.assertEqual(
            neoizelib.rows(serialized),
            [{"id": "ac-a3bc0f58",
              "text": ('.claude-plugin/plugin.json parses against the Claude Code plugin schema: '
                       'name is \\"plainvoice\\", version 0.1.0, and author, homepage and '
                       'repository carry no personal name and no product name.')}],
        )

    def test_rows_roundtrips_real_criterion_quote_word_and_many_commas(self):
        # Second real triggering value: a backslash-quoted word deep in a long comma-rich text.
        serialized = ('id, text\n'
                      '"ac-clean", "content:audit implements the seven reading levels, spawns a '
                      'fresh auditor agent that did not write the draft, runs the two controls '
                      '(planted positive fire plus a negative known-good control), emits a '
                      'per-unit artifact, reports denominators and never the word \\\\"clean\\\\", '
                      'and re-audits a repair."')
        self.assertEqual(
            neoizelib.rows(serialized),
            [{"id": "ac-clean",
              "text": ('content:audit implements the seven reading levels, spawns a fresh auditor '
                       'agent that did not write the draft, runs the two controls (planted '
                       'positive fire plus a negative known-good control), emits a per-unit '
                       'artifact, reports denominators and never the word \\"clean\\", and '
                       're-audits a repair.')}],
        )

    def test_rows_raises_on_field_count_mismatch(self):
        # A ragged row is a parse failure; fail closed rather than drop it.
        with self.assertRaises(ValueError):
            neoizelib.rows('id, text\n"t1", a, b')

    def test_rows_empty(self):
        self.assertEqual(neoizelib.rows(""), [])
        self.assertEqual(neoizelib.rows("   "), [])

    def test_scalar(self):
        self.assertEqual(neoizelib.scalar("n\n42"), "42")
        self.assertIsNone(neoizelib.scalar(""))


class TestProductResolution(unittest.TestCase):
    def setUp(self):
        self._saved = {k: os.environ.get(k) for k in ("NEOIZE_PRODUCT", "CLAUDE_PROJECT_DIR")}

    def tearDown(self):
        for k, v in self._saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def test_env_override_wins(self):
        os.environ["NEOIZE_PRODUCT"] = "virtuprobe"
        self.assertEqual(neoizelib.product(), "virtuprobe")
        self.assertEqual(neoizelib.read_products(), ["shared", "virtuprobe"])

    def test_shared_reads_only_shared(self):
        os.environ["NEOIZE_PRODUCT"] = "shared"
        self.assertEqual(neoizelib.read_products(), ["shared"])


if __name__ == "__main__":
    unittest.main()
