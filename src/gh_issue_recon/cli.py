"""CLI: scan GitHub issues, seed from recon reports, maintain the ledger."""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import urllib.parse
import urllib.request
from datetime import date, timedelta
from pathlib import Path

from .core import Ledger, render_digest, render_report, seed_from_recon


def _gh_search(query: str, per_page: int) -> list[dict]:
    q = urllib.parse.quote(query, safe="")
    out = subprocess.run(
        ["gh", "api", f"search/issues?q={q}&per_page={per_page}"],
        capture_output=True, text=True, timeout=60,
    )
    if out.returncode != 0:
        raise RuntimeError(f"gh api failed: {out.stderr[:400]}")
    return json.loads(out.stdout).get("items", [])


def _http_search(query: str, per_page: int) -> list[dict]:
    params = urllib.parse.urlencode({"q": query, "per_page": per_page})
    req = urllib.request.Request(
        f"https://api.github.com/search/issues?{params}",
        headers={"Accept": "application/vnd.github+json", "User-Agent": "gh-issue-recon"},
    )
    with urllib.request.urlopen(req, timeout=30) as resp:  # noqa: S310 - fixed API host
        return json.loads(resp.read()).get("items", [])


def _gh_comments(repo: str, number: int, per_page: int = 100) -> list[dict]:
    out = subprocess.run(
        ["gh", "api", f"repos/{repo}/issues/{number}/comments?per_page={per_page}"],
        capture_output=True, text=True, timeout=60,
    )
    if out.returncode != 0:
        raise RuntimeError(f"gh api failed: {out.stderr[:400]}")
    return json.loads(out.stdout)


def _http_comments(repo: str, number: int, per_page: int = 100) -> list[dict]:
    url = f"https://api.github.com/repos/{repo}/issues/{number}/comments?per_page={per_page}"
    req = urllib.request.Request(
        url,
        headers={"Accept": "application/vnd.github+json", "User-Agent": "gh-issue-recon"},
    )
    with urllib.request.urlopen(req, timeout=30) as resp:  # noqa: S310 - fixed API host
        return json.loads(resp.read())


def fetch_comments(repo: str, number: int, use_gh: bool = True) -> list[dict]:
    try:
        return _gh_comments(repo, number) if use_gh else _http_comments(repo, number)
    except Exception:
        return _http_comments(repo, number)


def scan_github(repo: str, days: int = 14, limit: int = 15, use_gh: bool = True) -> list[dict]:
    since = (date.today() - timedelta(days=days)).isoformat()
    query = f"repo:{repo} is:issue is:open created:>={since}"
    try:
        return _gh_search(query, limit) if use_gh else _http_search(query, limit)
    except Exception:
        return _http_search(query, limit)


def cmd_scan(args) -> int:
    ledger = Ledger(args.ledger)
    total = 0
    for repo in args.repo:
        issues = scan_github(repo, days=args.days, limit=args.limit, use_gh=not args.http)
        for issue in issues:
            ledger.upsert_issue(issue, repo)
            total += 1
        hits, scanned = 0, 0
        if args.comment_limit > 0:
            for cand in ledger.ranked():
                nums = cand.numbers.get(repo) or []
                if not nums or cand.comments <= 0 or cand.existing_fix:
                    continue
                if scanned >= args.comment_limit:
                    break
                comments = fetch_comments(repo, nums[0], use_gh=not args.http)
                scanned += 1
                hit = ledger.upsert_comments(cand, comments)
                if hit:
                    hits += 1
                    print(f"{cand.key}: existing-fix claim in comment {hit.get('html_url', '')}")
        print(f"{repo}: {len(issues)} issues scanned ({hits} existing-fix comment claims)")
    ledger.save()
    print(f"ledger: {len(ledger.candidates)} candidates ({total} issues) -> {args.ledger}")
    return 0


def cmd_seed(args) -> int:
    ledger = Ledger(args.ledger)
    n = seed_from_recon(ledger, Path(args.file).read_text())
    ledger.save()
    print(f"seeded {n} candidates from {args.file}; ledger={len(ledger.candidates)}")
    return 0


