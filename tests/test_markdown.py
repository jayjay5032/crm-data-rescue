"""Tests for the Markdown-to-HTML converter.

It only has to handle what `report.py` emits, but a defect here reaches a client as a broken
document, so the subset is pinned and so are the escaping rules.
"""

import unittest

from src.markdown import to_html


class TestInline(unittest.TestCase):
    def test_bold_and_italic(self):
        self.assertIn("<strong>bold</strong>", to_html("some **bold** text"))
        self.assertIn("<em>italic</em>", to_html("some *italic* text"))

    def test_bold_is_not_read_as_nested_italics(self):
        self.assertNotIn("<em>", to_html("**definitely bold**"))

    def test_inline_code(self):
        self.assertIn("<code>match_review.csv</code>", to_html("see `match_review.csv` now"))

    def test_html_is_escaped(self):
        out = to_html("a < b & c > d")
        self.assertIn("&lt;", out)
        self.assertIn("&amp;", out)
        self.assertNotIn("<b ", out)

    def test_markup_inside_code_span_is_literal(self):
        out = to_html("run `a**b**c` please")
        self.assertIn("<code>a**b**c</code>", out)
        self.assertNotIn("<strong>", out)

    def test_script_tag_cannot_survive(self):
        out = to_html("<script>alert(1)</script>")
        self.assertNotIn("<script>", out)
        self.assertIn("&lt;script&gt;", out)

    def test_link(self):
        self.assertIn('<a href="https://x.test">text</a>', to_html("[text](https://x.test)"))

    def test_underscore_emphasis(self):
        self.assertIn("<em>a caption</em>", to_html("_a caption_"))

    def test_underscore_emphasis_survives_an_identifier_inside_it(self):
        out = to_html("_the losing value is still in source_id, see below_")
        self.assertIn("<em>", out)
        self.assertIn("source_id", out)
        self.assertEqual(out.count("<em>"), 1)

    def test_underscores_in_identifiers_are_not_emphasis(self):
        # 'source_id' and 'name_key_alt' appear constantly in these reports.
        out = to_html("the source_id and name_key_alt columns")
        self.assertNotIn("<em>", out)


class TestBlocks(unittest.TestCase):
    def test_headings(self):
        self.assertIn("<h1>Title</h1>", to_html("# Title"))
        self.assertIn("<h2>Section</h2>", to_html("## Section"))
        self.assertIn("<h4>Small</h4>", to_html("#### Small"))

    def test_paragraphs_are_joined_across_wrapped_lines(self):
        out = to_html("one line\nand its continuation\n\nsecond paragraph")
        self.assertIn("<p>one line and its continuation</p>", out)
        self.assertIn("<p>second paragraph</p>", out)

    def test_bullet_list(self):
        out = to_html("- alpha\n- beta")
        self.assertIn("<ul><li>alpha</li><li>beta</li></ul>", out)

    def test_numbered_list(self):
        out = to_html("1. first\n2. second")
        self.assertIn("<ol><li>first</li><li>second</li></ol>", out)

    def test_wrapped_list_item_is_joined_not_split(self):
        out = to_html("- a claim that runs on\n  onto the next line\n- second item")
        self.assertIn("<li>a claim that runs on onto the next line</li>", out)
        self.assertEqual(out.count("<li>"), 2)

    def test_hard_break_from_two_trailing_spaces(self):
        out = to_html("**Package** - from $4,000  \nDescription on its own line.")
        self.assertIn("<br>", out)
        self.assertEqual(out.count("<p>"), 1)

    def test_soft_wrap_does_not_break(self):
        self.assertNotIn("<br>", to_html("a soft\nwrapped line"))

    def test_break_marker_is_not_escaped_into_text(self):
        # The sentinel travels through HTML escaping; a literal tag would come back as
        # visible "&lt;br&gt;" in the client's document.
        out = to_html("one  \ntwo")
        self.assertNotIn("&lt;br&gt;", out)

    def test_inline_markup_still_spans_a_soft_wrap(self):
        # Bold routinely straddles a wrapped line in these documents.
        out = to_html("**bold spanning\na wrapped line** ends here")
        self.assertIn("<strong>bold spanning a wrapped line</strong>", out)

    def test_blockquote(self):
        self.assertIn("<blockquote><p>a note</p></blockquote>", to_html("> a note"))

    def test_horizontal_rule(self):
        self.assertIn("<hr>", to_html("---"))

    def test_fenced_code_block(self):
        out = to_html("```\n  rows in    40,000\n- merged        9,231\n```")
        self.assertIn("<pre><code>", out)
        self.assertIn("40,000", out)
        # Content inside a fence must not be read as a list or a rule.
        self.assertNotIn("<li>", out)
        self.assertNotIn("<hr>", out)

    def test_reconciliation_arithmetic_block_survives_verbatim(self):
        block = "```\n  rows in source file   40,000\n- merged as duplicates   9,231\n```"
        out = to_html(block)
        self.assertIn("rows in source file   40,000", out)


