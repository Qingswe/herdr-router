"""MVP4: pluggable assessors (timeout, circuit breaker, cache) and the read-only web API."""

import copy
import json
import os
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
import uuid
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from router import model, web
from router.adapters import sessions
from router.assessors import classify, registry, resilience, systemone
from router.core.assessment import Assessment, point

POLICY = model.load_default()


def _backend(**changes):
    pol = copy.deepcopy(POLICY)
    pol["backend"].update(changes)
    return pol


def _fixed_assessment():
    return Assessment(dists={"difficulty": {0: 0.5, 1: 0.5}, "task_type": {"refactor": 1.0}},
                      source="systemone", confidence=0.7, details={"latency_ms": 3})


class ResilienceUnitTest(unittest.TestCase):
    def test_circuit_breaker_opens_after_threshold_and_recovers(self):
        now = [100.0]
        breaker = resilience.CircuitBreaker(failure_threshold=2, cooldown_s=30, clock=lambda: now[0])
        self.assertEqual(breaker.snapshot()["state"], "closed")
        self.assertTrue(breaker.allow())
        breaker.record_failure()
        self.assertEqual(breaker.snapshot()["state"], "closed")
        self.assertTrue(breaker.allow())
        breaker.record_failure()
        snap = breaker.snapshot()
        self.assertEqual((snap["state"], snap["failures"], snap["retry_in_s"]), ("open", 2, 30.0))
        self.assertFalse(breaker.allow())
        now[0] += 29.9
        self.assertFalse(breaker.allow())
        now[0] += 0.2
        self.assertTrue(breaker.allow())  # one half-open trial
        self.assertEqual(breaker.snapshot()["state"], "half_open")
        self.assertFalse(breaker.allow())  # only one trial at a time
        breaker.record_failure()
        self.assertEqual(breaker.snapshot()["state"], "open")
        now[0] += 31
        self.assertTrue(breaker.allow())
        breaker.record_success()
        self.assertEqual(breaker.snapshot()["state"], "closed")
        self.assertEqual(breaker.snapshot()["failures"], 0)

    def test_ttl_cache_expires_evicts_and_counts(self):
        now = [0.0]
        cache = resilience.TTLCache(maxsize=2, clock=lambda: now[0])
        cache.set("a", 1, now=now[0])
        cache.set("b", 2, now=now[0])
        self.assertEqual(cache.get("a", ttl=10, now=now[0]), (True, 1))
        cache.set("c", 3, now=now[0])  # evicts the oldest entry
        self.assertEqual(cache.stats()["entries"], 2)
        self.assertIn(cache.get("a", ttl=10, now=now[0])[0], (True, False))
        now[0] = 11.0
        self.assertEqual(cache.get("b", ttl=10, now=now[0]), (False, None))
        stats = cache.stats()
        self.assertEqual(stats["hits"], 2)
        self.assertGreaterEqual(stats["misses"], 1)
        cache.clear()
        self.assertEqual(cache.stats()["entries"], 0)

    def test_tightest_window_and_unknown_are_unchanged(self):
        from router.core.usage import UsageSnapshot, UsageWindow, evaluate_eligibility
        fresh = UsageSnapshot("a", "magpie", 1.0, "fresh",
                              (UsageWindow("5h", 0.8), UsageWindow("week", 0.1)), "pool")
        self.assertEqual(evaluate_eligibility([fresh]).status, "eligible")
        unknown = UsageSnapshot("a", "magpie", None, "unknown")
        self.assertEqual(evaluate_eligibility([unknown]).status, "unknown")
        empty = UsageSnapshot("a", "magpie", 1.0, "exhausted", (UsageWindow("week", 0.0),), "pool")
        result = evaluate_eligibility([empty])
        self.assertEqual(result.status, "exhausted")
        self.assertIn("重新选择", result.message)


