"""Render the Markdown reports to standalone HTML and to PDF.

The PDF is the artifact that gets attached to a cold email, so it has to look like something
worth paying for. That rules out a hand-rolled PDF writer -- the output would be typewriter
text -- and the repository's no-dependencies rule rules out reportlab or weasyprint.

So: generate self-contained HTML with a print stylesheet, then drive a headless Chrome or
Edge, which is already present on essentially every machine this will run on, to print it.
If no browser is found the HTML is still written and the failure says exactly what to install
or which flag to pass. The HTML is a useful deliverable on its own -- some clients would
rather have a link than an attachment.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from .markdown import to_html
from .schema import Profile, output_dir

# Ordered by preference. Edge is listed first on Windows because it is guaranteed present.
_BROWSER_CANDIDATES = {
    "win32": [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    ],
    "darwin": [
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/Applications/Chromium.app/Contents/MacOS/Chromium",
        "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    ],
    "linux": [
        "/usr/bin/google-chrome",
        "/usr/bin/chromium-browser",
        "/usr/bin/chromium",
        "/usr/bin/microsoft-edge",
    ],
}

_ON_PATH = ("chrome", "google-chrome", "chromium", "chromium-browser", "msedge", "microsoft-edge")


class PdfError(RuntimeError):
    pass


def find_browser(explicit: str | None = None) -> str | None:
    """Locate a Chromium-family browser, or None.

    ``explicit`` (the --browser flag) wins, and is validated rather than trusted, so a typo
    fails here with a clear message instead of inside a subprocess.
    """
    if explicit:
        if Path(explicit).exists():
            return explicit
        found = shutil.which(explicit)
        if found:
            return found
        raise PdfError(f"--browser was given but no executable was found at {explicit!r}")

    for candidate in _BROWSER_CANDIDATES.get(sys.platform, []):
        if Path(candidate).exists():
            return candidate
    for name in _ON_PATH:
        found = shutil.which(name)
        if found:
            return found
    return None


PRINT_CSS = """
@page {
  size: Letter;
  margin: 18mm 16mm 20mm 16mm;
}
:root {
  --ink: #1b1b1b;
  --muted: #5b6169;
  --rule: #d8dce1;
  --rule-strong: #9aa2ab;
  --accent: #1f4e79;
  --shade: #f4f6f8;
}
* { box-sizing: border-box; }
html { -webkit-print-color-adjust: exact; print-color-adjust: exact; }
body {
  font-family: "Segoe UI", -apple-system, BlinkMacSystemFont, "Helvetica Neue", Arial, sans-serif;
  font-size: 10.5pt;
  line-height: 1.5;
  color: var(--ink);
  margin: 0;
}
h1 {
  font-size: 20pt; line-height: 1.2; margin: 0 0 4pt; color: var(--accent);
  letter-spacing: -0.01em;
}
h2 {
  font-size: 13pt; margin: 20pt 0 6pt; padding-bottom: 3pt;
  border-bottom: 1px solid var(--rule-strong); color: var(--accent);
  break-after: avoid; page-break-after: avoid;
}
h3 { font-size: 11.5pt; margin: 14pt 0 4pt; break-after: avoid; page-break-after: avoid; }
h4 { font-size: 10.5pt; margin: 12pt 0 3pt; color: var(--muted);
     break-after: avoid; page-break-after: avoid; }
p { margin: 0 0 7pt; orphans: 3; widows: 3; }
ul, ol { margin: 0 0 8pt; padding-left: 16pt; }
li { margin-bottom: 3pt; }
strong { font-weight: 600; }
hr { border: 0; border-top: 1px solid var(--rule); margin: 14pt 0; }
a { color: var(--accent); text-decoration: none; }
code {
  font-family: "Cascadia Mono", Consolas, "SF Mono", Menlo, monospace;
  font-size: 9pt; background: var(--shade); padding: 0.5pt 3pt; border-radius: 2px;
}
pre {
  background: var(--shade); border: 1px solid var(--rule); border-radius: 3px;
  padding: 8pt 10pt; margin: 0 0 10pt; overflow: visible;
  break-inside: avoid; page-break-inside: avoid;
}
pre code { background: none; padding: 0; font-size: 9pt; line-height: 1.45; }
blockquote {
  margin: 0 0 10pt; padding: 6pt 10pt; background: var(--shade);
  border-left: 3px solid var(--rule-strong); color: var(--muted);
}
blockquote p { margin: 0; font-size: 9.5pt; }
table {
  width: 100%; border-collapse: collapse; margin: 0 0 12pt; font-size: 9.5pt;
  break-inside: auto; page-break-inside: auto;
}
thead { display: table-header-group; }   /* repeat headers across page breaks */
tr { break-inside: avoid; page-break-inside: avoid; }
th {
  text-align: left; font-weight: 600; padding: 5pt 7pt; background: var(--shade);
  border-bottom: 1.5px solid var(--rule-strong); white-space: nowrap;
}
td { padding: 4.5pt 7pt; border-bottom: 1px solid var(--rule); vertical-align: top; }
tbody tr:last-child td { border-bottom: 1px solid var(--rule-strong); }

