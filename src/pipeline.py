"""Command line entry point.

Every stage is separately runnable and idempotent, because a real engagement means running
the middle of the pipeline forty times while tuning the match rule for a client's data.
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from . import fetch as fetch_mod
from . import load_db
from .schema import ProfileError, load_profile, output_dir


def _log(message: str = "") -> None:
    print(message, flush=True)


def _stage(title: str):
    _log(f"\n== {title}")
    return time.time()


def _done(started: float) -> None:
    _log(f"  ({time.time() - started:.1f}s)")


def cmd_fetch(args, profile) -> Path:
    started = _stage(f"fetch [{profile.name}]")
    path = fetch_mod.fetch(profile, limit=args.limit, force=args.force, log=_log)
    _done(started)
    return path


def cmd_build(args, profile) -> Path:
    source = fetch_mod.cache_dir(profile) / "source.csv"
    if not source.exists():
        raise SystemExit(
            f"no source export at {source}. Run the 'fetch' step first, or point the "
            f"profile at a local file."
        )
    started = _stage(f"build [{profile.name}]")
    path = load_db.build(profile, source, log=_log)
    _done(started)
    return path


def cmd_audit(args, profile):
    from . import audit as audit_mod

    started = _stage(f"audit [{profile.name}]")
    results = audit_mod.run(profile, log=_log)
    _done(started)
    return results


def cmd_dedupe(args, profile):
    from . import dedupe as dedupe_mod

    started = _stage(f"dedupe [{profile.name}]")
    results = dedupe_mod.run(profile, log=_log)
    _done(started)
    return results


def cmd_migrate(args, profile):
    from . import migrate as migrate_mod

    started = _stage(f"migrate -> {args.target} [{profile.name}]")
    results = migrate_mod.run(profile, target=args.target, log=_log)
    _done(started)
    return results


def cmd_report(args, profile):
    from . import report as report_mod

    started = _stage(f"report [{profile.name}]")
    paths = report_mod.run(profile, log=_log)
    _done(started)
    return paths


def cmd_pdf(args, profile):
    from . import pdf as pdf_mod

    started = _stage(f"pdf [{profile.name}]")
    paths = pdf_mod.run(
        profile, browser=args.browser, html_only=args.html_only, log=_log
    )
    _done(started)
    return paths


def cmd_score_review(args, profile):
    from . import dedupe as dedupe_mod

    started = _stage(f"score-review [{profile.name}]")
    results = dedupe_mod.score_against_labels(profile, Path(args.labels), log=_log)
    _done(started)
    return results


def cmd_score_truth(args, profile):
    from . import dedupe as dedupe_mod

    started = _stage(f"score-truth [{profile.name}]")
    results = dedupe_mod.score_against_ground_truth(profile, args.truth_column, log=_log)
    _done(started)
    return results


def cmd_all(args, profile):
    cmd_fetch(args, profile)
    cmd_build(args, profile)
    cmd_audit(args, profile)
    cmd_dedupe(args, profile)
    cmd_migrate(args, profile)
    cmd_report(args, profile)
    cmd_pdf(args, profile)
    _log(f"\nAll stages complete. Output in {output_dir(profile)}")


COMMANDS = {
    "fetch": cmd_fetch,
    "build": cmd_build,
    "audit": cmd_audit,
    "dedupe": cmd_dedupe,
    "migrate": cmd_migrate,
    "report": cmd_report,
    "pdf": cmd_pdf,
    "score-review": cmd_score_review,
    "score-truth": cmd_score_truth,
    "all": cmd_all,
}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m src.pipeline",
        description="Audit, de-duplicate and migrate contact/company records.",
    )
    parser.add_argument("command", choices=sorted(COMMANDS), help="stage to run")
    parser.add_argument("--profile", required=True, help="path to a source profile JSON")
    parser.add_argument("--limit", type=int, default=None, help="max rows to fetch")
    parser.add_argument("--force", action="store_true", help="re-download, ignoring the cache")
    parser.add_argument("--target", default="hubspot", help="destination schema for 'migrate'")
    parser.add_argument("--labels", help="hand-labelled CSV for 'score-review'")
    parser.add_argument(
        "--browser",
        help="path to a Chrome/Chromium/Edge executable for 'pdf' (auto-detected otherwise)",
    )
    parser.add_argument(
        "--html-only",
        action="store_true",
        help="for 'pdf': write the HTML and skip printing",
    )
    parser.add_argument(
        "--truth-column",
        help="held-out source column identifying the real entity, for 'score-truth'",
    )
    args = parser.parse_args(argv)

    try:
        profile = load_profile(args.profile)
    except ProfileError as exc:
        print(f"profile error: {exc}", file=sys.stderr)
        return 2

    if args.command == "score-review" and not args.labels:
        print("score-review requires --labels", file=sys.stderr)
        return 2
    if args.command == "score-truth" and not args.truth_column:
        print("score-truth requires --truth-column", file=sys.stderr)
        return 2

    try:
        COMMANDS[args.command](args, profile)
    except (fetch_mod.FetchError, FileNotFoundError, ValueError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