def cmd_add_source(args) -> int:
    ledger = Ledger(args.ledger)
    cand = ledger.find_by_url(args.match_url) if args.match_url else ledger.find_by_problem_key(args.problem_key or "")
    if cand is None and args.match_url:
        cand = ledger.find_by_problem_key(args.problem_key or "")
    if cand is None:
        print("no candidate matched; seed/scan first, or pass --problem-key", file=sys.stderr)
        return 2
    ledger.add_external(cand.key, args.kind, args.url, quote=args.quote, date=args.date)
    ledger.save()
    print(f"{cand.key} '{cand.title[:60]}' b={cand.b} status={cand.status}")
    return 0


def cmd_update(args) -> int:
    ledger = Ledger(args.ledger)
    try:
        cand = ledger.update_candidate(
            args.key, status=args.status or None, verdict=args.verdict,
            notes=args.notes,
            existing_fix=True if args.existing_fix else None,
            workaround=True if args.workaround else None,
        )
    except KeyError as e:
        print(str(e), file=sys.stderr)
        return 2
    ledger.save()
    print(f"{cand.key} status={cand.status} b={cand.b} score={cand.score()['points']} existing_fix={cand.existing_fix}")
    return 0


def cmd_rank(args) -> int:
    ledger = Ledger(args.ledger)
    report = render_report(ledger, limit=args.limit)
    if args.md:
        Path(args.md).write_text(report)
        print(f"report -> {args.md}")
    else:
        print(report)
    return 0


def cmd_digest(args) -> int:
    ledger = Ledger(args.ledger)
    text = render_digest(ledger, limit=args.limit, today=args.today or None)
    if args.md:
        Path(args.md).write_text(text)
        print(f"digest -> {args.md}")
    else:
        print(text, end="")
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="gh-issue-recon", description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("scan", help="scan GitHub issues for one or more repos")
    s.add_argument("--repo", action="append", required=True, help="owner/repo (repeatable)")
    s.add_argument("--ledger", required=True)
    s.add_argument("--days", type=int, default=14)
    s.add_argument("--limit", type=int, default=15)
    s.add_argument("--http", action="store_true", help="use plain HTTP API instead of gh CLI")
    s.add_argument("--comment-limit", type=int, default=5,
                   help="max candidate issues per repo to fetch comments for (0 disables)")
    s.set_defaults(func=cmd_scan)

    s = sub.add_parser("seed-recon", help="import a Scout recon markdown report")
    s.add_argument("file")
    s.add_argument("--ledger", required=True)
    s.set_defaults(func=cmd_seed)

    s = sub.add_parser("add-source", help="attach independent evidence (X/Threads/LinkedIn/forum...)")
    s.add_argument("--ledger", required=True)
    s.add_argument("--kind", required=True, help="e.g. threads, linkedin, x, hn, reddit")
    s.add_argument("--url", required=True)
    s.add_argument("--quote", default="")
    s.add_argument("--date", default="")
    s.add_argument("--match-url", default="", help="attach to candidate containing this issue URL")
    s.add_argument("--problem-key", default="", help="attach by shared title keywords")
    s.set_defaults(func=cmd_add_source)

    s = sub.add_parser("update", help="set status/verdict/notes on a candidate (Analyst)")
    s.add_argument("--ledger", required=True)
    s.add_argument("--key", required=True)
    s.add_argument("--status", default="")
    s.add_argument("--verdict", default=None)
    s.add_argument("--notes", default=None)
    s.add_argument("--existing-fix", action="store_true", help="mark: someone already owns a fix")
    s.add_argument("--workaround", action="store_true", help="mark: usable workaround exists")
    s.set_defaults(func=cmd_update)

    s = sub.add_parser("rank", help="print ranked candidate report")
    s.add_argument("--ledger", required=True)
    s.add_argument("--limit", type=int, default=10)
    s.add_argument("--md", default="")
    s.set_defaults(func=cmd_rank)

    s = sub.add_parser("digest", help="weekly digest: status counts, top candidates, new evidence")
    s.add_argument("--ledger", required=True)
    s.add_argument("--limit", type=int, default=5)
    s.add_argument("--today", default="", help="ISO date anchoring the 7-day window (default: today)")
    s.add_argument("--md", default="", help="write digest markdown to this path instead of stdout")
    s.set_defaults(func=cmd_digest)

    args = p.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