.doc-header {
  display: flex; justify-content: space-between; align-items: baseline;
  border-bottom: 2px solid var(--accent); padding-bottom: 6pt; margin-bottom: 14pt;
}
.doc-header .mark { font-weight: 600; color: var(--accent); font-size: 11pt; }
.doc-header .meta { color: var(--muted); font-size: 8.5pt; }
.doc-footer {
  margin-top: 18pt; padding-top: 6pt; border-top: 1px solid var(--rule);
  color: var(--muted); font-size: 8pt;
}
h1 + p { color: var(--muted); font-size: 9.5pt; }
"""

# A single-sheet leave-behind is a different document from a multi-page report: the reader
# takes it in at a glance rather than navigating it, so the section spacing that helps a
# twelve-page audit read well is just wasted paper here. Same stylesheet, tightened.
COMPACT_CSS = """
@page { margin: 12mm 13mm; }
body { font-size: 9.6pt; line-height: 1.36; }
h1 { font-size: 17pt; margin-bottom: 2pt; }
h2 {
  font-size: 10.5pt; margin: 8pt 0 2pt; padding-bottom: 0;
  border-bottom: none; text-transform: uppercase; letter-spacing: 0.04em;
}
h3 { font-size: 10pt; margin: 7pt 0 2pt; }
p { margin: 0 0 4pt; }
ul, ol { margin: 0 0 5pt; padding-left: 14pt; }
li { margin-bottom: 1.5pt; }
hr { margin: 6pt 0; }
blockquote { padding: 4pt 8pt; margin-bottom: 6pt; }
.doc-header { padding-bottom: 4pt; margin-bottom: 9pt; }
.doc-footer { margin-top: 10pt; padding-top: 4pt; font-size: 7.5pt; }
"""

HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>{title}</title>
<style>{css}</style>
</head>
<body>
<div class="doc-header">
  <span class="mark">{mark}</span>
  <span class="meta">{meta}</span>
</div>
{body}
<div class="doc-footer">{footer}</div>
</body>
</html>
"""

FOOTER = (
    "Produced by crm-data-rescue. Every figure in this document is generated by a committed "
    "query against a named input and can be reproduced from the accompanying repository."
)


def build_html(
    markdown_text: str,
    title: str,
    mark: str,
    meta: str,
    compact: bool = False,
    footer: str | None = FOOTER,
) -> str:
    """``footer=None`` omits the footer block entirely.

    The default footer is a provenance statement, which belongs on a deliverable whose
    figures a client may want to re-derive. It is wrong on marketing collateral, so that is
    a caller's decision rather than a fixed string.
    """
    import html as _html

    if footer is None:
        template = HTML_TEMPLATE.replace(
            '<div class="doc-footer">{footer}</div>\n', ""
        )
        footer = ""
    else:
        template = HTML_TEMPLATE

    return template.format(
        title=_html.escape(title, quote=True),
        css=PRINT_CSS + (COMPACT_CSS if compact else ""),
        mark=_html.escape(mark, quote=False),
        meta=_html.escape(meta, quote=False),
        body=to_html(markdown_text),
        footer=_html.escape(footer, quote=False),
    )


def html_to_pdf(html_path: Path, pdf_path: Path, browser: str, timeout: int = 120) -> Path:
    """Print a local HTML file to PDF with a headless Chromium-family browser."""
    # Absolute, because the browser does not inherit this process's working directory and
    # silently fails to write a relative path.
    pdf_path = pdf_path.resolve()
    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    if pdf_path.exists():
        pdf_path.unlink()

    # A throwaway profile directory: without it the run can attach to a browser the user
    # already has open, which silently does nothing and produces no file.
    with tempfile.TemporaryDirectory(prefix="crm-data-rescue-print-") as profile_dir:
        base = [
            browser,
            "--headless=new",
            "--disable-gpu",
            "--no-first-run",
            "--no-default-browser-check",
            f"--user-data-dir={profile_dir}",
            "--run-all-compositor-stages-before-draw",
            "--virtual-time-budget=10000",
            "--no-pdf-header-footer",
            f"--print-to-pdf={pdf_path}",
            html_path.resolve().as_uri(),
        ]
        attempts = [base, [a.replace("--headless=new", "--headless") for a in base]]

        last_output = ""
        for args in attempts:
            try:
                completed = subprocess.run(
                    args, capture_output=True, text=True, timeout=timeout
                )
            except subprocess.TimeoutExpired:
                last_output = f"browser timed out after {timeout}s"
                continue
            except OSError as exc:
                raise PdfError(f"could not run {browser}: {exc}") from exc

            if pdf_path.exists() and pdf_path.stat().st_size > 0:
                return pdf_path
            last_output = (completed.stderr or completed.stdout or "").strip()[-800:]

    raise PdfError(
        f"{browser} ran but produced no PDF at {pdf_path}.\n"
        f"Browser output: {last_output or '(none)'}"
    )