class AssessorResilienceTest(unittest.TestCase):
    def setUp(self):
        registry.reset_assessor_state()

    def tearDown(self):
        registry.reset_assessor_state()

    def test_registry_lists_jev_as_fixed_primary_and_heuristic_fallback(self):
        names = registry.list_assessors()
        self.assertEqual([a["name"] for a in names], ["jev", "heuristic"])
        jev = names[0]
        self.assertEqual((jev["model"], jev["primary"]), ("jev-1.13-free", True))
        self.assertEqual((names[1]["model"], names[1]["primary"]), (None, False))
        self.assertEqual(registry.get_assessor("jev").model, "jev-1.13-free")

    def test_request_model_is_always_jev_even_if_policy_says_otherwise(self):
        pol = _backend(model="gpt-whatever")
        self.assertEqual(systemone.systemone_request("x", pol)["model"], "jev-1.13-free")

    def test_timeout_falls_back_without_waiting_for_slow_backend(self):
        pol = _backend(base_url="http://127.0.0.1:9", timeout_s=0.05, failure_threshold=5, cache_ttl_s=0)

        def slow(state, policy):
            time.sleep(0.8)
            return _fixed_assessment()

        with mock.patch.object(classify, "call_systemone", side_effect=slow) as backend:
            started = time.monotonic()
            a = classify.assess("rename x", pol)
            elapsed = time.monotonic() - started
        self.assertEqual(backend.call_count, 1)
        self.assertLess(elapsed, 0.5)
        self.assertEqual(a.source, "heuristic")
        self.assertIn("timeout", a.details["systemone_error"])
        snap = registry.probe_assessors(pol)[0]
        self.assertEqual(snap["circuit"]["failures"], 1)

    def test_circuit_opens_and_stops_calling_backend_until_cooldown(self):
        pol = _backend(base_url="http://127.0.0.1:9", timeout_s=0.2, failure_threshold=2,
                       circuit_cooldown_s=60, cache_ttl_s=0)
        calls = []

        def failing(state, policy):
            calls.append(state)
            raise systemone.SystemOneUnavailable("refused")

        now = [1000.0]
        self.enterContext(mock.patch.object(resilience, "_monotonic", side_effect=lambda: now[0]))
        with mock.patch.object(classify, "call_systemone", side_effect=failing):
            a1 = classify.assess("rename x", pol)
            a2 = classify.assess("rename x", pol)
            a3 = classify.assess("rename x", pol)
        self.assertEqual(len(calls), 2)
        self.assertEqual(a1.source, "heuristic")
        self.assertNotIn("circuit", a2.details["systemone_error"])
        self.assertIn("circuit", a3.details["systemone_error"])
        # A different endpoint has its own breaker and is not blocked by this one.
        other = _backend(base_url="http://127.0.0.1:10", timeout_s=0.2, failure_threshold=2, cache_ttl_s=0)
        with mock.patch.object(classify, "call_systemone", return_value=_fixed_assessment()) as ok:
            self.assertEqual(classify.assess("rename x", other).source, "systemone")
            self.assertEqual(ok.call_count, 1)
        # After the cooldown one half-open probe is allowed; success closes the breaker.
        now[0] += 61
        with mock.patch.object(classify, "call_systemone", return_value=_fixed_assessment()) as ok:
            a4 = classify.assess("rename x", pol)
            self.assertEqual(a4.source, "systemone")
            self.assertEqual(ok.call_count, 1)
        self.assertEqual(registry.probe_assessors(pol)[0]["circuit"]["state"], "closed")
        # Third failure in a row after recovery would be needed to open again.
        with mock.patch.object(classify, "call_systemone", side_effect=failing):
            classify.assess("rename x", pol)
        self.assertEqual(len(calls), 3)
        self.assertEqual(registry.probe_assessors(pol)[0]["circuit"]["state"], "closed")

    def test_cache_returns_deep_copies_and_expires(self):
        pol = _backend(base_url="http://127.0.0.1:9", timeout_s=0.2, cache_ttl_s=30)
        now = [500.0]
        self.enterContext(mock.patch.object(resilience, "_monotonic", side_effect=lambda: now[0]))
        with mock.patch.object(classify, "call_systemone", return_value=_fixed_assessment()) as backend:
            a1 = classify.assess("rename x", pol)
            a2 = classify.assess("rename x", pol)
            self.assertEqual(backend.call_count, 1)
            self.assertEqual(a1, a2)
            self.assertIsNot(a1, a2)
            a2.dists["difficulty"] = {9: 1.0}
            a2.details["tampered"] = True
            a3 = classify.assess("rename x", pol)
            self.assertEqual(backend.call_count, 1)
            self.assertEqual(a3.dists["difficulty"], {0: 0.5, 1: 0.5})
            self.assertNotIn("tampered", a3.details)
            # A different task is a different key.
            classify.assess("fix the crash", pol)
            self.assertEqual(backend.call_count, 2)
            # Identical text with a different dimension set is not served from cache.
            changed = copy.deepcopy(pol)
            changed["dimensions"][0]["instructions"] += " (changed)"
            classify.assess("rename x", changed)
            self.assertEqual(backend.call_count, 3)
            # Expired entries are refetched.
            now[0] += 31
            classify.assess("rename x", pol)
            self.assertEqual(backend.call_count, 4)
        stats = registry.probe_assessors(pol)[0]["cache"]
        self.assertEqual(stats["hits"], 2)
        self.assertGreaterEqual(stats["misses"], 4)

    def test_cache_ttl_zero_disables_cache(self):
        pol = _backend(base_url="http://127.0.0.1:9", timeout_s=0.2, cache_ttl_s=0)
        with mock.patch.object(classify, "call_systemone", return_value=_fixed_assessment()) as backend:
            classify.assess("rename x", pol)
            classify.assess("rename x", pol)
        self.assertEqual(backend.call_count, 2)

    def test_probe_offline_never_calls_network_and_live_probe_reports_result(self):
        pol = _backend(base_url="http://127.0.0.1:9", timeout_s=0.2)
        with mock.patch.object(systemone.urllib.request, "urlopen", side_effect=AssertionError("network")), \
                mock.patch.object(classify, "call_systemone", side_effect=AssertionError("network")):
            entries = registry.probe_assessors(pol)
        self.assertEqual([e["name"] for e in entries], ["jev", "heuristic"])
        jev, heuristic = entries
        self.assertEqual((jev["model"], jev["primary"], jev["configured"]), ("jev-1.13-free", True, True))
        self.assertIsNone(jev["available"])
        self.assertEqual(set(jev["circuit"]), {"state", "failures", "threshold", "cooldown_s", "retry_in_s"})
        self.assertEqual(heuristic["available"], True)
        self.assertEqual(heuristic["offline"], True)

        with mock.patch.object(classify, "call_systemone", return_value=_fixed_assessment()) as backend:
            live = registry.probe_assessors(pol, live=True, caller=classify.call_systemone)
        self.assertEqual(backend.call_count, 1)
        self.assertTrue(live[0]["available"])
        self.assertTrue(live[0]["live"]["ok"])
        self.assertIsInstance(live[0]["live"]["latency_ms"], (int, float))
        self.assertEqual(live[0]["circuit"]["state"], "closed")

        def failing(state, policy):
            raise systemone.SystemOneUnavailable("refused")

        with mock.patch.object(classify, "call_systemone", side_effect=failing):
            failed = registry.probe_assessors(pol, live=True, names=["jev"], caller=classify.call_systemone)
        self.assertEqual([e["name"] for e in failed], ["jev"])
        self.assertFalse(failed[0]["available"])
        self.assertFalse(failed[0]["live"]["ok"])
        self.assertIn("refused", failed[0]["live"]["error"])
        self.assertEqual(failed[0]["circuit"]["failures"], 1)

    def test_policy_rejects_replacing_the_judge_model(self):
        pol = _backend(model="other-model")
        errors = model.validate(pol)
        self.assertTrue(any(e["path"] == "backend.model" for e in errors))
        self.assertEqual(model.validate(POLICY), [])
        for key, bad in (("cache_ttl_s", -1), ("failure_threshold", 0), ("failure_threshold", 2.5),
                         ("circuit_cooldown_s", -5), ("assessor", "heuristic")):
            pol = _backend(**{key: bad})
            errors = model.validate(pol)
            self.assertTrue(any(e["path"] == "backend." + key for e in errors), (key, bad, errors))
        good = _backend(cache_ttl_s=0, failure_threshold=4, circuit_cooldown_s=10, assessor="jev")
        self.assertEqual(model.validate(good), [])


