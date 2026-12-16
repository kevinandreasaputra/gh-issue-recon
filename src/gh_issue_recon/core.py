"""Core logic: fingerprinting, evidence scoring, and the candidate ledger.

The ledger is the department memory. A candidate problem accumulates
independent sources over days; ``b`` counts distinct source kinds
(e.g. ``github:langchain-ai/langchain`` vs ``threads``), so a problem only
becomes buildable when a second, independent source reports it.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import dataclass, field, asdict
from datetime import date, timedelta
from pathlib import Path

STOPWORDS = {
    "a", "an", "the", "is", "are", "was", "when", "with", "without", "on",
    "in", "of", "to", "and", "or", "for", "bug", "issue", "error", "fails",
    "failing", "broken", "help", "please", "after", "before", "from",
}

_REPRO_RE = re.compile(
    r"```|traceback|stack ?trace|reproduc|minimal example|expected:|actual:",
    re.IGNORECASE,
)
_WORKAROUND_RE = re.compile(r"workaround|temporary fix|manual fix|selain itu|jalan pintas", re.IGNORECASE)
_NO_WORKAROUND_RE = re.compile(
    r"no workaround|tidak ada workaround|without workaround|no fix yet", re.IGNORECASE
)
_EXISTING_FIX_RE = re.compile(
    r"fix on (my|a) fork|already (fixed|have a fix)|tested fix|branch fix/|happy to open (the )?pr|"
    r"sudah (membuat|ada) (fix|perbaikan)|sudah di-fix|sudah diperbaiki",
    re.IGNORECASE,
)
_ISSUE_URL_RE = re.compile(r"https://github\.com/([\w.-]+/[\w.-]+)/issues/(\d+)")
_LINK_CELL_RE = re.compile(r"\[([^\]]+)\]\((https://github\.com/[^)]+)\)")


def title_key(title: str) -> str:
    """Stable fingerprint key for a problem title (order-independent)."""
    words = re.findall(r"[a-z0-9_]+", title.lower())
    kept = sorted({w for w in words if w not in STOPWORDS and len(w) > 1})
    return " ".join(kept[:14])


def fingerprint(title: str) -> str:
    return hashlib.sha1(title_key(title).encode()).hexdigest()[:12]


def has_repro(text: str) -> bool:
    return bool(_REPRO_RE.search(text or ""))


def has_workaround(text: str) -> bool:
    if _NO_WORKAROUND_RE.search(text or ""):
        return False
    return bool(_WORKAROUND_RE.search(text or ""))


def has_existing_fix(text: str) -> bool:
    return bool(_EXISTING_FIX_RE.search(text or ""))


@dataclass
class Candidate:
    key: str
    title: str
    status: str = "BARU"  # BARU | TUNDA | READY | DIBANGUN | SELESAI | DITOLAK
    sources: list = field(default_factory=list)  # {kind,url,date,quote}
    repos: list = field(default_factory=list)
    numbers: dict = field(default_factory=dict)  # repo -> [issue numbers]
    created: str = ""
    comments: int = 0
    reactions: int = 0
    repro: bool = False
    workaround: bool = False
    existing_fix: bool = False
    verdict: str = ""
    notes: str = ""
    updated_at: float = 0.0

    @property
    def b(self) -> int:
        """Independent evidence count: distinct source kinds."""
        return len({s.get("kind", "") for s in self.sources if s.get("kind")})

    def score(self) -> dict:
        """Transparent heuristic (v1). Analyst bot/human review is final."""
        points = 0
        reasons = []
        if self.repro:
            points += 2; reasons.append("repro konkret (+2)")
        if self.comments >= 5:
            points += 1; reasons.append("komentar >=5 (+1)")
        if self.reactions >= 3:
            points += 1; reasons.append("reaksi >=3 (+1)")
        if not self.workaround:
            points += 1; reasons.append("tanpa workaround jelas (+1)")
        if len(set(self.repos)) >= 2 or self.b >= 2:
            points += 2; reasons.append("lintas sumber/repo (+2)")
        if self.existing_fix:
            points -= 3; reasons.append("klaim fix sudah ada di fork/PR (-3)")
        return {"points": points, "b": self.b, "reasons": reasons}

    def auto_status(self) -> str:
        """READY only when evidence repeats and no one already owns the fix."""
        if self.existing_fix:
            return "TUNDA"
        if self.b >= 2 and self.score()["points"] >= 5:
            return "READY"
        return "TUNDA" if self.sources else self.status

    def to_dict(self) -> dict:
        d = asdict(self)
        d["score"] = self.score()
        return d


class Ledger:
    def __init__(self, path=None):
        self.path = Path(path) if path else None
        self.candidates: dict[str, Candidate] = {}
        if self.path and self.path.exists():
            raw = json.loads(self.path.read_text())
            for item in raw.get("candidates", []):
                c = Candidate(**{k: item[k] for k in Candidate.__dataclass_fields__ if k in item})
                self.candidates[c.key] = c

    def save(self):
        if not self.path:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"candidates": [c.to_dict() for c in self.ranked()]}
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False))
        tmp.replace(self.path)

    def get_or_create(self, title: str, key: str | None = None) -> Candidate:
        key = key or fingerprint(title)
        if key not in self.candidates:
            self.candidates[key] = Candidate(key=key, title=title)
        return self.candidates[key]

    def add_source(self, cand: Candidate, kind: str, url: str, date: str = "",
                   quote: str = "", repo: str = "", number=None):
        entry = {"kind": kind, "url": url, "date": date, "quote": quote[:300]}
        if not any(s["url"] == url and s["kind"] == kind for s in cand.sources):
            cand.sources.append(entry)
        if repo:
            if repo not in cand.repos:
                cand.repos.append(repo)
            if number is not None:
                nums = cand.numbers.setdefault(repo, [])
                if int(number) not in nums:
                    nums.append(int(number))
        cand.updated_at = time.time()
        if cand.status in ("BARU", "TUNDA"):
            cand.status = cand.auto_status() if cand.status != "BARU" or cand.b >= 2 else "TUNDA"
            if cand.b >= 1 and cand.status == "BARU":
                cand.status = "TUNDA"
        return cand

    def upsert_issue(self, issue: dict, repo: str):
        """issue: dict with title, url/html_url, number, created_at, comments, reactions, body."""
        title = issue.get("title", "")
        cand = self.get_or_create(title)
        cand.title = title or cand.title
        cand.created = issue.get("created_at", cand.created)
        cand.comments = max(cand.comments, int(issue.get("comments", 0) or 0))
        raw_reactions = issue.get("reactions", 0)
        if isinstance(raw_reactions, dict):
            raw_reactions = raw_reactions.get("total_count", 0)
        try:
            cand.reactions = max(cand.reactions, int(raw_reactions or 0))
        except (TypeError, ValueError):
            pass
        body = issue.get("body", "") or ""
        cand.repro = cand.repro or has_repro(body + " " + title)
        cand.workaround = cand.workaround or has_workaround(body)
        cand.existing_fix = cand.existing_fix or has_existing_fix(body)
        url = issue.get("html_url") or issue.get("url", "")
        self.add_source(cand, f"github:{repo}", url, date=issue.get("created_at", ""),
                        quote=body[:200], repo=repo, number=issue.get("number"))
        return cand

    def upsert_comments(self, cand: Candidate, comments: list[dict]):
        """Scan issue comments for existing-fix claims (not only the issue body).

        A comment is not independent evidence, so it never adds a source or
        raises ``b``: a claimed fix just blocks READY and is recorded in notes.
        Returns the first matching comment, or None.
        """
        for comment in comments:
            body = comment.get("body", "") or ""
            if not has_existing_fix(body):
                continue
            cand.existing_fix = True
            url = comment.get("html_url") or comment.get("url", "")
            note = f"Klaim fix sudah ada di komentar: {url}".strip()
            if note not in cand.notes:
                cand.notes = (cand.notes + " " + note).strip()
            if cand.status in ("BARU", "TUNDA", "READY"):
                cand.status = cand.auto_status()
            cand.updated_at = time.time()
            return comment
        return None

    def add_external(self, key: str, kind: str, url: str, quote: str = "", date: str = ""):
        cand = self.candidates.get(key)
        if cand is None:
            raise KeyError(f"candidate key not found: {key}")
        cand.notes = (cand.notes + " " + quote[:200]).strip()
        return self.add_source(cand, kind, url, date=date, quote=quote)

    def update_candidate(self, key: str, status=None, verdict=None, notes=None,
                         existing_fix=None, workaround=None):
        cand = self.candidates.get(key)
        if cand is None:
            raise KeyError(f"candidate key not found: {key}")
        if status:
            cand.status = status
        if verdict is not None:
            cand.verdict = verdict
        if notes is not None:
            cand.notes = notes
        if existing_fix is not None:
            cand.existing_fix = bool(existing_fix)
        if workaround is not None:
            cand.workaround = bool(workaround)
        cand.updated_at = time.time()
        return cand

    def ranked(self) -> list[Candidate]:
        return sorted(self.candidates.values(),
                      key=lambda c: (c.b, c.score()["points"], c.comments), reverse=True)

    def find_by_url(self, url: str):
        for c in self.candidates.values():
            if any(s["url"] == url for s in c.sources):
                return c
        return None

    def find_by_problem_key(self, problem_key: str):
        """Match by shared title-key tokens (same problem, different wording)."""
        target = set(problem_key.split())
        best, best_overlap = None, 0
        for c in self.candidates.values():
            overlap = len(target & set(title_key(c.title).split()))
            if overlap > best_overlap:
                best, best_overlap = c, overlap
        return best if best_overlap >= 3 else None


def parse_recon_markdown(text: str):
    """Yield (repo, number, title, url, quote) from a recon report table."""
    for line in text.splitlines():
        if "github.com" not in line or "|" not in line:
            continue
        m_url = _ISSUE_URL_RE.search(line)
        m_link = _LINK_CELL_RE.search(line)
        if not m_url or not m_link:
            continue
        cells = [c.strip() for c in line.split("|")]
        quote = cells[3] if len(cells) > 3 else ""
        yield {
            "repo": m_url.group(1),
            "number": int(m_url.group(2)),
            "title": m_link.group(1).strip(),
            "url": m_url.group(0),
            "quote": quote.strip("` "),
        }


def seed_from_recon(ledger: Ledger, text: str) -> int:
    """Import a Scout recon markdown report into the ledger. Returns count."""
    count = 0
    for row in parse_recon_markdown(text):
        cand = ledger.get_or_create(row["title"])
        cand.repro = cand.repro or has_repro(row["quote"])
        cand.existing_fix = cand.existing_fix or has_existing_fix(row["quote"])
        ledger.add_source(cand, f"github:{row['repo']}", row["url"],
                          quote=row["quote"], repo=row["repo"], number=row["number"])
        count += 1
    return count


def render_report(ledger: Ledger, limit: int = 10) -> str:
    lines = [
        "# Laporan kandidat masalah (gh-issue-recon)",
        "",
        f"Total kandidat: {len(ledger.candidates)}",
        "",
        "| # | Judul | b (sumber) | Skor | Status | Repos | Alasan |",
        "|---|---|---|---|---|---|---|",
    ]
    for i, c in enumerate(ledger.ranked()[:limit], 1):
        sc = c.score()
        repos = ", ".join(c.repos) or "-"
        lines.append(
            f"| {i} | {c.title[:80]} | {c.b} | {sc['points']} | {c.status} | {repos} | {'; '.join(sc['reasons'])} |"
        )
    lines += ["", "Gate: READY hanya bila b>=2 (sumber independen) dan skor>=5 dan tidak ada klaim fix-existing."]
    return "\n".join(lines) + "\n"


def _week_source_counts(ledger: Ledger, cutoff: date) -> dict[str, int]:
    """Count sources per kind added on/after ``cutoff`` (undated sources skipped)."""
    counts: dict[str, int] = {}
    for c in ledger.candidates.values():
        for s in c.sources:
            try:
                day = date.fromisoformat((s.get("date") or "")[:10])
            except ValueError:
                continue
            if day >= cutoff:
                kind = s.get("kind", "")
                counts[kind] = counts.get(kind, 0) + 1
    return counts


def render_digest(ledger: Ledger, limit: int = 5, today=None) -> str:
    """Compact weekly digest: status counts, top candidates, new evidence, next action.

    ``today`` is an ISO date string or :class:`datetime.date`; it anchors the
    7-day evidence window so the output is reproducible in tests.
    """
    if today is None:
        today = date.today()
    elif isinstance(today, str):
        today = date.fromisoformat(today)
    cutoff = today - timedelta(days=7)

    counts: dict[str, int] = {}
    for c in ledger.candidates.values():
        counts[c.status] = counts.get(c.status, 0) + 1
    status_line = " · ".join(f"{k}: {counts[k]}" for k in sorted(counts)) or "kosong"

    lines = [
        f"# Digest ledger gh-issue-recon — {today.isoformat()}",
        "",
        f"Total kandidat: {len(ledger.candidates)} · {status_line}",
        "",
        f"## Teratas (maks {limit})",
        "",
        "| # | Judul | b | Skor | Status | Repos |",
        "|---|---|---|---|---|---|",
    ]
    for i, c in enumerate(ledger.ranked()[:limit], 1):
        sc = c.score()
        lines.append(
            f"| {i} | {c.title[:80]} | {c.b} | {sc['points']} | {c.status} | {', '.join(c.repos) or '-'} |"
        )

    week = _week_source_counts(ledger, cutoff)
    lines += ["", "## Bukti 7 hari terakhir", ""]
    if week:
        lines += [f"- {kind}: {n} sumber" for kind, n in sorted(week.items(), key=lambda kv: -kv[1])]
    else:
        lines.append("- belum ada sumber baru")

    ready = [c for c in ledger.candidates.values() if c.status == "READY"]
    lines += ["", "## Aksi berikut", ""]
    if ready:
        lines.append(f"- {len(ready)} kandidat READY siap dibangun: " + ", ".join(c.key for c in ready))
    else:
        best = [c for c in ledger.ranked() if c.b == 1][:3]
        hint = ", ".join(f"{c.key} ({c.score()['points']})" for c in best)
        tail = f" ({hint})" if hint else "."
        lines.append("- Tidak ada READY: buru bukti kedua untuk kandidat b=1 skor tertinggi" + tail)
    return "\n".join(lines) + "\n"