# (markdown filename, output stem, header mark)
DOCUMENTS = (
    ("audit-report.md", "audit-report", "Data quality audit"),
    ("reconciliation-report.md", "reconciliation-report", "Migration reconciliation"),
)


def run(profile: Profile, browser: str | None = None, html_only: bool = False, log=print) -> list[Path]:
    out = output_dir(profile)
    executable = None if html_only else find_browser(browser)

    if not html_only and executable is None:
        log(
            "  WARNING: no Chrome/Chromium/Edge found. Writing HTML only.\n"
            "  Install one, or pass --browser with a path to the executable."
        )

    written: list[Path] = []
    for filename, stem, mark in DOCUMENTS:
        source = out / filename
        if not source.exists():
            log(f"  skipping {filename} (not generated -- run the 'report' step first)")
            continue

        markdown_text = source.read_text(encoding="utf-8")
        title = _first_heading(markdown_text) or stem
        meta = f"{profile.name} · generated by crm-data-rescue"
        html_path = out / f"{stem}.html"
        html_path.write_text(
            build_html(markdown_text, title, mark, meta), encoding="utf-8"
        )
        written.append(html_path)
        log(f"  wrote {html_path.name} ({html_path.stat().st_size:,} bytes)")

        if executable is None:
            continue
        pdf_path = out / f"{stem}.pdf"
        html_to_pdf(html_path, pdf_path, executable)
        written.append(pdf_path)
        log(f"  wrote {pdf_path.name} ({pdf_path.stat().st_size:,} bytes)")

    if executable:
        log(f"  printed with {os.path.basename(executable)}")
    return written


def _first_heading(markdown_text: str) -> str | None:
    for line in markdown_text.splitlines():
        if line.startswith("# "):
            return line[2:].strip()
    return None


def page_count(pdf_path: Path) -> int:
    """Pages in a PDF, read from the file itself.

    Enough to answer "is the one-pager actually one page" without a PDF library. Prefers the
    page-tree /Count and falls back to counting page objects.
    """
    raw = pdf_path.read_bytes()
    counts = [int(m) for m in re.findall(rb"/Count\s+(\d+)", raw)]
    if counts:
        return max(counts)
    return len(re.findall(rb"/Type\s*/Page[^s]", raw))


def _main(argv: list[str] | None = None) -> int:
    """Render any Markdown file to HTML and PDF.

    Kept separate from the pipeline command, which is profile-bound. Collateral such as a
    service one-pager is not tied to a dataset but should use the same typography as the
    deliverables, so it gets the same renderer rather than a second one.
    """
    import argparse

    parser = argparse.ArgumentParser(
        prog="python -m src.pdf", description="Render a Markdown file to styled HTML and PDF."
    )
    parser.add_argument("source", help="path to a .md file")
    parser.add_argument("-o", "--out-dir", help="output directory (default: alongside source)")
    parser.add_argument("--compact", action="store_true", help="tighter single-sheet layout")
    parser.add_argument("--mark", default="", help="text shown at the top left of every page")
    parser.add_argument("--meta", default="", help="text shown at the top right")
    parser.add_argument("--browser", help="path to a Chrome/Chromium/Edge executable")
    parser.add_argument(
        "--footer", help="footer text; pass an empty string to omit the footer entirely"
    )
    parser.add_argument(
        "--stop-at",
        help="truncate the document at the first line containing this text, so an internal "
             "section can live in the same file without reaching the reader",
    )
    args = parser.parse_args(argv)

    source = Path(args.source)
    if not source.exists():
        print(f"error: {source} not found", file=sys.stderr)
        return 1

    text = source.read_text(encoding="utf-8")
    if args.stop_at:
        head = text.split(args.stop_at)[0]
        # Trailing rules left dangling by the cut would render as stray lines.
        text = head.rstrip().rstrip("-").rstrip()

    out_dir = Path(args.out_dir) if args.out_dir else source.parent
    out_dir.mkdir(parents=True, exist_ok=True)
    title = _first_heading(text) or source.stem
    html_path = out_dir / f"{source.stem}.html"
    html_path.write_text(
        build_html(
            text,
            title,
            args.mark or title,
            args.meta,
            compact=args.compact,
            footer=(None if args.footer == "" else (args.footer or FOOTER)),
        ),
        encoding="utf-8",
    )
    print(f"wrote {html_path} ({html_path.stat().st_size:,} bytes)")

    browser = find_browser(args.browser)
    if browser is None:
        print("no Chrome/Chromium/Edge found; wrote HTML only", file=sys.stderr)
        return 0
    pdf_path = out_dir / f"{source.stem}.pdf"
    html_to_pdf(html_path, pdf_path, browser)
    print(f"wrote {pdf_path} ({pdf_path.stat().st_size:,} bytes, {page_count(pdf_path)} page(s))")
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
