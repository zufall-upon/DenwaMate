#!/usr/bin/env python3
"""Open the existing local WSL console from its Windows launcher."""
import hashlib
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading


URL = "http://127.0.0.1:8765/"
READY = "DenwaMate local PoC http://127.0.0.1:8765 / Ctrl-C to stop"
START = Path(__file__).resolve().with_name("start_wsl_poc.sh")
EDGE = Path("/mnt/c/Program Files (x86)/Microsoft/Edge/Application/msedge.exe")
PERSONAL_PORT = 8766
POWERSHELL = Path("/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe")


def open_browser(url=URL):
    subprocess.run(
        ["cmd.exe", "/c", "start", "", url],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def open_personal_browser(url):
    # The URL is deliberately passed as an argument, never through a shell.
    browser = subprocess.Popen(
        [str(EDGE), "--new-window", url],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )

    try:
        result = browser.wait(timeout=1)
    except subprocess.TimeoutExpired:
        return browser
    if result != 0:
        raise RuntimeError("browser launch unavailable")
    return None  # An existing Edge instance accepted the launch request.


def watch_personal_browser(browser, server, done, failed):
    # Observe only our launch child. Never terminate Edge or an existing profile.
    while not done.is_set():
        try:
            result = browser.wait(timeout=0.2)
        except subprocess.TimeoutExpired:
            continue
        except Exception:
            result = 1
        if result != 0 and not done.is_set():
            failed.set()
            try:
                if server.poll() is None:
                    server.terminate()
            except Exception:
                pass  # The main cleanup retains an unconfirmed shutdown.
        return


def personal_listener_ready(port, expected_instance):
    if (type(port) is not int or not 1024 <= port <= 65535 or port == 8765 or
            re.fullmatch(r"[0-9a-f]{64}", expected_instance) is None):
        raise ValueError("invalid personal endpoint")
    # Probe from the same Windows network namespace as Edge, without sending
    # the capability. Disable proxies and redirects; read only a public hash.
    script = (
        "$ErrorActionPreference='Stop';try{"
        "$q=[System.Net.HttpWebRequest]::Create('http://127.0.0.1:" + str(port) + "/');"
        "$q.Proxy=$null;$q.AllowAutoRedirect=$false;$q.Timeout=3000;"
        "$r=$q.GetResponse();try{if([int]$r.StatusCode -ne 200){exit 1};"
        "[Console]::Write($r.Headers['X-DenwaMate-Personal-Instance'])"
        "}finally{$r.Dispose()}}catch{exit 1}"
    )
    response = subprocess.run(
        [str(POWERSHELL), "-NoProfile", "-NonInteractive", "-Command", script],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        text=True, encoding="utf-8", timeout=10, check=True,
    )
    if response.stdout != expected_instance:
        raise ValueError("personal endpoint mismatch")


def personal_url(line, port):
    pattern = (r"Personal browser URL: (http://127\.0\.0\.1:" + str(port) +
               r"/#personal-browser=[A-Za-z0-9_-]{43})")
    match = re.fullmatch(pattern, line.rstrip("\r\n"))
    return match.group(1) if match else None


def launch_mode(argv):
    args = list(argv)
    if not args:
        return False, 8765
    # An installation may select another local console port explicitly.
    if len(args) == 2 and args[0] == "--port" and re.fullmatch(r"[0-9]{1,5}", args[1]):
        port = int(args[1])
        if 1024 <= port <= 65535 and port != PERSONAL_PORT:
            return False, port
    if args == ["--personal-browser-grant"]:
        return True, PERSONAL_PORT
    if (len(args) == 3 and args[:2] == ["--personal-browser-grant", "--port"]
            and re.fullmatch(r"[0-9]{1,5}", args[2])):
        port = int(args[2])
        if 1024 <= port <= 65535 and port != 8765:
            return True, port
    raise ValueError("invalid launcher options")


def _stop_signal(_signum, _frame):
    raise KeyboardInterrupt


def screen_wanted():
    """Whether to open the reception screen when DenwaMate has started.

    The tray application opens it on request, so it opens by itself only until
    an API key is saved: the first setup needs it.
    """
    if os.environ.get("DENWAMATE_TRAY") != "1":
        return True
    private = Path(os.environ.get("DENWAMATE_PRIVATE", ""))
    return not any((private / name / "api-key").exists() for name in ("application-private", "gemini-private"))


def watch_session_end(marker, source=0):
    """Stop like Ctrl+C when the tray reports that Windows is ending the session.

    No Windows program can start any more then; the marker tells the reception
    not to try (see headset_switch).
    """
    pending = b""
    while True:
        try:
            data = os.read(source, 256)
        except OSError:
            return
        if not data:
            return
        pending = (pending + data)[-256:]
        if b"session-end" in pending:
            marker.touch()
            os.kill(os.getpid(), signal.SIGTERM)
            return


def restore_headset():
    """Re-enable headset hands-free left off by an interrupted standby."""
    try:
        from windows_phone import headset_switch
        switch = headset_switch.default()
        if switch is not None and switch.restore() is not None:
            print("ヘッドセットのハンズフリーを元に戻しました。", flush=True)
    except Exception:
        print("ヘッドセットのハンズフリーを元に戻せませんでした。デバイスマネージャーで確認してください。", flush=True)


def main(argv=()):
    try:
        personal, port = launch_mode(argv)
    except (TypeError, ValueError):
        print("起動オプションを確認できません。", flush=True)
        return 2

    print("DenwaMateを起動しています。通話や有料接続は自動では始まりません。", flush=True)
    restore_headset()
    if os.environ.get("DENWAMATE_TRAY") == "1":
        print("終了するときは、先に画面で通話を終え、タスクトレイのDenwaMateで「終了」を選んでください。", flush=True)
    else:
        print("終了するときは、先に画面で通話を終え、この窓でCtrl+Cを押してください。", flush=True)
    page_url = f"http://127.0.0.1:{port}/"
    ready_line = f"DenwaMate local PoC http://127.0.0.1:{port} / Ctrl-C to stop"
    env = os.environ.copy()
    env["DENWAMATE_PORT"] = str(port)
    tray = os.environ.get("DENWAMATE_TRAY") == "1"
    marker = None
    if tray:
        marker = Path(tempfile.mkdtemp(prefix="denwamate-session-")) / "ending"
        env["DENWAMATE_SESSION_END"] = os.environ["DENWAMATE_SESSION_END"] = str(marker)
    command = ["sh", str(START)]
    if personal:
        command.append("--personal-browser-grant")
    try:
        server = subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
            env=env,
            start_new_session=True,
        )
    except OSError:
        print("起動処理を開始できません。WSLと既存環境を確認してください。", flush=True)
        return 1

    previous = {sig: signal.signal(sig, _stop_signal) for sig in (signal.SIGTERM, signal.SIGHUP)}
    ready = False
    interrupted = False
    failed = False
    browser_done, browser_failed = threading.Event(), threading.Event()
    browser_watcher = None
    if tray:
        threading.Thread(target=watch_session_end, args=(marker,), daemon=True).start()
    try:
        for line in server.stdout:
            if personal:
                # Child output can contain the capability, including on errors.
                if ready or not line.startswith("Personal browser URL"):
                    continue
                url = personal_url(line, port)
                if url is None:
                    print("本人専用画面の起動情報を確認できません。", flush=True)
                    failed = True
                    break
                try:
                    instance = hashlib.sha256(url.rsplit("=", 1)[1].encode("ascii")).hexdigest()
                    personal_listener_ready(port, instance)
                    browser = open_personal_browser(url)
                    if browser is not None:
                        browser_watcher = threading.Thread(target=watch_personal_browser,
                            args=(browser, server, browser_done, browser_failed), daemon=True)
                        browser_watcher.start()
                except Exception:
                    # Exception text and subprocess arguments may contain the URL.
                    print("本人専用画面を開けませんでした。通話やマイクは開始していません。", flush=True)
                    failed = True
                    break
                finally:
                    url = None
                    line = None
                ready = True
                print("本人専用画面の起動をEdgeへ依頼しました。通話やマイクはまだ開始していません。", flush=True)
                continue
            print(line, end="", flush=True)
            if not ready and line.rstrip("\r\n") == ready_line:
                ready = True
                if not screen_wanted():
                    continue
                try:
                    if port == 8765:
                        open_browser()
                    else:
                        open_browser(page_url)
                except (OSError, subprocess.CalledProcessError):
                    print(f"ブラウザを開けませんでした。手動で {page_url} を開いてください。", flush=True)
        result = 1 if failed else server.wait()
    except KeyboardInterrupt:
        interrupted = True
        result = 0
    except Exception:
        if not personal:
            raise
        print("本人専用画面の起動を確認できません。", flush=True)
        result = 1
    finally:
        browser_done.set()
        if browser_watcher is not None:
            browser_watcher.join(timeout=1)
        try:
            if server.poll() is None:
                print("DenwaMateを停止しています。", flush=True)
                server.terminate()
                try:
                    server.wait(timeout=30)
                except subprocess.TimeoutExpired:
                    print("停止を確認できませんでした。再起動せず状態を確認してください。", flush=True)
                    result = 1
        except Exception:
            if not personal:
                raise
            print("本人専用の起動処理の終了を確認できません。", flush=True)
            result = 1
        for sig, handler in previous.items():
            signal.signal(sig, handler)
        if server.poll() is not None:
            restore_headset()
            if marker is not None:
                shutil.rmtree(marker.parent, ignore_errors=True)
        try:
            server.stdout.close()
        except Exception:
            if not personal:
                raise
            print("本人専用の起動処理の終了を確認できません。", flush=True)
            result = 1
    if browser_failed.is_set():
        print("本人専用画面のEdge起動が失敗しました。終了状態を確認してください。", flush=True)
        result = 1
    if not ready and not interrupted:
        if personal:
            print("本人専用画面を起動できませんでした。状態を確認してください。", flush=True)
        else:
            print(
                "画面を起動できませんでした。すでに起動している場合や"
                f"ポート{port}を別のアプリが使用している場合は、既存の画面や利用状況を確認してください。",
                flush=True,
            )
        return result or 1
    return result


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
