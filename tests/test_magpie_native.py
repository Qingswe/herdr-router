"""Live Magpie `quota.windows` format: read-only, conservative eligibility."""

import json
import time
import unittest
from pathlib import Path

from router.adapters import usage_magpie as um
from router.core.usage import evaluate_eligibility

NOW = 1_800_000_000.0
ISO = "2027-01-15T08:00:00+00:00"
RESET = "2027-01-16T08:00:00+00:00"


def _entry(provider="codex", user="alice", windows=None, at=ISO, name=None):
    return {
        "at": at,
        "quota": {"provider": provider, "name": name or provider, "plan": "pro", "user": user,
                  "windows": windows if windows is not None else []},
        "spans": [{"span": 604800000000000}],
    }


class MagpieNativeTest(unittest.TestCase):
    def test_display_and_limit_windows_take_tightest_constraint(self):
        data = {
            "workbuddy/alice": _entry("workbuddy", "alice", [
                {"name": "Credits", "used": 42.27, "limit": 500, "display": "42.27 / 500", "resetsAt": RESET},
                {"name": "Extra credits", "display": "0 / 304", "aside": True},
                {"name": "Total credits", "display": "42.27 / 804", "resetsAt": RESET},
                {"name": "Information only", "aside": True},
            ]),
        }
        snaps = um.parse_snapshots(data, now=NOW)
        self.assertEqual(len(snaps), 1)
        s = snaps[0]
        self.assertEqual(s.pool_id, "workbuddy/alice")
        self.assertEqual(s.certainty, "fresh")
        self.assertEqual(len(s.windows), 3)  # informational aside window skipped
        self.assertEqual([w.remaining_ratio for w in s.windows], [0.91546, 1.0, 0.947425])
        self.assertIsNotNone(s.windows[0].reset_at)
        result = evaluate_eligibility(snaps, now=NOW)
        self.assertEqual(result.status, "eligible")
        self.assertEqual(result.pools[0].remaining_ratio, 0.91546)

    def test_currency_display_and_limit_only(self):
        data = {"cursor/bob": _entry("cursor", "bob", [
            {"name": "On-demand", "display": "$0.00 / $2.00", "resetsAt": RESET},
            {"name": "MCP", "used": 18, "limit": 100, "aside": True},
        ])}
        snaps = um.parse_snapshots(data, now=NOW)
        self.assertEqual(snaps[0].certainty, "fresh")
        self.assertEqual([w.remaining_ratio for w in snaps[0].windows], [1.0, 0.82])

    def test_shared_pool_is_counted_once_with_tightest_window(self):
        data = {
            "codex/alice": _entry("codex", "alice", [{"name": "5 hours", "display": "10 / 100"}]),
            "codex-cli/alice": _entry("codex", "alice", [{"name": "5 hours", "display": "80 / 100"}]),
        }
        snaps = um.parse_snapshots(data, now=NOW)
        result = evaluate_eligibility(snaps, now=NOW)
        self.assertEqual(len(snaps), 2)
        self.assertEqual(len(result.pools), 1)
        self.assertEqual(result.pools[0].status, "eligible")
        self.assertEqual(result.pools[0].remaining_ratio, 0.2)
        self.assertEqual(result.pools[0].accounts, ("codex/alice", "codex-cli/alice"))

    def test_confirmed_exhaustion_prompts_new_choice(self):
        data = {"zcode/zcode": _entry("zcode", "ZCode", [
            {"name": "MCP · Month", "used": 100, "limit": 100, "display": "100 / 100", "resetsAt": RESET},
        ])}
        snaps = um.parse_snapshots(data, now=NOW)
        self.assertEqual(snaps[0].certainty, "exhausted")
        result = evaluate_eligibility(snaps, now=NOW)
        self.assertEqual(result.status, "exhausted")
        self.assertIn("重新选择", result.message)

    def test_missing_ceiling_is_unknown_never_exhausted(self):
        data = {"codex/alice": _entry("codex", "alice", [
            {"name": "7 days", "used": 2, "credits": True, "resetsAt": RESET},
            {"name": "5 hours", "used": 0},
        ])}
        snaps = um.parse_snapshots(data, now=NOW)
        self.assertEqual(snaps[0].certainty, "unknown")
        self.assertEqual(evaluate_eligibility(snaps, now=NOW).status, "unknown")

    def test_stale_observation_and_past_reset_are_not_adopted(self):
        stale = {"workbuddy/alice": _entry("workbuddy", "alice",
                                          [{"name": "Credits", "display": "10 / 100"}],
                                          at="2027-01-15T07:50:00+00:00")}
        self.assertEqual(um.parse_snapshots(stale, now=NOW)[0].certainty, "stale")
        expired = {"workbuddy/alice": _entry("workbuddy", "alice", [
            {"name": "Credits", "display": "10 / 100", "resetsAt": "2027-01-15T07:59:00+00:00"},
        ])}
        self.assertEqual(um.parse_snapshots(expired, now=NOW)[0].certainty, "stale")
        # Stale windows are never auto-adopted as eligible or exhausted.
        self.assertEqual(evaluate_eligibility(um.parse_snapshots(stale, now=NOW), now=NOW).status, "unknown")

    def test_invalid_display_and_future_observation_are_unknown(self):
        data = {
            "bad/alice": _entry("bad", "alice", [{"name": "Credits", "display": "nope / 100"}]),
            "future/alice": _entry("future", "alice", [{"name": "Credits", "display": "1 / 100"}],
                                   at="2027-01-16T08:00:00+00:00"),
        }
        for snap in um.parse_snapshots(data, now=NOW):
            self.assertEqual(snap.certainty, "unknown")

    def test_single_entry_and_wrapped_document(self):
        single = _entry("codex", "alice", [{"name": "5 hours", "display": "25 / 100"}])
        self.assertEqual(um.parse_snapshots(single, now=NOW)[0].certainty, "fresh")
        wrapped = {"observed_at": ISO, "certainty": "fresh", "codex/alice": single}
        self.assertEqual(um.parse_snapshots(wrapped, now=NOW)[0].pool_id, "codex/alice")

    def test_legacy_accounts_shape_still_parses(self):
        legacy = {"accounts": [{"account_id": "dev", "pool_id": "team", "windows": [
            {"pool": "hour", "remaining_ratio": 0.75}, {"pool": "week", "remaining_ratio": 0.2}]}]}
        snaps = um.parse_snapshots(legacy, now=NOW, modified_at=NOW)
        self.assertEqual(len(snaps), 1)
        self.assertEqual(evaluate_eligibility(snaps, now=NOW).pools[0].remaining_ratio, 0.2)

    def test_local_magpie_file_is_read_conservatively(self):
        path = Path.home() / ".config/magpie/quotas.json"
        try:
            if not path.is_file():
                self.skipTest("no local Magpie file")
        except PermissionError:
            # A sandbox can deny even stat(). The adapter must report uncertainty.
            blocked = um.read_snapshots(path)
            self.assertEqual(evaluate_eligibility(blocked).status, "unknown")
            return
        snaps = um.read_snapshots(path)
        self.assertGreaterEqual(len(snaps), 1)
        result = evaluate_eligibility(snaps)
        self.assertIn(result.status, ("eligible", "unknown", "exhausted"))
        # Conservative: an unconfirmed pool never becomes confirmed exhaustion.
        if result.status == "exhausted":
            self.assertTrue(all(p.status == "exhausted" for p in result.pools))
        else:
            self.assertTrue(any(p.status != "exhausted" for p in result.pools))


if __name__ == "__main__":
    unittest.main()
