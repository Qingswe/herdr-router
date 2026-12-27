"""Offline compatibility checks for the v3 policy and the original CLI contracts."""

import contextlib
import copy
import io
import json
import os
import tempfile
import unittest
from functools import partial
from pathlib import Path
from unittest import mock

from router import cli, model, score
from router.assessors import classify, systemone
from router.core import policy, score as scoring


class LayerTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(mock.patch.dict(os.environ, {
            "HERDR_PLUGIN_CONFIG_DIR": str(self.root / "config"),
            "HERDR_PLUGIN_STATE_DIR": str(self.root / "state"),
        }))
        self.v3 = model.load_default()
        self.v3["version"] = 3
        del self.v3["dispatch"]["adapter"]
        self.path = self.root / "v3.json"
        self.path.write_text(json.dumps(self.v3), encoding="utf-8")

    def test_load_v3_is_read_only_and_migration_is_idempotent(self):
        before = self.path.read_bytes()
        loaded = model.load(self.path)
        self.assertEqual(loaded, model.load_default())
        self.assertEqual(policy.migrate(loaded), loaded)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(list(self.root.iterdir()), [self.path])

    def test_v3_save_preserves_extensions_and_original_backup(self):
        original = self.path.read_bytes()
        self.v3["dispatch"]["custom"] = {"n": 2}
        self.v3["local"] = ["custom"]
        before = copy.deepcopy(self.v3)
        model.save(self.v3, path=self.path)
        self.assertEqual(self.v3, before)
        saved = json.loads(self.path.read_bytes())
        self.assertEqual(saved, dict(before, version=4, dispatch={"adapter": "herdr", **before["dispatch"]}))
        self.assertEqual(next((self.root / "policy.backups").glob("*.json")).read_bytes(), original)

    def test_unsupported_adapter_is_rejected_before_dispatch(self):
        loaded = model.load_default()
        loaded["dispatch"]["adapter"] = "unknown"
        with self.assertRaises(cli.herdr.HerdrError):
            cli.dispatch_settings(loaded)

    def test_core_ranks_all_profiles_using_jev_ratios(self):
        case = json.loads((Path(__file__).parent / "fixtures/rename.json").read_bytes())
        request = systemone.systemone_request(case["task"], self.v3)
        self.assertEqual(request["model"], "jev-1.13-free")
        self.assertEqual(set(request), {"state", "model", "questions"})
        a = systemone.parse_systemone(case["response"], self.v3)
        with mock.patch("shutil.which", side_effect=AssertionError), \
                mock.patch("subprocess.Popen", side_effect=AssertionError):
            ranking = scoring.rank(a, self.v3, which=lambda name: name)
        self.assertEqual(len(ranking), sum(p.get("enabled", True) for p in self.v3["profiles"]))
        self.assertGreater(len(ranking), 3)
        self.assertEqual(ranking[0].profile_id, "deepseek-flash")
        self.assertIs(score.penalty, scoring.penalty)
        for row in ranking:
            profile = policy.profile(self.v3, row.profile_id)
            self.assertEqual((row.total, row.breakdown), score.penalty(profile, a, self.v3))

    def test_preview_contracts_and_session_reads_create_no_state(self):
        case = json.loads((Path(__file__).parent / "fixtures/architecture.json").read_bytes())
        a = systemone.parse_systemone(case["response"], self.v3)
        self.enterContext(mock.patch.object(classify, "call_systemone", return_value=a))
        self.enterContext(mock.patch.object(cli, "decide", partial(score.decide, which=lambda name: name)))
        self.enterContext(mock.patch.object(cli, "dispatch", side_effect=AssertionError))
        self.enterContext(mock.patch("subprocess.Popen", side_effect=AssertionError))

        def invoke(*args):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(cli.main(list(args)), 0)
            return out.getvalue()

        args = [case["task"], "--json", "--cwd", str(self.root)]
        raw = invoke("--policy", str(self.path), "route", *args)
        self.assertEqual(invoke("route", *args), raw)
        route = json.loads(raw)
        self.assertEqual(set(route), {"profile_id", "profile_label", "kind", "model", "effort",
                                      "args", "prompt", "reason", "assessment", "ranking"})
        self.assertEqual(route["profile_id"], "opus-xhigh")
        self.assertEqual(route["assessment"]["source"], "systemone")
        self.assertGreater(len(route["ranking"]), 3)
        preview = json.loads(invoke("dispatch", *args, "--dry-run"))
        plan = preview.pop("workspace_plan")
        self.assertEqual(plan["mode"], "shared")
        self.assertEqual(preview, route)
        self.assertEqual(invoke("session", "list"), "No sessions recorded.\n")
        self.assertEqual(invoke("session", "list", "--json"), "[]\n")
        self.assertFalse(model.state_dir().exists())
