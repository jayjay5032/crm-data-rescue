"""A small Markdown-to-HTML converter, standard library only.

Not a general Markdown implementation and not trying to be. It handles exactly the subset
that ``report.py`` emits -- headings, paragraphs, bold, italic, inline code, fenced code,
tables, bullet and numbered lists, blockquotes and rules -- which is a closed set, because
the same repository generates the input. That makes it testable against the real documents
rather than against a spec.

Pulling in a Markdown library would break the repository's one hard constraint: the core runs
on a bare Python with nothing installed, on whatever locked-down laptop a client's data has
to stay on. Two hundred lines is a fair price for that.
"""

from __future__ import annotations

import html
import re

_HEADING = re.compile(r"^(#{1,6})\s+(.*)$")
_HR = re.compile(r"^\s*(?:-{3,}|\*{3,}|_{3,})\s*$")
_UL = re.compile(r"^([ \t]*)[-*+]\s+(.*)$")
_OL = re.compile(r"^([ \t]*)\d+[.)]\s+(.*)$")
_QUOTE = re.compile(r"^>\s?(.*)$")
_FENCE = re.compile(r"^\s*```+\s*([A-Za-z0-9_+-]*)\s*$")
_TABLE_SEP = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)+\|?\s*$")

# Inline. Order matters: code spans are extracted before anything else so that markup
# characters inside them survive, and bold is tried before italic so '**x**' is not read as
# two nested emphases.
_CODE_SPAN = re.compile(r"`([^`]+)`")
_BOLD = re.compile(r"\*\*(?=\S)(.+?)(?<=\S)\*\*", re.DOTALL)
_ITALIC = re.compile(r"(?<![\w*])\*(?=\S)([^*]+?)(?<=\S)\*(?![\w*])")

# Underscore emphasis needs word-boundary guards on both sides, or every `source_id` and
# `name_key_alt` in these reports turns into mangled italics. With the guards, an underscore
# flanked by word characters is never an emphasis marker, and `_a phrase with source_id in
# it_` still works because the regex backtracks past the interior underscore to a closing one
# that is followed by a non-word character.
_ITALIC_UNDERSCORE = re.compile(r"(?<![A-Za-z0-9_])_(?=\S)(.+?)(?<=\S)_(?![A-Za-z0-9_])")
_LINK = re.compile(r"\[([^\]]+)\]\(([^)\s]+)\)")

# Sentinel for a hard line break, carried intact through HTML escaping. A control
# character, so it cannot collide with anything in a real Markdown file.
BREAK = ""


def _inline(text: str) -> str:
    """Escape, then apply inline markup. Code spans are protected from the rest."""
    spans: list[str] = []

    def stash(match: re.Match) -> str:
        spans.append(match.group(1))
        return f"\x00{len(spans) - 1}\x00"

    text = _CODE_SPAN.sub(stash, text)
    text = html.escape(text, quote=False)
    text = _LINK.sub(
        lambda m: f'<a href="{html.escape(m.group(2), quote=True)}">{m.group(1)}</a>', text
    )
    text = _BOLD.sub(r"<strong>\1</strong>", text)
    text = _ITALIC.sub(r"<em>\1</em>", text)
    text = _ITALIC_UNDERSCORE.sub(r"<em>\1</em>", text)

    def restore(match: re.Match) -> str:
        return f"<code>{html.escape(spans[int(match.group(1))], quote=False)}</code>"

    return re.sub(r"\x00(\d+)\x00", restore, text)


def _split_row(line: str) -> list[str]:
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    return [cell.strip() for cell in stripped.split("|")]


def _alignments(separator: str) -> list[str]:
    out = []
    for cell in _split_row(separator):
        left, right = cell.startswith(":"), cell.endswith(":")
        if left and right:
            out.append("center")
        elif right:
            out.append("right")
        else:
            out.append("left")
    return out