class TestTables(unittest.TestCase):
    MD = (
        "| Measure | Records | Share |\n"
        "|---|---|---|\n"
        "| Total records | 40,000 | 100.0% |\n"
        "| Exact duplicates | 8,608 | 21.52% |\n"
    )

    def test_structure(self):
        out = to_html(self.MD)
        self.assertIn("<table><thead><tr>", out)
        self.assertIn("<th>Measure</th>", out)
        self.assertEqual(out.count("<tr>"), 3)
        self.assertEqual(out.count("<td"), 6)

    def test_numeric_columns_are_right_aligned(self):
        out = to_html(self.MD)
        self.assertIn('<td style="text-align:right">40,000</td>', out)
        self.assertIn('<td style="text-align:right">21.52%</td>', out)
        self.assertIn("<td>Total records</td>", out)

    def test_header_alignment_follows_the_body(self):
        # Otherwise the label floats away from the numbers under it.
        out = to_html(self.MD)
        self.assertIn('<th style="text-align:right">Records</th>', out)
        self.assertIn("<th>Measure</th>", out)

    def test_explicit_alignment_markers(self):
        out = to_html("| a | b |\n|:---|---:|\n| x | y |\n")
        self.assertIn('<td style="text-align:right">y</td>', out)

    def test_prose_containing_a_pipe_is_not_a_table(self):
        out = to_html("the survivor | the merged record are both kept")
        self.assertNotIn("<table>", out)
        self.assertIn("<p>", out)

    def test_bold_inside_a_cell(self):
        out = to_html("| a | b |\n|---|---|\n| **99.5%** | ok |\n")
        self.assertIn("<strong>99.5%</strong>", out)

    def test_bolded_numbers_still_count_as_numeric(self):
        out = to_html("| metric | value |\n|---|---|\n| p | **99.5%** |\n| r | 19.1% |\n")
        self.assertIn('<th style="text-align:right">value</th>', out)


class TestDocument(unittest.TestCase):
    def test_a_representative_report_converts_without_leftover_markup(self):
        markdown = (
            "# Data quality audit\n\n"
            "**Prepared 2026-09-05**\n\n"
            "> A disclaimer.\n\n"
            "---\n\n"
            "## Summary\n\n"
            "The export contains **40,000 records** in `source.csv`.\n\n"
            "- One finding\n- Another finding\n\n"
            "| Measure | Value |\n|---|---|\n| Total | 40,000 |\n"
        )
        out = to_html(markdown)
        for marker in ("<h1>", "<h2>", "<blockquote>", "<hr>", "<ul>", "<table>", "<code>"):
            self.assertIn(marker, out)
        # No unconverted block markup should be left in the output.
        for leftover in ("\n# ", "\n## ", "\n- ", "|---|"):
            self.assertNotIn(leftover, out)


if __name__ == "__main__":
    unittest.main(verbosity=2)
