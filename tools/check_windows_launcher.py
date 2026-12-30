#!/usr/bin/env python3
"""Non-billing checks for the Windows launcher's startup and ownership."""
import hashlib
import io
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import windows_launcher as launcher


class FakeServer:
    def __init__(self, text, result=0, interrupt=False, timeout=False):
        self.stdout = InterruptStream(text) if interrupt else io.StringIO(text)
        self.returncode = None if interrupt else result
        self.result = result
        self.timeout = timeout
        self.terminated = False
        self.wait_timeouts = []

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        self.wait_timeouts.append(timeout)
        if self.timeout and timeout is not None:
            raise subprocess.TimeoutExpired("server", timeout)
        self.returncode = self.result
        return self.result

    def terminate(self):
        self.terminated = True


class InterruptStream(io.StringIO):
    def __next__(self):
        line = super().__next__()
        if line == "INTERRUPT\n":
            raise KeyboardInterrupt
        return line


class WindowsLauncherTests(unittest.TestCase):
    def run_launcher(self, server, browser_error=None):
        output = io.StringIO()
        with patch.object(launcher.subprocess, "Popen", return_value=server) as start, \
             patch.object(launcher, "open_browser", side_effect=browser_error) as browser, \
             patch("sys.stdout", output), \
             patch.dict(os.environ, {"DENWAMATE_PORT": "9999"}):
            result = launcher.main()
        return result, output.getvalue(), start, browser

    def test_ready_opens_only_the_local_page_and_keeps_fixed_port(self):
        server = FakeServer(launcher.READY + "\n")
        result, _, start, browser = self.run_launcher(server)
        self.assertEqual(result, 0)
        browser.assert_called_once_with()
        self.assertEqual(start.call_args.args[0], ["sh", str(launcher.START)])
        self.assertEqual(start.call_args.kwargs["env"]["DENWAMATE_PORT"], "8765")
        self.assertTrue(start.call_args.kwargs["start_new_session"])
        self.assertFalse(server.terminated)

    def test_explicit_installation_port_opens_only_that_local_page(self):
        output = io.StringIO()
        server = FakeServer("DenwaMate local PoC http://127.0.0.1:8791 / Ctrl-C to stop\n")
        with patch.object(launcher.subprocess, "Popen", return_value=server) as start, \
             patch.object(launcher, "open_browser") as browser, \
             patch("sys.stdout", output):
            result = launcher.main(["--port", "8791"])
        self.assertEqual(result, 0)
        browser.assert_called_once_with("http://127.0.0.1:8791/")
        self.assertEqual(start.call_args.args[0], ["sh", str(launcher.START)])
        self.assertEqual(start.call_args.kwargs["env"]["DENWAMATE_PORT"], "8791")
        self.assertFalse(server.terminated)

    def test_tray_opens_the_screen_only_until_a_key_is_saved(self):
        with tempfile.TemporaryDirectory() as private:
            values = {"DENWAMATE_TRAY": "1", "DENWAMATE_PRIVATE": private}
            with patch.dict(os.environ, values), patch.object(launcher, "watch_session_end"):
                self.assertEqual(self.run_launcher(FakeServer(launcher.READY + "\n"))[3].call_count, 1)
                for name in ("application-private", "gemini-private"):
                    key = Path(private, name, "api-key")
                    key.parent.mkdir()
                    key.touch()
                    result, message, _, browser = self.run_launcher(FakeServer(launcher.READY + "\n"))
                    self.assertEqual(result, 0)
                    browser.assert_not_called()
                    self.assertIn(launcher.READY, message)
                    key.unlink()
            with patch.dict(os.environ, {"DENWAMATE_PRIVATE": private}):
                os.environ.pop("DENWAMATE_TRAY", None)
                self.assertTrue(launcher.screen_wanted())

    def test_session_end_stops_like_ctrl_c_and_starts_no_windows_program(self):
        from windows_phone.headset_switch import HeadsetSwitch
        with tempfile.TemporaryDirectory() as folder:
            marker, runs = Path(folder, "ending"), []
            Path(folder, "state.json").write_text('{"serial": 1, "disabled": ["x"]}', encoding="utf-8")
            switch = HeadsetSwitch(folder, run=runs.append, timeout=0)
            for sent, stopped in ((b"", False), (b"yes\r\n", False), (b"session-", False), (b"session-end\r\n", True)):
                read, write = os.pipe()
                try:
                    os.write(write, sent)
                    os.close(write)
                    with patch.object(launcher.os, "kill") as kill, \
                         patch.dict(os.environ, {"DENWAMATE_SESSION_END": str(marker)}):
                        launcher.watch_session_end(marker, read)
                        self.assertEqual(kill.call_count, int(stopped))
                        self.assertEqual(marker.exists(), stopped)
                        with self.assertRaises(RuntimeError if stopped else TimeoutError):
                            switch.restore()
                finally:
                    os.close(read)
            self.assertEqual(len(runs), 3)  # Never after the session end.

    def test_busy_port_or_failed_start_never_opens_an_existing_service(self):
        for output in ("OSError: [Errno 98] Address already in use\n", launcher.READY + " extra\n"):
            with self.subTest(output=output):
                server = FakeServer(output, result=1)
                result, message, _, browser = self.run_launcher(server)
                self.assertEqual(result, 1)
                browser.assert_not_called()
                self.assertIn("ポート8765", message)
                self.assertFalse(server.terminated)

    def test_browser_failure_keeps_the_owned_server_and_gives_manual_url(self):
        server = FakeServer(launcher.READY + "\n")
        result, message, _, browser = self.run_launcher(server, OSError("no browser"))
        self.assertEqual(result, 0)
        browser.assert_called_once_with()
        self.assertIn(launcher.URL, message)
        self.assertFalse(server.terminated)

    def test_interrupt_stops_only_the_started_server(self):
        server = FakeServer(launcher.READY + "\nINTERRUPT\n", interrupt=True)
        result, _, _, browser = self.run_launcher(server)
        self.assertEqual(result, 0)
        browser.assert_called_once_with()
        self.assertTrue(server.terminated)
        self.assertEqual(server.wait_timeouts, [30])

    def test_shutdown_timeout_is_reported_not_forced(self):
        server = FakeServer("INTERRUPT\n", interrupt=True, timeout=True)
        result, message, _, browser = self.run_launcher(server)
        self.assertEqual(result, 1)
        self.assertTrue(server.terminated)
        self.assertIn("停止を確認できません", message)
        browser.assert_not_called()

    def test_browser_invocation_does_not_use_a_shell(self):
        with patch.object(launcher.subprocess, "run") as run:
            launcher.open_browser()
        self.assertEqual(run.call_args.args[0], ["cmd.exe", "/c", "start", "", launcher.URL])
        self.assertNotIn("shell", run.call_args.kwargs)
        self.assertTrue(run.call_args.kwargs["check"])

    def run_personal(self, server, listener_error=None, edge_error=None):
        output = io.StringIO()
        with patch.object(launcher.subprocess, "Popen", return_value=server) as start, \
             patch.object(launcher, "personal_listener_ready", side_effect=listener_error) as listener, \
             patch.object(launcher, "open_personal_browser", side_effect=edge_error, return_value=None) as edge, \
             patch.object(launcher, "open_browser") as ordinary, \
             patch("sys.stdout", output), \
             patch.dict(os.environ, {"DENWAMATE_PORT": "9999"}):
            result = launcher.main(["--personal-browser-grant", "--port", "8766"])
        return result, output.getvalue(), start, listener, edge, ordinary

    def test_personal_uses_one_owned_server_and_never_prints_capability(self):
        capability = "Z" * 43
        url = "http://127.0.0.1:8766/#personal-browser=" + capability
        server = FakeServer("diagnostic " + capability + "\n" +
                            "Personal browser URL: " + url + "\n" +
                            "Personal browser URL: " + url + "\n")
        result, message, start, listener, edge, ordinary = self.run_personal(server)
        self.assertEqual(result, 0)
        self.assertEqual(start.call_args.args[0], ["sh", str(launcher.START), "--personal-browser-grant"])
        self.assertEqual(start.call_args.kwargs["env"]["DENWAMATE_PORT"], "8766")
        listener.assert_called_once_with(8766, hashlib.sha256(capability.encode("ascii")).hexdigest())
        edge.assert_called_once_with(url)
        ordinary.assert_not_called()
        self.assertNotIn(capability, message)
        self.assertNotIn(url, message)
        self.assertFalse(server.terminated)

    def test_personal_rejects_bad_host_port_and_fragment_without_opening(self):
        capability = "A" * 43
        lines = [
            "Personal browser URL: http://127.0.0.1:8765/#personal-browser=" + capability,
            "Personal browser URL: http://localhost:8766/#personal-browser=" + capability,
            "Personal browser URL: http://127.0.0.1:8766/#personal-browser=" + capability + "?extra",
        ]
        for line in lines:
            with self.subTest(kind=lines.index(line)):
                server = FakeServer(line + "\n", interrupt=True)
                result, message, _, listener, edge, ordinary = self.run_personal(server)
                self.assertEqual(result, 1)
                self.assertTrue(server.terminated)
                listener.assert_not_called()
                edge.assert_not_called()
                ordinary.assert_not_called()
                self.assertNotIn(capability, message)

    def test_personal_listener_or_edge_errors_do_not_expose_exception_arguments(self):
        capability = "B" * 43
        url = "http://127.0.0.1:8766/#personal-browser=" + capability
        failure = subprocess.CalledProcessError(1, ["edge", url], output=url, stderr=url)
        for failing_listener in (True, False):
            server = FakeServer("Personal browser URL: " + url + "\n", interrupt=True)
            result, message, _, listener, edge, ordinary = self.run_personal(
                server, listener_error=failure if failing_listener else None,
                edge_error=None if failing_listener else failure)
            self.assertEqual(result, 1)
            self.assertTrue(server.terminated)
            listener.assert_called_once_with(8766, hashlib.sha256(capability.encode("ascii")).hexdigest())
            if failing_listener:
                edge.assert_not_called()
            else:
                edge.assert_called_once_with(url)
            ordinary.assert_not_called()
            self.assertNotIn(capability, message)
            self.assertNotIn(url, message)

    def test_personal_startup_exception_is_redacted(self):
        secret = "C" * 43
        output = io.StringIO()
        with patch.object(launcher.subprocess, "Popen", side_effect=OSError(secret)), \
             patch.object(launcher, "open_browser") as ordinary, \
             patch("sys.stdout", output):
            result = launcher.main(["--personal-browser-grant"])
        self.assertEqual(result, 1)
        ordinary.assert_not_called()
        self.assertNotIn(secret, output.getvalue())

    def test_personal_edge_invocation_uses_existing_absolute_binary_without_shell(self):
        url = "http://127.0.0.1:8766/#personal-browser=" + "D" * 43
        with patch.object(launcher.subprocess, "Popen") as start:
            start.return_value.wait.return_value = 0
            launcher.open_personal_browser(url)
        self.assertEqual(start.call_args.args[0], [str(launcher.EDGE), "--new-window", url])
        self.assertNotIn("shell", start.call_args.kwargs)
        start.return_value.wait.assert_called_once_with(timeout=1)
        self.assertIs(start.call_args.kwargs["stdin"], subprocess.DEVNULL)
        self.assertIs(start.call_args.kwargs["stdout"], subprocess.DEVNULL)
        self.assertIs(start.call_args.kwargs["stderr"], subprocess.DEVNULL)

    def test_personal_invalid_options_do_not_start_any_process(self):
        for options in (["--personal-browser-grant", "--port", "8765"],
                        ["--personal-browser-grant", "--port", "70000"],
                        ["--personal-browser-grant", "--port", "bad"],
                        ["--port", "8766"]):
            with self.subTest(options=options), \
                 patch.object(launcher.subprocess, "Popen") as start, \
                 patch("sys.stdout", io.StringIO()):
                self.assertEqual(launcher.main(options), 2)
                start.assert_not_called()


    def test_personal_windows_endpoint_mismatch_never_opens_edge(self):
        from types import SimpleNamespace
        capability = "W" * 43
        url = "http://127.0.0.1:8766/#personal-browser=" + capability
        server = FakeServer("Personal browser URL: " + url + "\n", interrupt=True)
        output = io.StringIO()
        with patch.object(launcher.subprocess, "Popen", return_value=server), \
             patch.object(launcher.subprocess, "run", return_value=SimpleNamespace(returncode=0, stdout="0" * 64)), \
             patch("socket.create_connection"), \
             patch.object(launcher, "open_personal_browser", return_value=None) as edge, \
             patch("sys.stdout", output):
            result = launcher.main(["--personal-browser-grant"])
        self.assertEqual(result, 1)
        edge.assert_not_called()
        self.assertTrue(server.terminated)
        self.assertNotIn(capability, output.getvalue())

    def test_personal_actual_edge_nonzero_marks_failure(self):
        from unittest.mock import Mock
        capability = "E" * 43
        url = "http://127.0.0.1:8766/#personal-browser=" + capability
        server = FakeServer("Personal browser URL: " + url + "\n", interrupt=True)
        edge = Mock(returncode=23)
        edge.poll.return_value = edge.wait.return_value = 23
        output = io.StringIO()
        with patch.object(launcher.subprocess, "Popen", side_effect=[server, edge]), \
             patch.object(launcher, "personal_listener_ready"), \
             patch("sys.stdout", output):
            result = launcher.main(["--personal-browser-grant"])
        self.assertEqual(result, 1)
        self.assertTrue(server.terminated)
        self.assertNotIn(capability, output.getvalue())
        edge.terminate.assert_not_called()
        edge.kill.assert_not_called()

    def test_personal_server_instance_header_is_mode_bound(self):
        import hashlib
        import http.client
        import socket
        import threading
        from types import SimpleNamespace
        import poc_server

        for capability in (None, "H" * 43):
            with self.subTest(personal=capability is not None):
                setup = SimpleNamespace(personal_browser_capability=capability,
                                        snapshot=lambda: {"phase": "idle"},
                                        live_origin_required=lambda: False)
                port = poc_server.lab.reserve_port(socket.SOCK_STREAM)
                with poc_server._serve_console(SimpleNamespace(closed=False), port, setup=setup) as server:
                    thread = threading.Thread(target=server.serve_forever, daemon=True)
                    thread.start()
                    client = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
                    try:
                        client.request("GET", "/")
                        response = client.getresponse()
                        self.assertEqual(response.status, 200)
                        expected = hashlib.sha256(capability.encode("ascii")).hexdigest() if capability else None
                        self.assertEqual(response.getheader("X-DenwaMate-Personal-Instance"), expected)
                        self.assertNotIn((capability or "not-a-capability").encode(), response.read())
                    finally:
                        client.close()
                        server.shutdown()
                        thread.join(3)
                        self.assertFalse(thread.is_alive())



    def test_personal_windows_probe_is_private_bounded_and_instance_bound(self):
        from types import SimpleNamespace
        capability = "Q" * 43
        instance = hashlib.sha256(capability.encode("ascii")).hexdigest()
        with patch.object(launcher.subprocess, "run",
                          return_value=SimpleNamespace(stdout=instance)) as run:
            launcher.personal_listener_ready(8766, instance)
        run.assert_called_once()
        command = run.call_args.args[0]
        self.assertEqual(command[:4], [str(launcher.POWERSHELL), "-NoProfile", "-NonInteractive", "-Command"])
        self.assertIn("http://127.0.0.1:8766/", command[-1])
        self.assertIn("$q.Proxy=$null", command[-1])
        self.assertIn("$q.AllowAutoRedirect=$false", command[-1])
        self.assertNotIn(capability, str(run.call_args))
        self.assertNotIn("shell", run.call_args.kwargs)
        self.assertEqual(run.call_args.kwargs["timeout"], 10)
        self.assertTrue(run.call_args.kwargs["check"])
        for invalid in ("", "0" * 64, instance + "\n"):
            with self.subTest(header_length=len(invalid)), \
                 patch.object(launcher.subprocess, "run", return_value=SimpleNamespace(stdout=invalid)):
                with self.assertRaises(ValueError):
                    launcher.personal_listener_ready(8766, instance)

    def test_personal_edge_child_still_running_is_not_restarted_or_stopped(self):
        url = "http://127.0.0.1:8766/#personal-browser=" + "R" * 43
        with patch.object(launcher.subprocess, "Popen") as start:
            start.return_value.wait.side_effect = subprocess.TimeoutExpired("edge", 1)
            self.assertIs(launcher.open_personal_browser(url), start.return_value)
        start.assert_called_once()
        start.return_value.terminate.assert_not_called()
        start.return_value.kill.assert_not_called()

    def test_personal_late_edge_failure_stops_only_owned_server(self):
        import threading
        from unittest.mock import Mock

        stopped = threading.Event()
        url = "http://127.0.0.1:8766/#personal-browser=" + "L" * 43
        class RunningStream(io.StringIO):
            def __next__(self):
                try:
                    return super().__next__()
                except StopIteration:
                    if not stopped.wait(3):
                        raise RuntimeError("owned server did not receive stop")
                    raise
        server = FakeServer("", interrupt=True)
        server.stdout = RunningStream("Personal browser URL: " + url + "\n")
        def terminate():
            server.terminated = True
            stopped.set()
        server.terminate = terminate
        edge = Mock()
        edge.wait.return_value = 23
        output = io.StringIO()
        with patch.object(launcher.subprocess, "Popen", return_value=server), \
             patch.object(launcher, "personal_listener_ready"), \
             patch.object(launcher, "open_personal_browser", return_value=edge), \
             patch("sys.stdout", output):
            result = launcher.main(["--personal-browser-grant"])
        self.assertEqual(result, 1)
        self.assertTrue(server.terminated)
        self.assertIn("Edge起動が失敗", output.getvalue())
        edge.terminate.assert_not_called()
        edge.kill.assert_not_called()


if __name__ == "__main__":
    unittest.main(verbosity=2)
