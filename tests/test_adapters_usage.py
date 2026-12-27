"""No accounts, external services or routing backends are contacted by these tests."""

import contextlib
from dataclasses import replace
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from router.adapters import alma_herdr, herdr, model, sessions, usage_magpie
from router.adapters.base import DispatchRequest
from router.adapters.direct_cli import DirectCLIAdapter
from router.adapters.http_mcp import HttpMcpAdapter
from router.adapters.rex import RexAdapter
from router.core.policy import ADAPTERS, validate_dispatch, valid_endpoint
from router.core.usage import UsageSnapshot, UsageWindow, evaluate_eligibility
from router.host import cli, dispatch
from router.host.score import Decision


def account(name, *ratios, pool=None, certainty="fresh"):
    windows = tuple(UsageWindow(str(index), ratio) for index, ratio in enumerate(ratios))
    return UsageSnapshot(name, "magpie", 1000, certainty, windows, pool)


class EligibilityTests(unittest.TestCase):
    def test_pool_aliases_and_multiple_windows(self):
        result = evaluate_eligibility([account("a", 0.9, 0.2, pool="s"),
                                       account("b", 0.7, pool="s"), account("c", 0.3)])
        self.assertEqual(result.status, "eligible")
        self.assertEqual([p.remaining_ratio for p in result.pools], [0.3, 0.2])
        self.assertEqual(result.pools[1].accounts, ("a", "b"))

    def test_only_confirmed_exhaustion_prompts_for_reselection(self):
        empty = account("a", 1, 0)
        result = evaluate_eligibility([empty, account("b", certainty="exhausted")])
        self.assertEqual(result.status, "exhausted")
        self.assertIn("重新选择", result.message)
        for other in (account("b", 0, certainty="stale"), account("b", certainty="unknown"),
                      account("b", True), account("b", float("nan")), account("b", -1)):
            self.assertEqual(evaluate_eligibility([empty, other]).status, "unknown")
        self.assertEqual(evaluate_eligibility([]).status, "unknown")
        self.assertEqual(evaluate_eligibility([empty, account("b", 0.01)]).status, "eligible")

    def test_expired_reset_and_bad_data_never_count_as_empty(self):
        sample = {"account_id": "a", "observed_at": 998, "windows": [{"remaining_ratio": 0}]}
        parse = lambda entry: usage_magpie.parse_snapshots(entry, now=1000)[0]
        self.assertEqual(parse(sample).certainty, "exhausted")
        self.assertEqual(parse(dict(sample, observed_at=100)).certainty, "stale")
        self.assertEqual(parse(dict(sample, windows=[{"remaining_ratio": 0, "reset_at": 999}])).certainty, "stale")
        for change in ({"error": "probe failed"}, {"windows": []}, {"observed_at": "bad"},
                       {"windows": [{"remaining_ratio": -2}]}, {"windows": [None]}, {"certainty": "unknown"}):
            self.assertEqual(parse(dict(sample, **change)).certainty, "unknown")

    def test_failed_source_with_saved_zero_is_not_exhausted(self):
        item = {"account_id": "a", "windows": [{"remaining_ratio": 0}]}
        for state in ({"ok": False}, {"certainty": "unknown"}, {"certainty": "stale"}):
            rows = usage_magpie.parse_snapshots(dict(state, observed_at=990, accounts=[item]), now=1000)
            self.assertEqual(evaluate_eligibility(rows).status, "unknown")
        row = usage_magpie.parse_snapshots(dict(item, ok=False, observed_at=990), now=1000)[0]
        self.assertEqual(row.certainty, "unknown")

    def test_host_shares_cached_read_and_observes_ttl(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "quotas.json"
            item = {"account_id": "a", "windows": [{"remaining_ratio": 0.2}]}
            path.write_text(json.dumps(item))
            with patch.object(usage_magpie, "_load", wraps=usage_magpie._load) as read:
                self.assertEqual(dispatch.usage_status(path, "a").status, "eligible")
                self.assertEqual(dispatch.usage_status(str(path), "a").status, "eligible")
                self.assertEqual(read.call_count, 1)
                with patch.object(usage_magpie.time, "monotonic", return_value=time.monotonic() + 20):
                    dispatch.usage_status(path)
                self.assertEqual(read.call_count, 2)

    def test_file_and_directory_cache_do_not_write_the_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "quotas.json"
            row = {"pool_id": "shared", "windows": {"daily": {"remaining_ratio": 0.8},
                                                    "monthly": {"remainingPercent": 30}}}
            path.write_text(json.dumps({"accounts": {"one": row}}))
            before = (path.read_bytes(), path.stat().st_mtime_ns)
            reader = usage_magpie.MagpieUsage(tmp, cache_ttl_s=60)
            with patch.object(usage_magpie, "_load", wraps=usage_magpie._load) as read:
                one = reader.read()
                self.assertEqual(one, reader.read())
                self.assertEqual(read.call_count, 1)
                with patch.object(usage_magpie.time, "time", return_value=time.time() + 1000):
                    self.assertEqual(reader.read()[0].certainty, "stale")
            self.assertEqual(one, usage_magpie.read_snapshots(path))
            self.assertEqual(evaluate_eligibility(one).pools[0].remaining_ratio, 0.3)
            self.assertEqual((path.read_bytes(), path.stat().st_mtime_ns), before)
            self.assertEqual(list(path.parent.iterdir()), [path])

    def test_usage_cli_reports_shared_pools_without_loading_policy(self):
        with tempfile.TemporaryDirectory() as tmp:
            row = {"pool_id": "x", "windows": [{"remaining_ratio": 0}]}
            path = Path(tmp) / "quotas.json"
            path.write_text(json.dumps({"accounts": {"a": row, "b": row}}))
            with patch.object(model, "load", side_effect=AssertionError), \
                    contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(cli.main(["usage", "--path", tmp, "--account", "a", "--json"]), 1)
            report = json.loads(out.getvalue())
            self.assertEqual(report["status"], "exhausted")
            self.assertIn("重新选择", report["message"])
            self.assertEqual(len(report["pools"]), 1)
            self.assertEqual(report["pools"][0]["accounts"], ["a", "b"])

    def test_missing_malformed_and_timeout_are_unknown(self):
        with tempfile.TemporaryDirectory() as tmp:
            reader = usage_magpie.MagpieUsage(tmp, cache_ttl_s=0)
            self.assertEqual(reader.read()[0].certainty, "unknown")
            path = Path(tmp) / "quotas.json"
            self.assertFalse(path.exists())
            path.write_text("{")
            self.assertEqual(reader.read()[0].certainty, "unknown")
            release = threading.Event()
            def blocked(_):
                release.wait(3)
                return None, None
            try:
                with patch.object(usage_magpie, "_load", side_effect=blocked) as read:
                    reader = usage_magpie.MagpieUsage(tmp, timeout_s=0.05)
                    start = time.monotonic()
                    for _ in range(2):
                        self.assertEqual(reader.read()[0].certainty, "unknown")
                    self.assertLess(time.monotonic() - start, 1)
                    self.assertEqual(read.call_count, 1)
            finally:
                release.set()


ALMA = {"computer_id": "paired-42", "workspace_id": "work-12", "project": "/chosen"}
REX = {"host": "fixture", "caller": "codex", "project": "TaskRouter"}
HTTP = {"endpoint": "https://example.invalid/tools", "token_env": "TEST_ROUTER_TOKEN"}
CONFIGS = {"herdr": {}, "direct_cli": {"argv": [sys.executable, "-V"]},
           "alma_herdr": ALMA, "rex": REX, "http_mcp": HTTP}


class AdapterTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, {"TASK_ROUTER_STATE_DIR": str(self.root / "state"),
                                                  "TASK_ROUTER_CONFIG_DIR": str(self.root / "config")}))
        self.req = DispatchRequest("检查工作 & $(not-a-command)", str(self.root), "codex",
                                   authorized=True, task_id="sample-1")

    def test_default_and_uniform_contract_without_auth(self):
        self.assertEqual(dispatch.get_adapter({}).name, "herdr")
        for name in ADAPTERS:
            cfg = {"adapter": name, name: CONFIGS[name]}
            self.assertEqual(validate_dispatch({"dispatch": cfg}), [])
            adapter = dispatch.get_adapter(cfg)
            self.assertEqual(adapter.capabilities()["adapter"], name)
            with patch("subprocess.run", side_effect=AssertionError):
                result = adapter.dispatch(replace(self.req, authorized=False))
            self.assertEqual(result.error, "authorization_required")
            self.assertEqual(result.prompt_status, "not_sent")
            self.assertEqual(adapter.wait(result), adapter.inspect(result))
            self.assertTrue({"dispatch_id", "stage", "status", "prompt_status", "session_id", "recovery",
                             "adapter", "target_ref", "authorization"} <= result.to_dict().keys())
        with self.assertRaises(ValueError):
            dispatch.get_adapter({"adapter": "unknown"})

    def test_reject_invalid_config_before_any_io(self):
        for name, options in (("direct_cli", {"argv": "unsafe string"}), ("direct_cli", {"argv": ["cmd"], "shell": True}),
                              ("rex", dict(REX, host="auto")), ("http_mcp", dict(HTTP, token="inline")),
                              ("alma_herdr", dict(ALMA, computer_id="auto")),
                              ("alma_herdr", dict(ALMA, require_explicit_authorization=1)),
                              ("alma_herdr", dict(ALMA, require_explicit_authorization=False))):
            with self.subTest(name=name, options=options):
                settings = {"adapter": name, name: options}
                self.assertTrue(validate_dispatch({"dispatch": settings}))
                with patch("subprocess.run", side_effect=AssertionError):
                    self.assertEqual(dispatch.get_adapter(settings).dispatch(self.req).status, "failed")

    def test_direct_real_child_exact_stdin_and_argv(self):
        marker = self.root / "child.json"
        script = ("import json,sys,pathlib;pathlib.Path('child.json').write_text("
                  "json.dumps([sys.argv[1:],sys.stdin.buffer.read().decode()]))")
        adapter = DirectCLIAdapter({"argv": [sys.executable, "-c", script, "a & b"]})
        req = replace(self.req, args=("--model", "$(literal)"))
        receipt = adapter.dispatch(req)
        self.assertEqual(receipt.prompt_status, "confirmed")
        self.assertEqual(json.loads(marker.read_bytes()), [["a & b", "--model", "$(literal)"], req.prompt])

    def test_direct_real_timeout_never_resends(self):
        script = "import time;time.sleep(5)"
        adapter = DirectCLIAdapter({"argv": [sys.executable, "-c", script], "timeout_s": 0.12})
        with patch.object(subprocess, "run", wraps=subprocess.run) as run:
            result = adapter.dispatch(self.req)
            self.assertEqual(result.status, "unknown")
            self.assertEqual(adapter.wait(result).prompt_status, "unknown")
            self.assertEqual(run.call_count, 1)
            self.assertIs(run.call_args.kwargs["shell"], False)

    def test_alma_workspace_matches_before_new_chat(self):
        fleet = {"computers": [{"id": "paired-42", "local": False, "online": True,
                                "workspaces": [{"id": "work-12", "folder": "/chosen"}]}]}
        where = "Use: --computer paired-42 --workspace work-12"
        card = '✅ Herdr chat started: p1 [codex] in "work" on "mini" (paired-42)'
        adapter = alma_herdr.AlmaHerdrAdapter(ALMA)
        with patch.object(alma_herdr, "_alma", side_effect=[json.dumps(fleet), where, card]) as call:
            result = adapter.dispatch(replace(self.req, model="example"))
            self.assertEqual(result.prompt_status, "confirmed")
            self.assertEqual(result.target_ref["pane_id"], "p1")
            self.assertEqual(call.call_args_list[0].args, ("computers", "--workspaces", "--json"))
            self.assertEqual(call.call_args_list[1].args, ("where", "--workspace", "/chosen"))
            self.assertEqual(call.call_args.args[-1], self.req.prompt)
            self.assertEqual(call.call_count, 3)
        for hint in ("Use: --computer other --workspace work-12", where + "\n" + where, ""):
            with patch.object(alma_herdr, "_alma", side_effect=[json.dumps(fleet), hint]) as call:
                self.assertEqual(adapter.dispatch(self.req).error, "where_mismatch")
                self.assertEqual(call.call_count, 2)
        fleet["computers"][0]["online"] = False
        with patch.object(alma_herdr, "_alma", return_value=json.dumps(fleet)) as call:
            self.assertEqual(adapter.dispatch(self.req).error, "computer_unavailable")
            self.assertEqual(call.call_count, 1)

    def test_alma_local_requires_exact_id_and_no_computer_flag(self):
        fleet = {"computers": [{"id": None, "local": True, "online": True,
                                "workspaces": [{"id": "work-12", "folder": "/chosen"}]}]}
        where = "Use: --workspace work-12  (this computer: no --computer)"
        adapter = alma_herdr.AlmaHerdrAdapter(dict(ALMA, computer_id="local"))
        with patch.object(alma_herdr, "_alma", side_effect=[json.dumps(fleet), where, "not a receipt"]) as call:
            self.assertEqual(adapter.dispatch(self.req).prompt_status, "unknown")
            self.assertEqual(call.call_args_list[1].args[-1], "work-12")
            self.assertNotIn("--computer", call.call_args.args)
            self.assertEqual(call.call_count, 3)

    def test_rex_one_launch_and_original_receipt(self):
        common = dict(ok=True, route="rex", key="sample-1", host="fixture", project="TaskRouter", client="codex")
        preview = dict(common, action="preview", started=False)
        receipt = dict(common, state="running", started=True, repeated=True, session_id="sid", block_id="block")
        def reply(item):
            return subprocess.CompletedProcess([], 0, json.dumps(item).encode())
        adapter = RexAdapter(REX)
        with patch("subprocess.run", side_effect=[reply(preview), reply(receipt)]) as run:
            result = adapter.dispatch(self.req)
            self.assertTrue(result.repeated)
            self.assertEqual(result.target_ref["session_id"], "sid")
            self.assertEqual(result.prompt_status, "confirmed")
            self.assertEqual(run.call_count, 2)
            self.assertNotIn("--launch", run.call_args_list[0].args[0])
            self.assertNotIn("input", run.call_args_list[0].kwargs)
            self.assertEqual(run.call_args.kwargs["input"], self.req.prompt.encode())
            for call in run.call_args_list:
                argv = call.args[0]
                self.assertEqual(argv[argv.index("--task-id") + 1], "sample-1")
                self.assertIn("--rex", argv)
                self.assertNotIn(self.req.prompt, argv)
        with patch("subprocess.run", side_effect=[reply(preview), subprocess.TimeoutExpired([], 1)]) as run:
            result = adapter.dispatch(self.req)
            self.assertEqual(result.prompt_status, "unknown")
            self.assertEqual(result.target_ref["task_id"], "sample-1")
            self.assertEqual(run.call_count, 2)
        with patch("subprocess.run", return_value=reply(dict(preview, route="native"))) as run:
            self.assertEqual(adapter.dispatch(self.req).prompt_status, "not_sent")
            self.assertEqual(run.call_count, 1)

        pending = dict(receipt, ok=False, started=False, state="pending", project="/src/TaskRouter")
        with patch("subprocess.run", side_effect=[reply(preview), subprocess.CompletedProcess(
                [], 1, json.dumps(pending).encode())]) as run:
            result = adapter.dispatch(self.req)
            self.assertTrue(result.repeated)
            self.assertEqual(result.prompt_status, "unknown")
            self.assertEqual(result.target_ref["block_id"], "block")
            self.assertEqual(run.call_count, 2)

    def test_unsupported_parameters_not_silently_dropped(self):
        with patch("subprocess.run", side_effect=AssertionError):
            self.assertEqual(RexAdapter(REX).dispatch(replace(self.req, model="x")).error, "unsupported_model")
            self.assertEqual(alma_herdr.AlmaHerdrAdapter(ALMA).dispatch(
                replace(self.req, effort="high")).error, "unsupported_effort")
            self.assertEqual(RexAdapter(REX).dispatch(replace(self.req, task_id="bad key")).error, "invalid_task_id")

    def test_endpoint_restrictions(self):
        for url in ("https://example.org/submit", "http://127.0.0.1:9000", "http://[::1]/", "http://localhost/"):
            self.assertTrue(valid_endpoint(url), url)
        for url in (None, "file:///a", "http://0.0.0.0", "http://10.0.0.1", "http://localhost.evil",
                    "http://localhost@evil", "http://example.org", "https://", "http://[::1]evil",
                    "http://127.0.0.1:70000", "http://127.0.0.1\\@evil", "https://user:pwd@example.org"):
            self.assertFalse(valid_endpoint(url), url)

    def test_http_explicit_ack_without_redirects_or_token_leaks(self):
        adapter = HttpMcpAdapter(HTTP)
        with patch.dict(os.environ, TEST_ROUTER_TOKEN=""):
            self.assertEqual(adapter.dispatch(self.req).error, "token_unavailable")
        for code, data, status in ((200, {"ok": True}, "unknown"), (200, {"ack": 1}, "unknown"),
                                   (200, {"ack": True, "dispatch_id": "other"}, "unknown"),
                                   (200, {"ack": True, "ok": False}, "unknown"),
                                   (302, {"ack": True}, "unknown"), (200, {"ack": True}, "confirmed")):
            with patch.dict(os.environ, TEST_ROUTER_TOKEN="private-value"), \
                    patch("http.client.HTTPSConnection") as connection:
                client = connection.return_value
                client.getresponse.return_value.status = code
                client.getresponse.return_value.read.return_value = json.dumps(data).encode()
                receipt = adapter.dispatch(self.req)
                self.assertEqual(receipt.prompt_status, status)
                self.assertEqual(client.request.call_count, 1)
                self.assertEqual(client.request.call_args.args[3]["Authorization"], "Bearer private-value")
                self.assertNotIn("private-value", json.dumps(receipt.to_dict()))
                client.close.assert_called_once()

    def test_mcp_tool_ack_matches_request(self):
        adapter = HttpMcpAdapter({"endpoint": "http://[::1]:9000/mcp", "tool": "accept"})
        with patch("http.client.HTTPConnection") as connection:
            reply = connection.return_value.getresponse.return_value
            reply.status = 200
            reply.read.return_value = json.dumps({"jsonrpc": "2.0", "id": self.req.dispatch_id,
                                                   "result": {"structuredContent": {"ack": True}}}).encode()
            self.assertEqual(adapter.dispatch(self.req).prompt_status, "confirmed")
            body = json.loads(connection.return_value.request.call_args.args[2])
            self.assertEqual(body["method"], "tools/call")
            self.assertEqual(body["params"]["name"], "accept")
            reply.read.return_value = b'{"jsonrpc":"2.0","id":"wrong","result":{"ack":true}}'
            self.assertEqual(adapter.dispatch(self.req).prompt_status, "unknown")

    def test_herdr_contract_uses_one_checkpointed_session_per_request(self):
        adapter = dispatch.get_adapter({"direction": "right", "pane": "here"})
        decision = Decision("p", "test", "codex", None, None, [], self.req.prompt, "test", {})
        with patch.object(herdr, "inside_herdr", return_value=True), \
                patch.object(herdr, "unique_agent_name", return_value="worker"), \
                patch.object(herdr, "split", return_value="pane") as split, \
                patch.object(herdr, "agent_start"), patch.object(herdr, "agent_prompt") as prompt:
            receipt = adapter.dispatch(self.req)
            self.assertEqual(receipt.session_id, self.req.dispatch_id)
            self.assertEqual(receipt.status, "confirmed")
            split.assert_called_once_with("here", "right", self.req.cwd)
            sent = dispatch.dispatch(decision, cwd=self.req.cwd, target_pane="here", direction="right",
                                     adapter=adapter, authorized=True)
            self.assertEqual(sent.receipt.session_id, sent.dispatch_id)
            self.assertEqual(sent.receipt.prompt_status, "confirmed")
            self.assertEqual(prompt.call_count, 2)
            self.assertEqual(len(sessions.list_sessions()), 2)

    def test_remote_profile_does_not_depend_on_local_agent_binaries(self):
        policy = model.load_default()
        policy["dispatch"].update(adapter="http_mcp", http_mcp=HTTP)
        policy["binaries"] = {p["kind"]: "missing-local-test-command" for p in policy["profiles"]}
        with patch.object(model, "load", return_value=policy), \
                patch("http.client.HTTPSConnection", side_effect=AssertionError), \
                contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()):
            args = ["dispatch", "test", "--no-systemone", "--json", "--dry-run", "--profile", "luna-low"]
            self.assertEqual(cli.main(args), 0)
            result = json.loads(out.getvalue())
            self.assertEqual(result["profile_id"], "luna-low")
            self.assertEqual(len(result["ranking"]), len(policy["profiles"]))
            self.assertNotIn("usage", result)
            self.assertNotIn("adapter", result)

    def test_host_records_uncertain_delivery_and_never_calls_herdr(self):
        decision = Decision("p", "test", "codex", None, None, [], self.req.prompt, "test", {})
        with patch.object(herdr, "split", side_effect=AssertionError), \
                patch("subprocess.run", side_effect=subprocess.TimeoutExpired([], 1)) as run:
            sent = dispatch.dispatch(decision, cwd=self.req.cwd, target_pane=None,
                                     adapter=DirectCLIAdapter(CONFIGS["direct_cli"]), authorized=True)
        self.assertEqual(run.call_count, 1)
        self.assertEqual(sent.receipt.prompt_status, "unknown")
        self.assertEqual(sessions.get(sent.session_id)["prompt_status"], "unknown")
        self.assertEqual(len(sessions.list_sessions()), 1)

    def test_cli_quota_gate_precedes_assessment_and_never_switches(self):
        policy = model.load_default()
        policy["dispatch"]["usage"] = {"account_id": "a"}
        for sample, code in ((account("a", 0), "usage_exhausted"),
                             (account("a", certainty="unknown"), "usage_unknown")):
            with patch.object(model, "load", return_value=policy), \
                    patch.object(dispatch, "read_snapshots", return_value=(sample, account("other", 1))), \
                    patch.object(cli, "route_task", side_effect=AssertionError), \
                    patch.object(cli, "dispatch", side_effect=AssertionError), \
                    contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertEqual(cli.main(["dispatch", "task", "--json"]), 1)
                out = json.loads(err.getvalue())
                self.assertEqual(out["error"]["code"], code)
                self.assertEqual(out["prompt_status"], "not_sent")
                self.assertEqual("重新选择" in out["recovery"], code == "usage_exhausted")
        self.assertFalse(model.state_dir().exists())

    def test_rex_key_is_required_before_assessment_and_cannot_be_saved_as_authorization(self):
        policy = model.load_default()
        policy["dispatch"].update(adapter="rex", rex=REX)
        with patch.object(model, "load", return_value=policy), \
                patch.object(cli, "route_task", side_effect=AssertionError), \
                patch("subprocess.run", side_effect=AssertionError), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(cli.main(["dispatch", "task", "--json", "--authorize"]), 1)
        result = json.loads(err.getvalue())
        self.assertEqual(result["adapter"], "rex")
        self.assertEqual(result["authorization"], "explicit")
        self.assertEqual(result["error"]["code"], "invalid_task_id")
        policy["dispatch"]["authorized"] = True
        self.assertTrue(validate_dispatch(policy))

    def test_cli_direct_adapter_needs_authorization_and_dry_run_never_sends(self):
        policy = model.load_default()
        policy["dispatch"].update(adapter="direct_cli", direct_cli=CONFIGS["direct_cli"])
        decision = Decision("p", "test", "codex", None, None, [], self.req.prompt, "test", {})
        with patch.object(model, "load", return_value=policy), patch.object(cli, "route_task", return_value=decision), \
                patch.object(herdr, "inside_herdr", side_effect=AssertionError), \
                patch("subprocess.run", return_value=Mock(returncode=0)) as run, \
                contextlib.redirect_stderr(io.StringIO()) as err:
            args = ["dispatch", "task", "--json"]
            self.assertEqual(cli.main(args), 1)
            self.assertEqual(json.loads(err.getvalue())["error"]["code"], "authorization_required")
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(cli.main([*args, "--dry-run"]), 0)
            run.assert_not_called()
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(cli.main([*args, "--authorize"]), 0)
            self.assertEqual(json.loads(out.getvalue())["adapter"], "direct_cli")
            self.assertEqual(run.call_count, 1)
