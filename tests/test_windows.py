"""Windows integration tests use temporary state and never send a task."""

import contextlib
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from unittest import mock

from router.adapters import catalog, herdr, model, processes, workspace
from router.host import cli, onboarding, web


class PortableTest(unittest.TestCase):
    def test_directory_precedence(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            for key, get in (("CONFIG", model.config_dir), ("STATE", model.state_dir)):
                legacy = f"HERDR_PLUGIN_{key}_DIR"
                new = f"TASK_ROUTER_{key}_DIR"
                os.environ[legacy] = "legacy"
                os.environ[new] = "override"
                self.assertEqual(get(), Path("override"))
                os.environ[new] = ""
                self.assertEqual(get(), Path("legacy"))

    def test_native_defaults(self):
        home = Path.home()
        with mock.patch.dict(os.environ, {}, clear=True), mock.patch.object(Path, "home", return_value=home):
            if os.name == "nt":
                self.assertEqual(model.config_dir(), home / "AppData/Roaming/TaskRouter")
                self.assertEqual(model.state_dir(), home / "AppData/Local/TaskRouter")
                os.environ.update(APPDATA="roaming", LOCALAPPDATA="local")
                self.assertEqual(model.config_dir(), Path("roaming/TaskRouter"))
                self.assertEqual(model.state_dir(), Path("local/TaskRouter"))
            else:
                self.assertEqual(model.config_dir(), home / ".config/herdr/plugins/config/herdr-router")
                self.assertEqual(model.state_dir(), home / ".local/state/herdr/plugins/herdr-router")

    def test_ipconfig_addresses(self):
        output = """
   IPv4 Address. . . . . . . . . . . : 192.168.1.100(Preferred)
   IPv4 地址 . . . . . . . . . . . . : 100.64.0.2(首选)
   IPv4 地址：10.0.0.3
   IPv4 Address : 172.31.0.5
   IPv4 Address : 192.168.1.100
   Default Gateway . . . . . . . . . : 192.168.1.1
   DNS Servers . . . . . . . . . . . : 10.8.0.1
   IPv4 DNS Servers . . . . . . . . : 192.168.0.9
"""
        for excluded in ("198.18.0.2", "198.19.1.1", "169.254.0.1", "127.0.0.1", "8.8.8.8",
                         "100.128.1.1", "172.32.0.1", "10.0.0.300", "192.0.2.1"):
            output += f"   IPv4 Address : {excluded}\n"
        expected = [("局域网", "10.0.0.3"), ("局域网", "172.31.0.5"),
                    ("局域网", "192.168.1.100"), ("Tailscale", "100.64.0.2")]
        self.assertEqual(web._parse_ipconfig(output), expected)
        if os.name == "nt":
            with mock.patch.object(subprocess, "run", return_value=mock.Mock(stdout=output)) as run:
                self.assertEqual(web._lan_addresses(), expected)
                self.assertEqual(run.call_args.args[0], ["ipconfig"])
                self.assertEqual(run.call_args.kwargs["creationflags"], subprocess.CREATE_NO_WINDOW)

    def test_both_metadata_separators_and_traversal(self):
        root = Path.cwd()
        meta = dict(kind="worktree", path=str(root / "tree"), cwd=str(root / "tree/a/b"),
                    source_root=str(root), source_cwd=str(root / "a/b"), common_dir=str(root / ".git"),
                    branch="router/" + str(uuid.uuid4()), state="ready", base_head="a" * 40, creation_ms=10)
        for value in ("a/b", "a\\b"):
            self.assertTrue(workspace.validate_metadata(dict(meta, relative_cwd=value), meta["cwd"]))
        for value in ("a/../a/b", "a\\..\\a\\b", "a//b", "a/./b", "C:a/b", "\\a\\b", "/a/b", ""):
            self.assertFalse(workspace.validate_metadata(dict(meta, relative_cwd=value), meta["cwd"]), value)

    def test_popup_and_actions_use_editor_without_touching_selection(self):
        url = "http://127.0.0.1:8765/?token=example"
        self.enterContext(mock.patch.object(cli, "POSIX_POPUP", False))
        self.enterContext(mock.patch.object(cli, "plugin_context", side_effect=AssertionError))
        self.enterContext(mock.patch.object(cli, "dispatch", side_effect=AssertionError))
        self.enterContext(mock.patch.object(model, "load", return_value=model.load_default()))
        self.enterContext(mock.patch.dict(os.environ, {"HERDR_ROUTER_LANGUAGE": "en"}))
        for args in (["popup"], ["action", "route"], ["action", "route-selection"]):
            with self.subTest(args=args), mock.patch.object(web, "ensure_running", return_value=url) as start, \
                    mock.patch.object(web, "open_browser") as browser, \
                    contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertEqual(cli.main(args), 0)
                start.assert_called_once_with()
                browser.assert_called_once_with(url)
                self.assertIn(url, out.getvalue())
                self.assertIn("Windows", err.getvalue())
                self.assertIn("ui", err.getvalue())
        with mock.patch.object(web, "ensure_running", side_effect=RuntimeError("busy")), \
                mock.patch.object(web, "open_browser") as browser, contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertNotEqual(cli.main(["popup"]), 0)
            self.assertIn("busy", err.getvalue())
            browser.assert_not_called()


@unittest.skipUnless(os.name == "nt", "Requires Windows process and command semantics")
class WindowsTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.bin = model.REPO_ROOT / "bin"
        self.enterContext(mock.patch.dict(os.environ, {
            "TASK_ROUTER_CONFIG_DIR": str(self.root / "config"),
            "TASK_ROUTER_STATE_DIR": str(self.root / "state"),
            "PYTHONDONTWRITEBYTECODE": "1",
        }))

    def command(self, *args, cwd=None):
        return subprocess.run([os.environ.get("COMSPEC", "cmd.exe"), "/d", "/c", "herdr-router.cmd", *args],
                              cwd=cwd or self.bin, capture_output=True, encoding="utf-8", timeout=30,
                              creationflags=subprocess.CREATE_NO_WINDOW)

    def offline_policy(self):
        policy = model.load_default()
        policy["binaries"] = {p["kind"]: sys.executable for p in policy["profiles"]}
        model.save(policy)

    def test_shim_chinese_and_exit_status(self):
        self.assertTrue((self.bin / "herdr-router.cmd").is_file())
        self.offline_policy()
        task = "验证中文 参数透传"
        result = self.command("route", task, "--no-systemone", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["prompt"], task)
        self.assertEqual(self.command("bad-command").returncode, 2)
        self.assertFalse(model.state_dir().exists())

    def test_setup_without_symlinks_installs_working_shim_and_preserves_conflicts(self):
        home = self.root / "临时 home"
        target = home / ".local/bin"
        self.enterContext(mock.patch.object(Path, "home", return_value=home))
        self.enterContext(mock.patch.object(Path, "symlink_to", side_effect=OSError("denied")))
        self.enterContext(mock.patch.dict(os.environ, {"PATH": str(target) + os.pathsep + os.environ["PATH"]}))
        self.enterContext(mock.patch.object(onboarding, "run_herdr", side_effect=AssertionError))
        self.enterContext(mock.patch.object(onboarding, "herdr_config", return_value=home / "config.toml"))
        self.offline_policy()

        def report(command):
            args = [command, "--agent", "codex", "--json"]
            if command == "setup":
                args.extend(["--no-plugin", "--no-shortcuts"])
            with contextlib.redirect_stdout(io.StringIO()) as out:
                cli.main(args)
            return {row["id"]: row["status"] for row in json.loads(out.getvalue())["checks"]}

        for command in ("setup", "doctor", "setup"):
            rows = report(command)
            for key in ("cli", "path", "skill:codex"):
                self.assertEqual(rows[key], "ok", (command, rows))
        result = self.command("route", "测试副本", "--no-systemone", "--json", cwd=target)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["prompt"], "测试副本")
        skill = onboarding.skill_path("codex") / "SKILL.md"
        shim = target / "herdr-router.cmd"
        for file in (skill, shim):
            file.write_bytes(b"private")
        rows = report("setup")
        self.assertEqual((rows["cli"], rows["skill:codex"]), ("conflict", "conflict"))
        for file in (skill, shim):
            self.assertEqual(file.read_bytes(), b"private")

    def test_entrypoint_uses_utf8_for_tty_and_pipe(self):
        tty, pipe = mock.Mock(), mock.Mock()
        tty.isatty.return_value = True
        pipe.isatty.return_value = False
        with mock.patch.object(sys, "stdout", tty), mock.patch.object(sys, "stderr", pipe), \
                mock.patch.object(cli, "main", return_value=0):
            self.assertEqual(cli.entrypoint(), 0)
        for stream in (tty, pipe):
            stream.reconfigure.assert_called_once_with(encoding="utf-8")

    def test_hidden_cli_probes(self):
        with mock.patch.object(herdr, "herdr_bin", return_value="herdr"), \
                mock.patch.object(subprocess, "run", return_value=mock.Mock(stdout="", stderr="")) as run:
            herdr.supported_kinds()
            catalog._cached_list("fake", ["fake-agent"], lambda text: [], 3)
        self.assertEqual(run.call_count, 2)
        for call in run.call_args_list:
            self.assertEqual(call.kwargs["creationflags"], subprocess.CREATE_NO_WINDOW)

    def test_editor_start_stop_and_taskkill_fallback(self):
        info = {"pid": 12345, "port": 8799, "host": "127.0.0.1"}
        with mock.patch.object(web, "running_info", side_effect=[None, info]), \
                mock.patch.object(subprocess, "Popen") as launch, mock.patch.object(web.time, "sleep"):
            self.assertEqual(web.ensure_running(8799), f"http://127.0.0.1:8799/?token={web.get_token()}")
        self.assertNotIn("start_new_session", launch.call_args.kwargs)
        self.assertEqual(launch.call_args.kwargs["creationflags"],
                         subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS | subprocess.CREATE_NO_WINDOW)
        web.server_info_path().write_text(json.dumps(info))
        with mock.patch.object(web, "running_info", return_value=info), \
                mock.patch.object(os, "kill", side_effect=OSError("busy")), \
                mock.patch.object(web, "_windows_exited", side_effect=[False, True]), \
                mock.patch.object(subprocess, "run") as kill:
            self.assertTrue(web.stop_running())
            self.assertEqual(kill.call_args.args[0], ["taskkill", "/PID", "12345", "/T", "/F"])
            self.assertEqual(kill.call_args.kwargs["creationflags"], subprocess.CREATE_NO_WINDOW)
        self.assertFalse(web.server_info_path().exists())

    def test_real_loopback_editor_starts_reuses_and_stops(self):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        children = []
        popen = subprocess.Popen

        def launch(*args, **kwargs):
            child = popen(*args, **kwargs)
            children.append(child)
            return child

        try:
            with mock.patch.object(subprocess, "Popen", side_effect=launch):
                first = web.ensure_running(port)
                self.assertTrue(first.startswith(f"http://127.0.0.1:{port}/?token="))
                self.assertEqual(web.ensure_running(port), first)
            self.assertEqual(len(children), 1)
            self.assertEqual(web.running_info()["pid"], children[0].pid)
            self.assertTrue(web.stop_running())
            children[0].wait(timeout=3)
            self.assertFalse(web.server_info_path().exists())
        finally:
            for child in children:
                if child.poll() is None:
                    child.kill()
                child.wait(timeout=3)

    def test_stale_editor_info_only_removed_after_exit(self):
        model.state_dir().mkdir()
        web.server_info_path().write_text(json.dumps({"pid": 12345, "port": 8765}))
        with mock.patch.object(web, "running_info", return_value=None), \
                mock.patch.object(os, "kill", side_effect=AssertionError), \
                mock.patch.object(web, "_windows_exited", side_effect=[False, True]):
            self.assertFalse(web.stop_running())
            self.assertTrue(web.server_info_path().exists())
            self.assertFalse(web.stop_running())
            self.assertFalse(web.server_info_path().exists())

    def test_worktree_dry_run_through_shim(self):
        self.assertFalse(workspace._inside_source(r"D:\trees", r"C:\source"))
        self.assertTrue(workspace._inside_source(r"C:\SOURCE\child", r"c:\source"))
        self.offline_policy()
        repo = self.root / "临时 repo"
        repo.mkdir()

        def git(*args):
            return subprocess.check_output(["git", *args], cwd=repo, env=workspace._env(),
                                           creationflags=subprocess.CREATE_NO_WINDOW)

        git("init", "-q")
        git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
            "commit", "--allow-empty", "-qm", "fixture")
        before = git("worktree", "list", "--porcelain")
        result = self.command("dispatch", "测试工作树", "--no-systemone", "--json",
                              "--isolation", "worktree", "--dry-run", "--cwd", str(repo))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["workspace_plan"]["mode"], "create")
        self.assertEqual(git("worktree", "list", "--porcelain"), before)
        self.assertFalse(model.state_dir().exists())

    def test_stop_falls_back_when_taskkill_and_job_are_unavailable(self):
        process = mock.Mock(pid=9876)
        process.poll.return_value = None
        with mock.patch.object(subprocess, "run", side_effect=OSError("denied")) as taskkill:
            workspace._stop(process)
        self.assertEqual(taskkill.call_args.args[0], ["taskkill", "/PID", "9876", "/T", "/F"])
        self.assertEqual(taskkill.call_args.kwargs["creationflags"], subprocess.CREATE_NO_WINDOW)
        process.kill.assert_called_once_with()
        process.wait.assert_called_once_with()

    def test_stop_kills_real_grandchild(self):
        marker = self.root / "grandchild.pid"
        child = ("import os,sys,time,pathlib; "
                 "pathlib.Path(sys.argv[1]).write_text(str(os.getpid())); time.sleep(15)")
        parent = ("import subprocess,sys,time; "
                  "subprocess.Popen([sys.executable, '-c', sys.argv[1], sys.argv[2]]); time.sleep(15)")
        options = processes.process_group()
        self.assertEqual(options, {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW})
        with subprocess.Popen([sys.executable, "-c", parent, child, str(marker)], **options) as process:
            job = processes.track_children(process)
            pid = None
            try:
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    if marker.exists() and marker.read_text().isdigit():
                        pid = int(marker.read_text())
                        break
                    time.sleep(0.03)
                self.assertIsNotNone(pid, "grandchild did not start")
                self.assertFalse(web._windows_exited(pid))
                workspace._stop(process, job)
                self.assertIsNotNone(process.poll())
                self.assertTrue(web._windows_exited(pid, 1500), "grandchild survived tree termination")
            finally:
                if job is not None:
                    job.Close()
                if process.poll() is None:
                    process.kill()
                if pid and not web._windows_exited(pid):
                    os.kill(pid, 15)