class WebMvp4Test(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.enterClassContext(mock.patch.object(web.herdr, "supported_kinds", return_value=[]))
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tmp.name)
        cls.env = mock.patch.dict(os.environ, {"TASK_ROUTER_CONFIG_DIR": str(cls.root / "cfg"),
                                               "TASK_ROUTER_STATE_DIR": str(cls.root / "state")})
        cls.env.start()
        cls.token = web.get_token()
        web.Handler.token = cls.token
        web.Handler.extra_hosts = set()
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), web.Handler)
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.env.stop()
        cls.tmp.cleanup()

    def setUp(self):
        registry.reset_assessor_state()
        for path in (model.user_policy_path(), model.state_dir() / "sessions.sqlite3"):
            path.unlink(missing_ok=True)

    def req(self, path, method="GET", body=None, token=True, headers=None):
        h = {"Content-Type": "application/json", **(headers or {})}
        if token:
            h["X-Router-Token"] = self.token
        data = json.dumps(body).encode() if body is not None else None
        r = urllib.request.Request(self.base + path, data=data, method=method, headers=h)
        try:
            with urllib.request.urlopen(r, timeout=5) as resp:
                return resp.status, json.loads(resp.read() or b"{}")
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    # ---- adapters
    def test_adapters_endpoint_lists_all_with_capabilities_and_no_secrets(self):
        self.assertEqual(self.req("/api/adapters", token=False)[0], 401)
        status, out = self.req("/api/adapters")
        self.assertEqual(status, 200)
        by_name = {a["name"]: a for a in out["adapters"]}
        self.assertEqual(list(by_name), ["herdr", "direct_cli", "alma_herdr", "rex", "http_mcp"])
        self.assertEqual([n for n, a in by_name.items() if a["selected"]], ["herdr"])
        self.assertEqual(by_name["herdr"]["status"], "ready")
        for name, entry in by_name.items():
            self.assertTrue(entry["capabilities"]["requires_authorization"], name)
            self.assertEqual(entry["capabilities"]["adapter"], name)
        self.assertEqual(by_name["direct_cli"]["status"], "unconfigured")

        policy = copy.deepcopy(POLICY)
        policy["dispatch"]["http_mcp"] = {"endpoint": "https://example.test/mcp", "token_env": "TASKROUTER_TEST_TOKEN"}
        policy["dispatch"]["direct_cli"] = {"argv": ["codex", "exec"]}
        with mock.patch.dict(os.environ, {"TASKROUTER_TEST_TOKEN": "super-secret-value-123"}):
            model.save(policy)
            status, out = self.req("/api/adapters")
        self.assertEqual(status, 200)
        raw = json.dumps(out)
        self.assertNotIn("super-secret-value-123", raw)
        by_name = {a["name"]: a for a in out["adapters"]}
        self.assertEqual(by_name["http_mcp"]["status"], "ready")
        self.assertEqual(by_name["http_mcp"]["settings"]["token_env"], "TASKROUTER_TEST_TOKEN")
        self.assertNotIn("token", by_name["http_mcp"]["settings"])
        self.assertIn(by_name["direct_cli"]["status"], ("ready", "unavailable"))

        # A plain-HTTP non-loopback endpoint is reported as invalid, never hidden.
        policy["dispatch"]["http_mcp"]["endpoint"] = "http://example.test/mcp"
        model.user_policy_path().write_text(json.dumps(policy), encoding="utf-8")
        status, out = self.req("/api/adapters")
        self.assertEqual(status, 200)
        entry = {a["name"]: a for a in out["adapters"]}["http_mcp"]
        self.assertEqual(entry["status"], "invalid")
        self.assertTrue(entry["errors"])

    # ---- sessions
    def test_sessions_list_is_read_only_when_store_is_absent(self):
        self.assertEqual(self.req("/api/sessions", token=False)[0], 401)
        self.assertFalse((model.state_dir() / "sessions.sqlite3").exists())
        status, out = self.req("/api/sessions")
        self.assertEqual((status, out), (200, {"sessions": []}))
        self.assertFalse((model.state_dir() / "sessions.sqlite3").exists())
        self.assertEqual(self.req("/api/sessions?limit=0")[0], 400)
        self.assertEqual(self.req("/api/sessions?limit=abc")[0], 400)
        self.assertEqual(self.req("/api/sessions?limit=9999")[0], 400)

    def test_sessions_list_and_detail(self):
        sid = str(uuid.uuid4())
        decision = {"profile_id": "luna-low", "kind": "codex", "prompt": "private task body"}
        handoff = {"path": str(self.root / "handoff.md"), "text": "handoff body"}
        sessions.create(sid, decision=decision, cwd=str(self.root), task="private task body", handoff=handoff)
        status, out = self.req("/api/sessions?limit=5")
        self.assertEqual(status, 200)
        self.assertEqual(len(out["sessions"]), 1)
        summary = out["sessions"][0]
        self.assertEqual(summary["id"], sid)
        for hidden in ("task", "handoff", "decision"):
            self.assertNotIn(hidden, summary)
        status, out = self.req(f"/api/sessions/{sid}")
        self.assertEqual(status, 200)
        detail = out["session"]
        self.assertEqual(detail["task"], "private task body")
        self.assertEqual(detail["handoff"]["text"], "handoff body")
        self.assertEqual(detail["decision"]["profile_id"], "luna-low")
        self.assertEqual(self.req(f"/api/sessions/{uuid.uuid4()}")[0], 404)
        self.assertEqual(self.req("/api/sessions/not-a-uuid")[0], 400)
        self.assertEqual(self.req(f"/api/sessions/{sid}/extra")[0], 404)

    # ---- assessor probe
    def test_assessors_probe_endpoint(self):
        self.assertEqual(self.req("/api/assessors/probe", "POST", {}, token=False)[0], 401)
        with mock.patch.object(classify, "call_systemone", side_effect=AssertionError("network")):
            status, out = self.req("/api/assessors/probe", "POST", {})
        self.assertEqual(status, 200)
        self.assertFalse(out["live"])
        self.assertEqual([a["name"] for a in out["assessors"]], ["jev", "heuristic"])
        self.assertEqual(out["assessors"][0]["model"], "jev-1.13-free")
        self.assertEqual(out["assessors"][0]["circuit"]["state"], "closed")

        with mock.patch.object(classify, "call_systemone", return_value=_fixed_assessment()) as backend:
            status, out = self.req("/api/assessors/probe", "POST", {"live": True, "name": "jev"})
        self.assertEqual(status, 200)
        self.assertTrue(out["live"])
        self.assertEqual(backend.call_count, 1)
        self.assertEqual([a["name"] for a in out["assessors"]], ["jev"])
        self.assertTrue(out["assessors"][0]["live"]["ok"])
        self.assertEqual(self.req("/api/assessors/probe", "POST", {"name": "nope"})[0], 400)
        self.assertEqual(self.req("/api/assessors/probe", "POST", {"live": "yes"})[0], 400)
        self.assertEqual(self.req("/api/assessors/probe", "GET")[0], 404)
        self.assertEqual(self.req("/api/assessors/probe", "POST", "not-an-object")[0], 400)

    # ---- health and dispatch ban
    def test_healthz_requires_token_and_reports_subsystems(self):
        self.assertEqual(self.req("/api/healthz", token=False)[0], 401)
        status, out = self.req("/api/healthz")
        self.assertEqual(status, 200)
        self.assertTrue(out["ok"])
        self.assertEqual(out["version"], web.__version__)
        self.assertEqual(out["policy"], {"valid": True, "errors": 0})
        self.assertEqual([a["name"] for a in out["assessors"]], ["jev", "heuristic"])
        self.assertEqual(out["sessions"], {"readable": True})
        self.assertIsInstance(out["adapters"], int)
        self.assertGreaterEqual(out["adapters"], 5)
        bogus = _backend(model="other")
        model.user_policy_path().parent.mkdir(parents=True, exist_ok=True)
        model.user_policy_path().write_text(json.dumps(bogus), encoding="utf-8")
        status, out = self.req("/api/healthz")
        self.assertEqual(status, 200)
        self.assertFalse(out["policy"]["valid"])
        self.assertGreaterEqual(out["policy"]["errors"], 1)

    def test_no_dispatch_or_mutation_endpoints_exist(self):
        for method in ("GET", "POST", "PUT"):
            self.assertEqual(self.req("/api/dispatch", method, {} if method != "GET" else None)[0], 404, method)
            self.assertEqual(self.req("/api/dispatch/", method, {} if method != "GET" else None)[0], 404, method)
        for path in ("/api/execute", "/api/run", "/api/adapters/herdr/dispatch", "/api/sessions/" + str(uuid.uuid4()) + "/resend"):
            self.assertEqual(self.req(path, "POST", {})[0], 404, path)
        self.assertEqual(self.req("/api/adapters", "POST", {})[0], 404)
        self.assertEqual(self.req("/api/healthz", "POST", {})[0], 404)


if __name__ == "__main__":
    unittest.main()