def to_html(markdown: str) -> str:
    """Convert the supported subset to an HTML fragment."""
    lines = markdown.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    out: list[str] = []
    paragraph: list[str] = []
    index = 0

    def flush_paragraph() -> None:
        if paragraph:
            # Markdown's hard break: a line ending in two spaces keeps its newline. Needed
            # wherever a label and its description belong to one block but must not run
            # together, such as "Package - price - duration" above its own summary line.
            #
            # The break travels through _inline as a sentinel rather than as a literal
            # "<br>", because _inline escapes HTML and would turn the tag into text. Joining
            # first and converting afterwards also keeps inline markup working across a soft
            # wrap, which matters: bold spans in these documents routinely straddle one.
            joined = "".join(
                (BREAK if part.startswith(BREAK) else " " if i else "")
                + part.lstrip(BREAK)
                for i, part in enumerate(paragraph)
            )
            out.append(f"<p>{_inline(joined).replace(BREAK, '<br>')}</p>")
            paragraph.clear()

    while index < len(lines):
        line = lines[index]

        fence = _FENCE.match(line)
        if fence:
            flush_paragraph()
            language = fence.group(1)
            index += 1
            body: list[str] = []
            while index < len(lines) and not _FENCE.match(lines[index]):
                body.append(lines[index])
                index += 1
            index += 1                      # consume the closing fence
            attr = f' class="language-{language}"' if language else ""
            out.append(
                f"<pre><code{attr}>" + html.escape("\n".join(body), quote=False) + "</code></pre>"
            )
            continue

        if not line.strip():
            flush_paragraph()
            index += 1
            continue

        # A table is a pipe row immediately followed by a separator row. Checking the next
        # line matters: report prose contains pipes.
        if (
            "|" in line
            and index + 1 < len(lines)
            and _TABLE_SEP.match(lines[index + 1])
        ):
            flush_paragraph()
            header = _split_row(line)
            aligns = _alignments(lines[index + 1])
            index += 2
            rows: list[list[str]] = []
            while index < len(lines) and "|" in lines[index] and lines[index].strip():
                rows.append(_split_row(lines[index]))
                index += 1
            out.append(_render_table(header, aligns, rows))
            continue

        heading = _HEADING.match(line)
        if heading:
            flush_paragraph()
            level = len(heading.group(1))
            out.append(f"<h{level}>{_inline(heading.group(2).strip())}</h{level}>")
            index += 1
            continue

        if _HR.match(line):
            flush_paragraph()
            out.append("<hr>")
            index += 1
            continue

        if _QUOTE.match(line):
            flush_paragraph()
            quoted: list[str] = []
            while index < len(lines) and _QUOTE.match(lines[index]):
                quoted.append(_QUOTE.match(lines[index]).group(1))
                index += 1
            out.append(f"<blockquote><p>{_inline(' '.join(quoted).strip())}</p></blockquote>")
            continue

        if _UL.match(line) or _OL.match(line):
            flush_paragraph()
            ordered = bool(_OL.match(line))
            pattern = _OL if ordered else _UL
            items: list[str] = []
            while index < len(lines):
                match = pattern.match(lines[index])
                if not match:
                    # A wrapped continuation line: indented, not blank, not a new item.
                    if (
                        items
                        and lines[index].strip()
                        and lines[index][:1] in " \t"
                        and not _UL.match(lines[index])
                        and not _OL.match(lines[index])
                    ):
                        items[-1] += " " + lines[index].strip()
                        index += 1
                        continue
                    break
                items.append(match.group(2).strip())
                index += 1
            tag = "ol" if ordered else "ul"
            rendered = "".join(f"<li>{_inline(item)}</li>" for item in items)
            out.append(f"<{tag}>{rendered}</{tag}>")
            continue

        # A line ending in two spaces is a hard break; mark the line that follows it so
        # flush_paragraph can restore the break.
        hard = bool(index and paragraph and lines[index - 1].endswith("  "))
        paragraph.append((BREAK if hard else "") + line.strip())
        index += 1

    flush_paragraph()
    return "\n".join(out)


def _render_table(header: list[str], aligns: list[str], rows: list[list[str]]) -> str:
    # Right-align columns that are entirely numeric. The reports are mostly counts and
    # percentages, and left-aligned numbers are hard to compare down a column.
    numeric = _numeric_columns(header, rows)

    def style(column: int) -> str:
        if column in numeric:
            align = "right"
        else:
            align = aligns[column] if column < len(aligns) else "left"
        return "" if align == "left" else f' style="text-align:{align}"'

    # The header uses the same alignment as the body, or the column label floats away from
    # the numbers underneath it and the document looks broken.
    head = "".join(
        f"<th{style(i)}>{_inline(cell)}</th>" for i, cell in enumerate(header)
    )
    body = []
    for row in rows:
        cells = [f"<td{style(i)}>{_inline(cell)}</td>" for i, cell in enumerate(row)]
        body.append("<tr>" + "".join(cells) + "</tr>")
    return (
        "<table><thead><tr>" + head + "</tr></thead><tbody>"
        + "".join(body) + "</tbody></table>"
    )


_NUMERIC = re.compile(r"^[-+]?[\d,]+(\.\d+)?%?$")


def _numeric_columns(header: list[str], rows: list[list[str]]) -> set[int]:
    if not rows:
        return set()
    numeric: set[int] = set()
    for column in range(len(header)):
        values = [row[column] for row in rows if column < len(row) and row[column].strip()]
        if values and all(_NUMERIC.match(value.replace("**", "")) for value in values):
            numeric.add(column)
    return numeric
