import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from gh_issue_recon.core import (
    Ledger, fingerprint, has_existing_fix, has_repro, has_workaround,
    render_digest, seed_from_recon, title_key,
)

SAMPLE_RECON = """# Recon harian — contoh

| # | Permalink | Kutipan verbatim | Siapa terdampak |
|---|---|---|---|
| 1 | [Qdrant delete() without ids raises ValueError](https://github.com/langchain-ai/langchain/issues/42418) · 12 Des 2026 | `ValueError: Unsupported selector type` | Developer |
| 2 | [ValueError raises delete() without ids Qdrant](https://github.com/langchain-ai/langchain/issues/42418) · 12 Des 2026 | duplikat baris | Developer |
"""


class CoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ledger_path = Path(self.tmp.name) / "l.json"
        self.ledger = Ledger(self.ledger_path)

    def tearDown(self):
        self.tmp.cleanup()

    def test_title_key_ignores_order_and_stopwords(self):
        self.assertEqual(
            title_key("Bug: delete() fails when ids is None"),
            title_key("when ids is None delete fails bug"),
        )

    def test_fingerprint_stable(self):
        self.assertEqual(
            fingerprint("Stream close crashes QueueFull"),
            fingerprint("QueueFull crashes stream close"),
        )

    def test_signals(self):
        self.assertTrue(has_repro("Traceback ... ```python ...``` Expected: x Actual: y"))
        self.assertTrue(has_workaround("use the manual workaround for now"))
        self.assertFalse(has_workaround("There is no workaround reported"))
        self.assertTrue(has_existing_fix("I already have a tested fix on my fork, happy to open the PR"))

    def test_seed_and_dedup(self):
        n = seed_from_recon(self.ledger, SAMPLE_RECON)
        self.assertEqual(n, 2)
        self.assertEqual(len(self.ledger.candidates), 1)  # same token set -> same fingerprint
        self.ledger.save()
        self.assertEqual(len(Ledger(self.ledger_path).candidates), 1)

    def test_b_counts_independent_sources(self):
        seed_from_recon(self.ledger, SAMPLE_RECON)
        cand = next(iter(self.ledger.candidates.values()))
        self.assertEqual(cand.b, 1)
        self.ledger.add_external(cand.key, "threads", "https://www.threads.net/t/abc", quote="same problem")
        self.assertEqual(cand.b, 2)
        self.ledger.add_external(cand.key, "threads", "https://www.threads.net/t/abc", quote="dup")
        self.assertEqual(cand.b, 2)

    def test_existing_fix_blocks_ready(self):
        self.ledger.upsert_issue({
            "title": "delete without ids raises ValueError",
            "html_url": "https://github.com/x/y/issues/1",
            "number": 1, "created_at": "2026-12-01", "comments": 9,
            "reactions": {"total_count": 5},
            "body": "Traceback ```code``` I already have a tested fix on my fork",
        }, "x/y")
        cand = next(iter(self.ledger.candidates.values()))
        self.ledger.add_external(cand.key, "hn", "https://news.ycombinator.com/item?id=1")
        self.assertTrue(cand.existing_fix)
        self.assertEqual(cand.auto_status(), "TUNDA")  # never READY while someone owns the fix

    def test_update_candidate_sets_existing_fix(self):
        seed_from_recon(self.ledger, SAMPLE_RECON)
        cand = next(iter(self.ledger.candidates.values()))
        self.ledger.update_candidate(cand.key, status="TUNDA", verdict="Tunda",
                                     notes="fix diklaim di fork orang lain", existing_fix=True)
        self.assertEqual(cand.status, "TUNDA")
        self.assertTrue(cand.existing_fix)
        self.assertEqual(cand.auto_status(), "TUNDA")

    def test_ready_when_repeated_and_clean(self):
        self.ledger.upsert_issue({
            "title": "stream close QueueFull pump deadlock",
            "html_url": "https://github.com/x/y/issues/2",
            "number": 2, "created_at": "2026-12-01", "comments": 6,
            "reactions": {"total_count": 4},
            "body": "Traceback ```repro``` Expected: close Actual: QueueFull. No workaround reported.",
        }, "x/y")
        cand = next(iter(self.ledger.candidates.values()))
        self.ledger.add_external(cand.key, "reddit", "https://reddit.com/r/example/1")
        self.assertEqual(cand.b, 2)
        self.assertEqual(cand.auto_status(), "READY")

    def test_comment_existing_fix_blocks_ready(self):
        self.ledger.upsert_issue({
            "title": "delete without ids raises ValueError",
            "html_url": "https://github.com/x/y/issues/3",
            "number": 3, "created_at": "2026-12-01", "comments": 4,
            "reactions": {"total_count": 4},
            "body": "Traceback ```code``` Expected: delete Actual: ValueError. No workaround reported.",
        }, "x/y")
        cand = next(iter(self.ledger.candidates.values()))
        self.ledger.add_external(cand.key, "reddit", "https://reddit.com/r/example/3")
        self.assertEqual(cand.auto_status(), "READY")
        cand.status = "READY"
        hit = self.ledger.upsert_comments(cand, [
            {"body": "Same here, thanks for the repro.",
             "html_url": "https://github.com/x/y/issues/3#issuecomment-1"},
            {"body": "I already have a tested fix on my fork, branch fix/qdrant-none-ids.",
             "html_url": "https://github.com/x/y/issues/3#issuecomment-2"},
        ])
        self.assertIsNotNone(hit)
        self.assertTrue(cand.existing_fix)
        self.assertEqual(cand.status, "TUNDA")
        self.assertEqual(cand.b, 2)  # a comment is not independent evidence
        self.assertIn("issuecomment-2", cand.notes)

    def test_digest_counts_top_and_week_evidence(self):
        seed_from_recon(self.ledger, SAMPLE_RECON)
        cand = next(iter(self.ledger.candidates.values()))
        self.ledger.add_external(cand.key, "threads", "https://www.threads.net/t/new",
                                 date="2026-12-15")
        self.ledger.add_external(cand.key, "hn", "https://news.ycombinator.com/item?id=old",
                                 date="2025-01-01")
        text = render_digest(self.ledger, limit=3, today="2026-12-16")
        self.assertIn("Total kandidat: 1", text)
        self.assertIn("TUNDA: 1", text)
        self.assertIn(cand.title[:40], text)
        self.assertIn("- threads: 1 sumber", text)   # inside the 7-day window
        self.assertNotIn("hn: 1 sumber", text)       # older than the window
        self.assertIn("Tidak ada READY", text)

    def test_digest_lists_ready_candidates(self):
        self.ledger.upsert_issue({
            "title": "stream close QueueFull pump deadlock",
            "html_url": "https://github.com/x/y/issues/4",
            "number": 4, "created_at": "2026-12-01", "comments": 6,
            "reactions": {"total_count": 4},
            "body": "Traceback ```repro``` Expected: close Actual: QueueFull. No workaround reported.",
        }, "x/y")
        cand = next(iter(self.ledger.candidates.values()))
        self.ledger.add_external(cand.key, "reddit", "https://reddit.com/r/example/4")
        cand.status = "READY"
        text = render_digest(self.ledger, today="2026-12-16")
        self.assertIn("1 kandidat READY siap dibangun", text)
        self.assertIn(cand.key, text)

    def test_comments_without_fix_claim_change_nothing(self):
        seed_from_recon(self.ledger, SAMPLE_RECON)
        cand = next(iter(self.ledger.candidates.values()))
        hit = self.ledger.upsert_comments(cand, [
            {"body": "Can reproduce on 0.3.1 too.",
             "html_url": "https://github.com/x/y/issues/1#issuecomment-9"},
        ])
        self.assertIsNone(hit)
        self.assertFalse(cand.existing_fix)


if __name__ == "__main__":
    unittest.main()
