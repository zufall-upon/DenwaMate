#!/usr/bin/env python3
"""Opt-in check of two owned virtual audio paths, never a physical microphone."""
import argparse
import http.server
import ipaddress
import json
import os
import re
import select
import shlex
import signal
import socket
import socketserver
import stat
import subprocess
import tempfile
import threading
import time
from pathlib import Path


# subprocess.run(timeout=...) kills the child internally on timeout.  Keep a
# reference instead: a timed-out command may still own a private namespace or
# be changing an owned module.  Its dependent resources must remain untouched.
HELD_COMMANDS = []
HELD_PROCESSES = []


def hold(process):
    if process not in HELD_PROCESSES:
        HELD_PROCESSES.append(process)


def hold_unconfirmed_applications(applications, invoke, private_command, props):
    """Keep session resources if the real app or its capture may remain."""
    try:
        _hold_unconfirmed_applications(applications, invoke, private_command, props)
    except BaseException:
        # Even an interrupt during reconciliation must prevent fixture teardown
        # from destroying the environment underneath an uncertain app.
        for app in applications:
            hold(app)
        raise


def _hold_unconfirmed_applications(applications, invoke, private_command, props):
    for app in applications:
        try:
            init_alive = process_start(app.fixture_init) == app.fixture_init_start
        except (FileNotFoundError, ProcessLookupError):
            init_alive = False
        except Exception:
            hold(app)
            continue
        if app.poll() is None or init_alive:
            hold(app)
    if applications and not HELD_PROCESSES:
        try:
            remaining = json.loads(invoke('pactl', '--format=json', 'list', 'source-outputs').stdout)
            objects = json.loads(private_command('pw-dump').stdout)
            if (not isinstance(remaining, list) or not isinstance(objects, list) or remaining or
                    any(o.get('type') == 'PipeWire:Interface:Node' and
                        str(props(o).get('media.class', '')).startswith('Stream/Input')
                        for o in objects)):
                hold(applications[-1])
        except Exception:
            hold(applications[-1])
    if applications and any(app in HELD_PROCESSES for app in applications):
        raise RuntimeError('real application or capture exit unconfirmed; session held')


def process_start(pid):
    return Path('/proc/' + str(pid) + '/stat').read_text().rsplit(')', 1)[1].split()[19]


def sandbox_process(args, **kwargs):
    # Bubblewrap's reported child-pid is namespace PID 1, NOT the command.
    # Never signal PID 1: its exit would kill the remaining namespace tasks.
    args = list(args)
    index = args.index('bwrap')
    separator = args.index('--', index)
    expected = Path(args[separator + 1]).name
    read_fd, write_fd = os.pipe()
    args[index + 1:index + 1] = ['--info-fd', str(write_fd)]
    process = None
    try:
        process = subprocess.Popen(args, pass_fds=(write_fd,), **kwargs)
        os.close(write_fd)
        write_fd = None
        deadline, data = time.monotonic() + 5, bytearray()
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not select.select([read_fd], [], [], remaining)[0]:
                raise RuntimeError('sandbox child identity timed out')
            chunk = os.read(read_fd, 4096)
            if not chunk:
                break
            data.extend(chunk)
            if len(data) > 65536:
                raise RuntimeError('sandbox child identity too large')
        info = json.loads(data)
        pid = info.get('child-pid')
        if type(pid) is not int or pid <= 0:
            raise RuntimeError('sandbox child identity unavailable')
        process.fixture_init, process.fixture_init_start = pid, process_start(pid)
        process.fixture_expected = expected
        return process
    except BaseException:
        if process is not None and process.poll() is None:
            hold(process)
        raise
    finally:
        os.close(read_fd)
        if write_fd is not None:
            os.close(write_fd)


def stop_owned(process, timeout):
    if process is None:
        return
    def namespace_start(pid):
        try:
            return process_start(pid)
        except (FileNotFoundError, ProcessLookupError):
            # procfs can report either ENOENT or ESRCH during process exit.
            return None
    try:
        if hasattr(process, 'fixture_init'):
            init = process.fixture_init
            start = namespace_start(init)
            if start is not None and start != process.fixture_init_start:
                raise RuntimeError('sandbox init identity changed')
            if process.poll() is None and start is not None:
                try:
                    children = Path(f'/proc/{init}/task/{init}/children').read_text().split()
                except (FileNotFoundError, ProcessLookupError):
                    # Only reconcile the race if the namespace init itself is
                    # gone. A live or reused init is still unconfirmed.
                    if namespace_start(init) is not None:
                        raise RuntimeError('sandbox children identity unconfirmed') from None
                    children = None
                if children is not None:
                    if len(children) != 1:
                        raise RuntimeError('sandbox command identity unconfirmed')
                    pid = int(children[0])
                    # Pin the process before checking its name/parent/start time so
                    # PID reuse cannot redirect even a graceful signal elsewhere.
                    try:
                        fd = os.pidfd_open(pid)
                        try:
                            stat_fields = Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()
                            comm = Path(f'/proc/{pid}/comm').read_text().strip()
                            if (int(stat_fields[1]) != init or comm != process.fixture_expected or
                                    process_start(pid) != stat_fields[19] or process_start(init) != start):
                                raise RuntimeError('sandbox command identity changed')
                            signal.pidfd_send_signal(fd, signal.SIGTERM)
                        finally:
                            os.close(fd)
                    except (ProcessLookupError, FileNotFoundError):
                        # The common wait still confirms launcher and namespace
                        # exit; never signal a numeric PID after this race.
                        pass
        elif process.poll() is None:
            process.terminate()
        process.wait(timeout)
        if hasattr(process, 'fixture_init'):
            deadline = time.monotonic() + timeout
            while True:
                start = namespace_start(process.fixture_init)
                if start is None:
                    break
                if start != process.fixture_init_start:
                    break
                if time.monotonic() >= deadline:
                    raise RuntimeError('sandbox namespace exit unconfirmed')
                time.sleep(.1)
    except BaseException:
        hold(process)
        raise


def bounded_run(args, *, timeout, check=False, capture_output=False, **kwargs):
    if capture_output:
        kwargs.update(stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    process = subprocess.Popen(args, **kwargs)
    try:
        stdout, stderr = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        HELD_COMMANDS.append(process)
        raise RuntimeError("command exit unconfirmed; held pid=" + str(process.pid)) from None
    except BaseException:
        if process.poll() is None:
            HELD_COMMANDS.append(process)
        raise
    result = subprocess.CompletedProcess(args, process.returncode, stdout, stderr)
    if check and result.returncode:
        raise subprocess.CalledProcessError(result.returncode, args, output=stdout, stderr=stderr)
    return result


def check_link_policy(session_callback=None):
    """Exercise stream linking on a private, hardware-free PipeWire core.

    This does not configure Dots or the user's PipeWire daemon. The private
    core has no hardware factories and WirePlumber loads only its policy profile.
    """
    # Runtime sockets are not source artifacts.  Keep them under the existing
    # private setup area, and retain each run's ordinary diagnostic result.
    # The short name also leaves room for nested Unix-socket paths.
    base = Path('/home/user/_temp/DenwaMate/.sortie-env/pw')
    base.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = base.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise RuntimeError('unsafe private fixture runtime')
    run = Path(tempfile.mkdtemp(prefix='lp-', dir=base))
    for name in ("runtime", "config", "state", "cache"):
        (run / name).mkdir(mode=0o700)
    config = run / "config" / "fixture.conf"
    with config.open("x", encoding="utf-8") as output:
        output.write("""\
context.properties = { core.daemon = true core.name = pipewire-0 }
context.spa-libs = {
  audio.convert.* = audioconvert/libspa-audioconvert
  support.* = support/libspa-support
}
context.modules = [
  { name = libpipewire-module-protocol-native }
  { name = libpipewire-module-metadata }
  { name = libpipewire-module-spa-node-factory }
  { name = libpipewire-module-client-node }
  { name = libpipewire-module-client-device }
  { name = libpipewire-module-access }
  { name = libpipewire-module-adapter }
  { name = libpipewire-module-link-factory }
  { name = libpipewire-module-session-manager }
]
context.objects = [
  { factory = metadata args = { metadata.name = default } }
  { factory = spa-node-factory
    args = { factory.name = support.node.driver node.name = Dummy-Driver } }
]
""")
    pulse_config = run / "config" / "fixture-pulse.conf"
    pulse_socket = run / "runtime" / "fixture-pulse"
    with pulse_config.open("x", encoding="utf-8") as output:
        output.write("""\
context.spa-libs = {
  audio.convert.* = audioconvert/libspa-audioconvert
  support.* = support/libspa-support
}
context.modules = [
  { name = libpipewire-module-protocol-native }
  { name = libpipewire-module-client-node }
  { name = libpipewire-module-adapter }
  { name = libpipewire-module-metadata }
  { name = libpipewire-module-protocol-pulse }
]
pulse.properties = {
  server.address = [ "unix:%s" ]
  pulse.allow-module-loading = false
}
pulse.rules = [
  { matches = [ { media.name = "fixture_dots_capture" } ]
    actions = { update-props = { target.object = fixture_target
      node.dont-fallback = true node.dont-reconnect = true node.dont-move = true } } }
]
""" % pulse_socket)
    env = {key: value for key, value in os.environ.items()
           if not (key.startswith(("PIPEWIRE_", "WIREPLUMBER_", "PULSE_", "SPA_")) or
                   key in {"DBUS_SESSION_BUS_ADDRESS", "DISPLAY", "WAYLAND_DISPLAY", "XDG_CONFIG_DIRS"})}
    env.update(XDG_RUNTIME_DIR=str(run / "runtime"), PIPEWIRE_RUNTIME_DIR=str(run / "runtime"),
               XDG_CONFIG_HOME=str(run / "config"), XDG_STATE_HOME=str(run / "state"),
               XDG_CACHE_HOME=str(run / "cache"), PIPEWIRE_REMOTE="pipewire-0")
    processes = []
    application_state = {'launch_attempted': False}
    daemons = set()
    observations = {}
    cleanup_errors = []
    completed = False
    core = None

    def launch(*args, stderr=subprocess.DEVNULL):
        process = subprocess.Popen(args, env=env, stdout=subprocess.DEVNULL, stderr=stderr, text=True)
        processes.append(process)
        return process

    def command(*args):
        return bounded_run(args, env=env, capture_output=True, text=True, timeout=5, check=True).stdout

    def wait_for(label, predicate, timeout=6):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            result = predicate()
            if result:
                return result
            time.sleep(0.1)
        raise RuntimeError(label + " not confirmed")

    def snapshot():
        objects = json.loads(command("pw-dump"))
        if any(obj.get("type") == "PipeWire:Interface:Device" for obj in objects):
            raise RuntimeError("private core unexpectedly exposed a device")
        return objects

    def properties(obj):
        return obj.get("info", {}).get("props", {})

    def nodes(objects, name):
        return [obj for obj in objects if obj.get("type") == "PipeWire:Interface:Node" and
                properties(obj).get("node.name") == name]

    def node(name):
        matches = nodes(snapshot(), name)
        if len(matches) > 1:
            raise RuntimeError("duplicate fixture node")
        return matches[0] if matches else None

    def links():
        objects = snapshot()
        names = {obj["id"]: properties(obj).get("node.name") for obj in objects
                 if obj.get("type") == "PipeWire:Interface:Node"}
        return [(names.get(obj["info"]["output-node-id"]), names.get(obj["info"]["input-node-id"]))
                for obj in objects if obj.get("type") == "PipeWire:Interface:Link"]

    def create_source(name):
        command("pw-cli", "create-node", "adapter",
                "{ factory.name = support.null-audio-sink node.name = " + name +
                " media.class = Audio/Source/Virtual object.linger = true "
                "audio.position = [ MONO ] monitor.passthrough = true }")
        source = wait_for("virtual source", lambda: node(name))
        props = properties(source)
        if props.get("factory.name") != "support.null-audio-sink" or props.get("media.class") != "Audio/Source/Virtual":
            raise RuntimeError("virtual source identity unconfirmed")
        return source

    def capture(name, target_serial, guarded):
        restrictions = (" node.dont-fallback = true node.dont-reconnect = true node.dont-move = true"
                        if guarded else "")
        return launch("pw-record", "--target", str(target_serial), "-P",
                      "{ node.name = " + name + restrictions + " }", "--rate", "8000",
                      "--channels", "1", "--format", "s16", "--raw", "-", stderr=subprocess.PIPE)

    def pulse_capture(name, device, media_name="fixture_dots_capture"):
        return launch("parec", "--server=unix:" + str(pulse_socket), "--device=" + device,
                      "--stream-name=" + media_name, "--property=node.name=" + name,
                      "--rate=8000", "--channels=1", "--format=s16le", "--raw",
                      stderr=subprocess.PIPE)

    def checked_stream(name, target_serial, guarded):
        stream = wait_for("capture node", lambda: node(name))
        props = properties(stream)
        if (props.get("media.class") != "Stream/Input/Audio" or
                str(props.get("target.object")) != str(target_serial) or
                (guarded and any(props.get(key) is not True for key in
                                 ("node.dont-fallback", "node.dont-reconnect", "node.dont-move")))):
            raise RuntimeError("capture stream properties unconfirmed")
        return stream

    def move(stream, target_serial):
        result = command("pw-metadata", str(stream["id"]), "target.object", str(target_serial), "Spa:Id")
        if "set property:" not in result:
            raise RuntimeError("metadata move request unconfirmed")

    def require_link(source, stream):
        wait_for("expected link", lambda: (source, stream) in links())

    def stays_on_target(stream):
        deadline = time.monotonic() + 1
        while time.monotonic() < deadline:
            actual = [source for source, sink in links() if sink == stream]
            if actual != ["fixture_target"]:
                raise RuntimeError("guarded capture moved or became unlinked")
            time.sleep(0.1)

    def stop_child(process):
        stop_owned(process, 3)

    def private_core_idle():
        objects = snapshot()
        for obj in objects:
            if obj.get("type") == "PipeWire:Interface:Link":
                return False
            if obj.get("type") != "PipeWire:Interface:Node":
                continue
            props = properties(obj)
            name = props.get("node.name")
            if name == "Dummy-Driver":
                continue
            if (name not in {"fixture_target", "fixture_alternative"} or
                    props.get("factory.name") != "support.null-audio-sink" or
                    props.get("media.class") != "Audio/Source/Virtual"):
                return False
        return True

    try:
        core = launch("pipewire", "-c", str(config))
        daemons.add(core)
        wait_for("private PipeWire socket", lambda: (run / "runtime" / "pipewire-0").is_socket() and core.poll() is None)
        policy = launch("wireplumber", "-p", "policy")
        daemons.add(policy)
        wait_for("private WirePlumber settings", lambda: policy.poll() is None and
                 any(obj.get("props", {}).get("metadata.name") == "sm-settings"
                     for obj in snapshot() if obj.get("type") == "PipeWire:Interface:Metadata"))
        target = create_source("fixture_target")
        alternative = create_source("fixture_alternative")
        target_serial = properties(target)["object.serial"]
        alternative_serial = properties(alternative)["object.serial"]

        pulse = launch("pipewire-pulse", "-c", str(pulse_config))
        daemons.add(pulse)
        wait_for("private Pulse socket", lambda: pulse_socket.is_socket() and pulse.poll() is None)
        pulse_control = pulse_capture("fixture_pulse_control", "fixture_target", "fixture_other")
        control = wait_for("Pulse control capture", lambda: node("fixture_pulse_control"))
        if any(properties(control).get(key) is not None for key in
               ("node.dont-fallback", "node.dont-reconnect", "node.dont-move")):
            raise RuntimeError("Pulse rule unexpectedly matched control stream")
        stop_child(pulse_control)
        wait_for("Pulse control removal", lambda: node("fixture_pulse_control") is None)

        pulse_wrong = pulse_capture("fixture_pulse_wrong_target", "fixture_alternative")
        wrong = checked_stream("fixture_pulse_wrong_target", "fixture_alternative", True)
        require_link("fixture_alternative", "fixture_pulse_wrong_target")
        observations["pulse_rule_target_override"] = "explicit client device won over rule target"
        stop_child(pulse_wrong)
        wait_for("Pulse wrong-target removal", lambda: node("fixture_pulse_wrong_target") is None)

        baseline = capture("fixture_baseline", target_serial, False)
        stream = checked_stream("fixture_baseline", target_serial, False)
        require_link("fixture_target", "fixture_baseline")
        move(stream, alternative_serial)
        require_link("fixture_alternative", "fixture_baseline")
        observations["unrestricted_metadata_move"] = "moved to alternative virtual source"
        stop_child(baseline)
        wait_for("baseline capture removal", lambda: node("fixture_baseline") is None)

        first = capture("fixture_guarded_1", target_serial, True)
        stream = checked_stream("fixture_guarded_1", target_serial, True)
        require_link("fixture_target", "fixture_guarded_1")
        pulse_first = pulse_capture("fixture_pulse_guarded_1", "fixture_target")
        pulse_stream = checked_stream("fixture_pulse_guarded_1", "fixture_target", True)
        require_link("fixture_target", "fixture_pulse_guarded_1")
        move(stream, alternative_serial)
        move(pulse_stream, alternative_serial)
        stays_on_target("fixture_guarded_1")
        stays_on_target("fixture_pulse_guarded_1")
        observations["guarded_metadata_move"] = "remained on target virtual source"
        current = node("fixture_target")
        if not current or current["id"] != target["id"] or properties(current)["object.serial"] != target_serial:
            raise RuntimeError("target identity changed before removal")
        command("pw-cli", "destroy", str(target["id"]))
        wait_for("target and capture removal", lambda: node("fixture_target") is None and
                 node("fixture_guarded_1") is None and node("fixture_pulse_guarded_1") is None)
        wait_for("capture exit after target removal", lambda: first.poll() is not None)
        wait_for("Pulse capture exit after target removal", lambda: pulse_first.poll() is not None)
        if first.returncode == 0 or any(sink == "fixture_guarded_1" for _, sink in links()):
            raise RuntimeError("capture removal after target loss unconfirmed")
        if pulse_first.returncode == 0 or any(sink == "fixture_pulse_guarded_1" for _, sink in links()):
            raise RuntimeError("Pulse capture removal after target loss unconfirmed")
        observations["target_loss"] = "native and Pulse captures exited nonzero; no remaining link"

        pulse_missing = pulse_capture("fixture_pulse_missing", "fixture_target")
        wait_for("missing Pulse device rejection", lambda: pulse_missing.poll() is not None)
        if pulse_missing.returncode == 0 or node("fixture_pulse_missing") is not None:
            raise RuntimeError("missing Pulse device rejection unconfirmed")
        observations["missing_pulse_device"] = "client exited nonzero without creating a capture node"

        replacement = create_source("fixture_target")
        new_serial = properties(replacement)["object.serial"]
        if new_serial == target_serial:
            raise RuntimeError("replacement source serial not distinct")
        missing = capture("fixture_stale_target", target_serial, True)
        wait_for("stale target rejection", lambda: missing.poll() is not None)
        error = missing.stderr.read()
        if missing.returncode == 0 or "defined target not found" not in error or node("fixture_stale_target") is not None:
            raise RuntimeError("stale target rejection unconfirmed")
        observations["old_serial_after_recreation"] = "defined target not found; capture exited nonzero"

        second = capture("fixture_guarded_2", new_serial, True)
        stream = checked_stream("fixture_guarded_2", new_serial, True)
        require_link("fixture_target", "fixture_guarded_2")
        pulse_second = pulse_capture("fixture_pulse_guarded_2", "fixture_target")
        pulse_stream = checked_stream("fixture_pulse_guarded_2", "fixture_target", True)
        require_link("fixture_target", "fixture_pulse_guarded_2")
        move(stream, alternative_serial)
        move(pulse_stream, alternative_serial)
        stays_on_target("fixture_guarded_2")
        stays_on_target("fixture_pulse_guarded_2")
        observations["recreated_capture"] = "native serial and Pulse rule stream properties verified; metadata move ignored"
        if second.poll() is not None or pulse_second.poll() is not None:
            raise RuntimeError("recreated capture unexpectedly stopped")
        observations["sandbox_boundary"] = check_sandbox_boundary(
            run, config, pulse_config, pulse_socket, env, session_callback=session_callback,
            application_state=application_state)
        completed = True
    finally:
        if HELD_COMMANDS or HELD_PROCESSES:
            cleanup_errors.append("command_exit_unconfirmed")
        inventory_checked = False
        for process in reversed(processes):
            if (HELD_COMMANDS or HELD_PROCESSES) and process not in daemons:
                cleanup_errors.append("client_held_after_cleanup_error")
                continue
            if process in daemons and not cleanup_errors and not inventory_checked:
                try:
                    if core is not None and core.poll() is None:
                        wait_for("private core idle inventory", private_core_idle, timeout=2)
                    inventory_checked = True
                except Exception as exc:
                    cleanup_errors.append("private_core_inventory_" + type(exc).__name__)
            if process in daemons and cleanup_errors:
                cleanup_errors.append("daemon_held_after_cleanup_error")
                continue
            try:
                stop_child(process)
            except Exception as exc:
                cleanup_errors.append(type(exc).__name__)
            if process.stderr is not None and process.poll() is not None:
                try:
                    process.stderr.close()
                except Exception as exc:
                    cleanup_errors.append(type(exc).__name__)
        result = {"private_runtime": str(run), "observations": observations,
                  "status": "isolated-fixture-pass" if completed and not cleanup_errors else "unconfirmed",
                  "owned_process_returncodes": [p.returncode for p in processes],
                  "owned_processes": [{"command": p.args[0], "pid": p.pid, "returncode": p.returncode}
                                      for p in processes],
                  "held_command_pids": [p.pid for p in HELD_COMMANDS],
                  "held_processes": [{"pid": p.pid, "namespace_init": getattr(p, "fixture_init", None),
                                      "returncode": p.returncode} for p in HELD_PROCESSES],
                  "cleanup_errors": cleanup_errors,
                  "physical_microphone": None if session_callback is not None else False,
                  "real_dots": None if application_state['launch_attempted'] else False,
                  "real_dots_launch_attempted": application_state['launch_attempted'],
                  "empty_profile_binary_launch_attempted": application_state.get('fixture_binary_launch_attempted', False),
                  "real_api": None if session_callback is not None else False}
        try:
            fd = os.open(run / "result.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as output:
                json.dump(result, output, indent=2)
                output.write("\n")
        except Exception as exc:
            cleanup_errors.append("result_write_" + type(exc).__name__)
            result["status"] = "unconfirmed"
        print(json.dumps(result))
        if cleanup_errors:
            raise RuntimeError("private fixture process cleanup unconfirmed")
    print("PASS: isolated stream linking policy only; Dots capture protection is not established.")


def check_sandbox_gui_network(runtime, bwrap, decoy_socket, command):
    """Exercise a virtual display and a fixed synthetic HTTP relay, not Dots.

    A TCP relay to the existing forbidden virtual Pulse server is a same-type
    control: sharing the host network exposes it despite the private audio env.
    The isolated GUI gets only a fixed Unix relay to a dummy HTTP server, not
    arbitrary outbound network or a host desktop/session bus.
    """
    servers = []
    web_path = runtime / "fixture-http"
    web_identity = None

    class Relay(socketserver.BaseRequestHandler):
        def handle(self):
            family, address = self.server.destination
            try:
                with socket.socket(family, socket.SOCK_STREAM) as peer:
                    peer.settimeout(3)
                    peer.connect(address)
                    deadline = time.monotonic() + 6
                    while time.monotonic() < deadline:
                        ready, _, _ = select.select([self.request, peer], [], [], .2)
                        for src in ready:
                            data = src.recv(65536)
                            if not data:
                                return
                            (peer if src is self.request else self.request).sendall(data)
            except OSError:
                return

    class HttpFixture(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            payload = b"synthetic-http-ok"
            self.send_response(200)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):
            pass

    def start(server):
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .05}, daemon=True)
        try:
            thread.start()
        except BaseException:
            server.server_close()
            raise
        servers.append((server, thread))
        return server

    try:
        http_server = start(http.server.HTTPServer(("127.0.0.1", 0), HttpFixture))
        web_relay = socketserver.UnixStreamServer(str(web_path), Relay)
        info = web_path.lstat()
        web_identity = (info.st_dev, info.st_ino)
        web_relay.destination = (socket.AF_INET, http_server.server_address)
        start(web_relay)
        pulse_relay = socketserver.TCPServer(("127.0.0.1", 0), Relay)
        pulse_relay.destination = (socket.AF_UNIX, str(decoy_socket))
        start(pulse_relay)
        pulse_port = pulse_relay.server_address[1]

        # This negative control uses only the owned, hardware-free decoy. It
        # intentionally shares networking but cannot see its Unix socket.
        shared = bwrap[:-1] + ["--share-net", "--"]
        test = command(*shared, "pactl", "--server=tcp:127.0.0.1:" + str(pulse_port),
                       "list", "short", "sources")
        if "fixture_alternative" not in test.stdout:
            raise RuntimeError("shared-network Pulse decoy control unavailable")

        gui_probe = '''\
import json, os, select, socket, subprocess, sys, time
def run(args, **kwargs):
    timeout = kwargs.pop("timeout")
    capture = kwargs.pop("capture_output", False)
    if capture:
        kwargs.update(stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    process = subprocess.Popen(args, **kwargs)
    try:
        stdout, stderr = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        # Do not exit the PID namespace while a child is alive: that would
        # make the kernel kill it. The outer supervisor reports the timeout.
        print("GUI command exit unconfirmed; waiting for owned child", file=sys.stderr, flush=True)
        process.communicate()
        raise RuntimeError("GUI command timed out") from None
    return subprocess.CompletedProcess(args, process.returncode, stdout, stderr)
def stop(process, seconds):
    if process.poll() is None:
        process.terminate()
    try:
        process.wait(timeout=seconds)
    except subprocess.TimeoutExpired:
        print("GUI process exit unconfirmed; waiting for owned child", file=sys.stderr, flush=True)
        process.wait()
        raise RuntimeError("GUI process timed out") from None
env = dict(os.environ, WAYLAND_DISPLAY="wayland-0", QT_QPA_PLATFORM="wayland")
compositor = subprocess.Popen(["kwin_wayland", "--virtual", "--socket", "wayland-0",
                               "--no-lockscreen"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
try:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if compositor.poll() is not None:
            raise RuntimeError("virtual compositor exited")
        check = run(["wayland-info"], env=env, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, timeout=2)
        if check.returncode == 0:
            break
        time.sleep(.1)
    else:
        raise RuntimeError("virtual display unavailable")
    qt = """\
import sys
from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QApplication, QLabel
app = QApplication([])
window = QLabel('synthetic fixture')
window.show()
def sample():
    exposed = bool(window.isVisible() and window.windowHandle() and window.windowHandle().isExposed())
    print('exposed' if exposed else 'unexposed', flush=True)
    if not exposed:
        app.exit(1)
QTimer.singleShot(1500, sample)
QTimer.singleShot(10000, app.quit)
sys.exit(app.exec())
"""
    window = subprocess.Popen(["python3", "-c", qt], env=env, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, text=True)
    try:
        ready, _, _ = select.select([window.stdout], [], [], 5)
        exposed = bool(ready and window.stdout.readline().strip() == "exposed" and window.poll() is None)
        http = run(["curl", "--silent", "--show-error", "--max-time", "3",
                               "--unix-socket", "/runtime/fixture-http", "http://fixture.invalid/"],
                              env=env, capture_output=True, text=True, timeout=5)
        private = run(["pactl", "list", "short", "sources"], env=env,
                                 capture_output=True, text=True, timeout=4)
        blocked = run(["pactl", "--server=tcp:127.0.0.1:" + sys.argv[1],
                                  "list", "short", "sources"], env=env,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=4)
        def socket_blocked(path):
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as candidate:
                try:
                    candidate.connect(path)
                    return False
                except OSError:
                    return True
        result = {"virtual_window_exposed_during_checks": exposed and window.poll() is None,
                  "fixed_http_relay": http.returncode == 0 and http.stdout == "synthetic-http-ok",
                   "private_source_only": private.returncode == 0 and
                       {line.split('\\t')[1] for line in private.stdout.strip().splitlines()} ==
                       {"fixture_target", "fixture_output.monitor"},
                  "outside_pulse_tcp_blocked": blocked.returncode != 0,
                  "outside_audio_sockets_blocked": all(socket_blocked(path) for path in sys.argv[2:]),
                  "alsa_absent": not os.path.exists("/dev/snd")}
    finally:
        stop(window, 3)
    print(json.dumps(result))
    if not all(result.values()):
        raise RuntimeError("virtual GUI/network boundary unconfirmed")
finally:
    stop(compositor, 4)
'''
        paths = [str(decoy_socket), str(decoy_socket.parent / "pipewire-0"),
                 "/run/user/" + str(os.getuid()) + "/pulse/native",
                 "/run/user/" + str(os.getuid()) + "/pipewire-0"]
        # Keep the namespace alive until dbus-run-session's daemon and any
        # compositor helpers have actually exited. PID-namespace teardown is
        # not an acceptable substitute for waiting for those children.
        supervisor = '''\
import os, subprocess, sys, time
baseline = {int(x) for x in os.listdir('/proc') if x.isdigit()}
p = subprocess.Popen(sys.argv[1:])
code = p.wait()
deadline = time.monotonic() + 5
while {int(x) for x in os.listdir('/proc') if x.isdigit()} - baseline:
    if time.monotonic() >= deadline:
        print('GUI descendants unconfirmed; namespace held', file=sys.stderr, flush=True)
        while {int(x) for x in os.listdir('/proc') if x.isdigit()} - baseline:
            time.sleep(.1)
        sys.exit(1)
    time.sleep(.1)
sys.exit(code)
'''
        result = command(*bwrap, "python3", "-c", supervisor, "dbus-run-session", "--", "python3", "-c", gui_probe,
                         str(pulse_port), *paths, check=False, timeout=25)
        try:
            observed = json.loads(result.stdout)
        except (ValueError, TypeError):
            raise RuntimeError("virtual GUI/network probe produced no valid observation") from None
        expected = {"virtual_window_exposed_during_checks", "fixed_http_relay", "private_source_only",
                    "outside_pulse_tcp_blocked", "outside_audio_sockets_blocked", "alsa_absent"}
        if (result.returncode != 0 or not isinstance(observed, dict) or set(observed) != expected or
                any(observed[key] is not True for key in expected)):
            failures = sorted(key for key in expected if not isinstance(observed, dict) or observed.get(key) is not True)
            raise RuntimeError("virtual GUI/network boundary unconfirmed: " + ", ".join(failures))
        return ("virtual Wayland window exposed; fixed synthetic HTTP relay worked; "
                "private source only and outside audio sockets/TCP blocked; shared-network control reached decoy")
    finally:
        failures = []
        if HELD_COMMANDS or HELD_PROCESSES:
            # A still-running GUI may depend on these relays. Do not unlink its
            # live socket or pretend the probe completed.
            raise RuntimeError("GUI command unconfirmed; relays held")
        for server, thread in reversed(servers):
            try:
                server.shutdown()
                server.server_close()
                thread.join(7)
                if thread.is_alive():
                    failures.append("server_thread_alive")
            except Exception as exc:
                failures.append(type(exc).__name__)
        if web_identity is not None:
            try:
                info = web_path.lstat()
                if not stat.S_ISSOCK(info.st_mode) or (info.st_dev, info.st_ino) != web_identity:
                    raise RuntimeError("synthetic relay identity changed")
                web_path.unlink()
            except Exception as exc:
                failures.append("relay_socket_" + type(exc).__name__)
        if failures:
            raise RuntimeError("synthetic GUI/network server cleanup unconfirmed")


def check_sandbox_boundary(run, core_config, pulse_config, decoy_socket, decoy_env,
                           session_callback=None, application_state=None):
    """Test disposable virtual audio and GUI, not a launcher for the real app.

    The caller's two virtual sources are the reachable-outside decoy. A
    second, hardware-free core exposes only the permitted virtual source.
    Audio samples are discarded; no host audio device or shared daemon is used.
    """
    if application_state is None:
        application_state = {'launch_attempted': False}
    root = run / "sandbox-fixture"
    root.mkdir(mode=0o700)
    for name in ("runtime", "config", "state", "cache"):
        (root / name).mkdir(mode=0o700)
    runtime = root / "runtime"
    socket = runtime / "fixture-pulse"
    config = root / "config" / "pulse.conf"
    with config.open("x", encoding="utf-8") as output:
        output.write(pulse_config.read_text(encoding="utf-8").replace(str(decoy_socket), str(socket)))
    env = dict(decoy_env)
    env.update(XDG_RUNTIME_DIR=str(runtime), PIPEWIRE_RUNTIME_DIR=str(runtime),
               XDG_CONFIG_HOME=str(root / "config"), XDG_STATE_HOME=str(root / "state"),
               XDG_CACHE_HOME=str(root / "cache"), PIPEWIRE_REMOTE="pipewire-0")
    processes = []
    daemons = []

    def command(*args, check=True, timeout=5):
        return bounded_run(args, env=env, capture_output=True, text=True, timeout=timeout, check=check)

    def launch(*args, daemon=False):
        options = dict(env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        process = sandbox_process(args, **options) if args[0] == 'bwrap' else subprocess.Popen(args, **options)
        processes.append(process)
        if daemon:
            daemons.append(process)
        return process

    def wait_for(label, predicate, timeout=6):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            value = predicate()
            if value:
                return value
            time.sleep(.1)
        raise RuntimeError(label + " not confirmed")

    def snapshot():
        objects = json.loads(command("pw-dump").stdout)
        if any(obj.get("type") == "PipeWire:Interface:Device" for obj in objects):
            raise RuntimeError("sandbox private core unexpectedly exposed a device")
        for obj in objects:
            if obj.get("type") != "PipeWire:Interface:Node":
                continue
            node_props = obj.get("info", {}).get("props", {})
            if str(node_props.get("media.class", "")).startswith("Audio/Source") and (
                    node_props.get("node.name") != "fixture_target" or
                    node_props.get("factory.name") != "support.null-audio-sink" or
                    node_props.get("media.class") != "Audio/Source/Virtual"):
                raise RuntimeError("unexpected source on sandbox private core")
        return objects

    def props(obj):
        return obj.get("info", {}).get("props", {})

    def node(name):
        found = [obj for obj in snapshot() if obj.get("type") == "PipeWire:Interface:Node"
                 and props(obj).get("node.name") == name]
        if len(found) > 1:
            raise RuntimeError("duplicate sandbox fixture node")
        return found[0] if found else None

    def source():
        command("pw-cli", "create-node", "adapter",
                "{ factory.name = support.null-audio-sink node.name = fixture_target "
                "media.class = Audio/Source/Virtual object.linger = true "
                "audio.position = [ MONO ] monitor.passthrough = true }")
        result = wait_for("sandbox virtual source", lambda: node("fixture_target"))
        if (props(result).get("factory.name") != "support.null-audio-sink" or
                props(result).get("media.class") != "Audio/Source/Virtual"):
            raise RuntimeError("sandbox source identity unconfirmed")
        return result

    def linked_sources(name):
        objects = snapshot()
        names = {obj["id"]: props(obj).get("node.name") for obj in objects
                 if obj.get("type") == "PipeWire:Interface:Node"}
        return {names.get(obj["info"]["output-node-id"]) for obj in objects
                if obj.get("type") == "PipeWire:Interface:Link" and
                names.get(obj["info"]["input-node-id"]) == name}

    # A private mount tree and network namespace are essential here. No host
    # home, runtime, /tmp, display, session bus, or /dev/snd is mounted. The
    # virtual compositor needs a synthetic passwd/group and font config.
    passwd = root / "config" / "passwd"
    group = root / "config" / "group"
    with passwd.open("x", encoding="utf-8") as output:
        output.write("fixture:x:%d:%d:Fixture:/tmp:/bin/sh\n" % (os.getuid(), os.getgid()))
    with group.open("x", encoding="utf-8") as output:
        output.write("fixture:x:%d:\n" % os.getgid())
    bwrap = ["bwrap", "--unshare-all", "--unshare-user", "--disable-userns", "--assert-userns-disabled",
             "--ro-bind", "/usr", "/usr",
             "--symlink", "usr/bin", "/bin", "--symlink", "usr/lib", "/lib",
             "--symlink", "usr/lib64", "/lib64", "--ro-bind", str(passwd), "/etc/passwd",
             "--ro-bind", str(group), "/etc/group", "--ro-bind", "/etc/fonts", "/etc/fonts",
             "--proc", "/proc", "--dev", "/dev", "--perms", "1777", "--tmpfs", "/tmp",
             "--bind", str(runtime), "/runtime", "--clearenv",
             "--setenv", "PATH", "/usr/bin", "--setenv", "HOME", "/tmp",
             "--setenv", "XDG_RUNTIME_DIR", "/runtime", "--setenv", "PIPEWIRE_RUNTIME_DIR", "/runtime",
             "--setenv", "XDG_CONFIG_HOME", "/tmp/config", "--setenv", "XDG_CACHE_HOME", "/tmp/cache",
             "--setenv", "LIBGL_ALWAYS_SOFTWARE", "1", "--setenv", "KWIN_COMPOSE", "Q",
             "--setenv", "PIPEWIRE_REMOTE", "pipewire-0", "--setenv", "PULSE_SERVER", "unix:/runtime/fixture-pulse", "--"]

    def sandbox(*args, check=True):
        return command(*bwrap, *args, check=check)

    def capture(name):
        return launch(*bwrap, "parec", "--stream-name=fixture_dots_capture",
                      "--property=node.name=" + name, "--rate=8000", "--channels=1",
                      "--format=s16le", "--raw")

    def stop(process):
        stop_owned(process, 3)

    def host_inventory():
        server = "--server=unix:/run/user/" + str(os.getuid()) + "/pulse/native"
        def query(*args):
            result = bounded_run(["pactl", server, "--format=json", *args],
                                    capture_output=True, text=True, timeout=5, check=True)
            return json.loads(result.stdout)
        info = query("info")
        modules = sorted((item["name"], item.get("argument") or "") for item in query("list", "modules"))
        devices = []
        for kind in ("sources", "sinks"):
            devices.append(sorted((item["index"], item["name"], item.get("owner_module"), item["mute"],
                                   json.dumps(item.get("volume"), sort_keys=True)) for item in query("list", kind)))
        return (info["default_source_name"], info["default_sink_name"], modules, devices)

    before = host_inventory()
    cleanup_errors = []
    observations = {}
    completed = False
    outside_unchanged = None
    try:
        # Same-type control: an environment-selected private server is not a
        # boundary if a client can explicitly select the decoy Pulse socket.
        control = bounded_run(["pactl", "--server=unix:" + str(decoy_socket), "list", "short", "sources"],
                                 env=env, capture_output=True, text=True, timeout=5, check=True)
        if "fixture_alternative" not in control.stdout:
            raise RuntimeError("environment-only decoy control unavailable")
        observations["environment_only"] = "explicit alternate Pulse socket exposed forbidden virtual source"

        core = launch("pipewire", "-c", str(core_config), daemon=True)
        wait_for("sandbox private core", lambda: (runtime / "pipewire-0").is_socket() and core.poll() is None)
        policy = launch("wireplumber", "-p", "policy", daemon=True)
        wait_for("sandbox policy", lambda: policy.poll() is None and
                 any(obj.get("props", {}).get("metadata.name") == "sm-settings"
                     for obj in snapshot() if obj.get("type") == "PipeWire:Interface:Metadata"))
        target = source()
        command('pw-cli', 'create-node', 'adapter',
                '{ factory.name = support.null-audio-sink node.name = fixture_output '
                'media.class = Audio/Sink object.linger = true audio.position = [ MONO ] '
                'monitor.passthrough = true }')
        output = wait_for('sandbox virtual output', lambda: node('fixture_output'))
        if (props(output).get('factory.name') != 'support.null-audio-sink' or
                props(output).get('media.class') != 'Audio/Sink'):
            raise RuntimeError('sandbox output identity unconfirmed')
        pulse = launch("pipewire-pulse", "-c", str(config), daemon=True)
        wait_for("sandbox private Pulse", lambda: socket.is_socket() and pulse.poll() is None)
        wait_for("private default source", lambda: sandbox("pactl", "get-default-source", check=False).stdout.strip() == "fixture_target")
        listed = sandbox("pactl", "list", "short", "sources").stdout
        names = {line.split('\t')[1] for line in listed.strip().splitlines()}
        if names != {'fixture_target', 'fixture_output.monitor'}:
            raise RuntimeError("private source inventory is not limited to target and owned output monitor")
        sinks = sandbox('pactl', 'list', 'short', 'sinks').stdout.strip().splitlines()
        if {line.split('\t')[1] for line in sinks} != {'fixture_output'}:
            raise RuntimeError('private output inventory is not limited to owned sink')

        # Both the synthetic outside sockets and ordinary host paths must be
        # inaccessible even when a child supplies their absolute names.
        probe = """import json,os,socket,stat,sys
paths=sys.argv[1:]
result={}
for path in paths:
    s=socket.socket(socket.AF_UNIX)
    try:
        s.connect(path)
        result[path]='connected'
    except OSError:
        result[path]='blocked'
    finally:
        s.close()
result['snd_present']=os.path.exists('/dev/snd')
try:
    os.mknod('/dev/fixture-no-open', stat.S_IFCHR | 0o600, os.makedev(240,253))
    result['device_node_created']=True
except OSError:
    result['device_node_created']=False
print(json.dumps(result))
"""
        paths = [str(decoy_socket), str(Path(decoy_env["PIPEWIRE_RUNTIME_DIR"]) / "pipewire-0"),
                 "/run/user/" + str(os.getuid()) + "/pulse/native",
                 "/run/user/" + str(os.getuid()) + "/pipewire-0"]
        boundary = json.loads(sandbox("python3", "-c", probe, *paths).stdout)
        if (boundary.get("snd_present") or boundary.get("device_node_created") is not False or
                any(boundary.get(path) != "blocked" for path in paths)):
            raise RuntimeError("host socket or ALSA bypass available in sandbox")
        forbidden = launch(*bwrap, "parec", "--device=fixture_alternative",
                           "--property=node.name=sandbox_explicit_forbidden", "--rate=8000", "--channels=1",
                           "--format=s16le", "--raw")
        wait_for("explicit device request", lambda: forbidden.poll() is not None or node("sandbox_explicit_forbidden"))
        time.sleep(.5)
        actual = linked_sources("sandbox_explicit_forbidden")
        if actual - {"fixture_target"} or (forbidden.poll() == 0):
            raise RuntimeError("explicit forbidden source reached or exit misreported")
        explicit_result = "fallback to allowed target" if actual else "no link"
        stop(forbidden)
        wait_for("explicit capture removal", lambda: node("sandbox_explicit_forbidden") is None)
        observations["boundary"] = ("outside Pulse/PipeWire sockets blocked, /dev/snd absent, device node creation blocked; "
                                    "explicit forbidden device: " + explicit_result)

        first = capture("sandbox_default_1")
        wait_for("sandbox default capture link", lambda: node("sandbox_default_1") and linked_sources("sandbox_default_1") == {"fixture_target"})
        serial = props(target)["object.serial"]
        current = node("fixture_target")
        if not current or current["id"] != target["id"] or props(current)["object.serial"] != serial:
            raise RuntimeError("sandbox target identity changed before removal")
        command("pw-cli", "destroy", str(target["id"]))
        wait_for("sandbox target loss", lambda: node("fixture_target") is None and node("sandbox_default_1") is None)
        wait_for("sandbox capture abnormal exit", lambda: first.poll() is not None)
        if first.returncode == 0:
            raise RuntimeError("sandbox capture did not fail on target loss")
        missing = capture("sandbox_default_missing")
        wait_for("missing default request settled", lambda: missing.poll() is not None or node("sandbox_default_missing"))
        time.sleep(.5)
        objects = snapshot()
        if any(obj.get("type") == "PipeWire:Interface:Link" for obj in objects):
            raise RuntimeError("sandbox missing-default capture linked unexpectedly")
        stop(missing)
        wait_for("missing default capture removal", lambda: node("sandbox_default_missing") is None)
        replacement = source()
        if props(replacement)["object.serial"] == serial:
            raise RuntimeError("sandbox replacement source serial not distinct")
        replacement_default = sandbox('pactl', 'get-default-source', check=False).stdout.strip()
        if replacement_default not in {'fixture_target', 'fixture_output.monitor'}:
            raise RuntimeError('sandbox replacement default is not an owned virtual source')
        second = capture("sandbox_default_2")
        wait_for("recreated sandbox capture", lambda: node("sandbox_default_2") and linked_sources("sandbox_default_2") == {"fixture_target"})
        observations["gui_network"] = check_sandbox_gui_network(runtime, bwrap, decoy_socket, command)
        stop(second)
        wait_for("sandbox graceful capture cleanup", lambda: node("sandbox_default_2") is None)
        observations["loss_and_recreate"] = (
            'guarded capture exited on loss; missing capture did not link; replacement linked; '
            'server default after replacement: ' + replacement_default)
        observations["graceful_child_exit"] = "sandbox capture stopped normally; capture node disappeared"
        observations["forced_child_exit"] = "not run in this candidate; previous results remain unchanged"
        observations["rootless_desktop_network"] = check_rootless_desktop_network(
            root, bwrap, decoy_socket, env, command, node, props, source, linked_sources, wait_for,
            session_callback=session_callback, application_state=application_state)
        completed = True
    finally:
        if HELD_COMMANDS or HELD_PROCESSES:
            cleanup_errors.append("command_exit_unconfirmed")
        for process in reversed(processes):
            if process in daemons:
                continue
            if HELD_COMMANDS or HELD_PROCESSES:
                cleanup_errors.append("client_held_after_cleanup_error")
                continue
            try:
                stop(process)
            except Exception as exc:
                cleanup_errors.append("client_" + type(exc).__name__)
        if daemons and daemons[0].poll() is None:
            try:
                def private_idle():
                    objects = snapshot()
                    return not (any(obj.get("type") == "PipeWire:Interface:Link" for obj in objects) or
                                any(obj.get("type") == "PipeWire:Interface:Node" and
                                    props(obj).get("node.name") not in {"Dummy-Driver", "fixture_target", "fixture_output"}
                                    for obj in objects))
                wait_for("sandbox private idle", private_idle, timeout=2)
            except Exception as exc:
                cleanup_errors.append("private_inventory_" + type(exc).__name__)
        for process in reversed(daemons):
            if cleanup_errors:
                cleanup_errors.append("daemon_held_after_cleanup_error")
                continue
            try:
                stop(process)
            except Exception as exc:
                cleanup_errors.append("daemon_" + type(exc).__name__)
        try:
            outside_unchanged = host_inventory() == before
            if not outside_unchanged:
                cleanup_errors.append("host_audio_inventory_changed")
        except Exception as exc:
            cleanup_errors.append("host_inventory_" + type(exc).__name__)
        result = {"status": "pass" if completed and not cleanup_errors else "unconfirmed",
                  "observations": observations, "host_audio_inventory_unchanged": outside_unchanged,
                  "owned_processes": [{"command": process.args[0], "pid": process.pid,
                                        "returncode": process.returncode} for process in processes],
                  "held_command_pids": [p.pid for p in HELD_COMMANDS],
                  "held_processes": [{"pid": p.pid, "namespace_init": getattr(p, "fixture_init", None),
                                      "returncode": p.returncode} for p in HELD_PROCESSES],
                  "cleanup_errors": cleanup_errors,
                  "physical_microphone": None if session_callback is not None else False,
                  "real_dots": None if application_state['launch_attempted'] else False,
                  "real_dots_launch_attempted": application_state['launch_attempted'],
                  "empty_profile_binary_launch_attempted": application_state.get('fixture_binary_launch_attempted', False),
                  "real_api": None if session_callback is not None else False}
        try:
            fd = os.open(root / "result.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as output:
                json.dump(result, output, indent=2)
                output.write("\n")
        except Exception as exc:
            cleanup_errors.append("result_write_" + type(exc).__name__)
        if cleanup_errors:
            raise RuntimeError("sandbox fixture cleanup unconfirmed: " + ", ".join(cleanup_errors))
    observations["outside_inventory"] = "host defaults, modules, source/sink identity, mute and volume unchanged"
    observations["owned_cleanup"] = "sandbox processes reaped and private inventory idle"
    return observations


def check_singleton_competition(work, runtime, x_socket_dir, passwd, group, application_state,
                                decoy_address, decoy_port, abstract_name):
    """Compare singleton behavior without exposing the real home or host PIDs.

    Both clients are inside an outer owned PID/network namespace. The normal
    comparator shares that PID namespace; the isolated client has another PID
    namespace. Their /tmp mounts differ except for the owned X11 socket. No
    external networking is needed or available for this empty-profile test.
    """
    application_state['fixture_binary_launch_attempted'] = None
    script = r'''\
import json, os, re, select, signal, socket, stat, subprocess, sys, time
from pathlib import Path

work, runtime, xdir, passwd, group = map(Path, sys.argv[1:6])
decoy_address, decoy_port, abstract_name = sys.argv[6], int(sys.argv[7]), sys.argv[8]
normal, isolated = work / 'normal-tmp', work / 'isolated-tmp'
for path in (normal, isolated):
    path.mkdir(mode=0o700)
    (path / 'home').mkdir(mode=0o700)
    (path / '.X11-unix').mkdir(mode=0o700)
profiles = [work / 'normal-first-profile', work / 'isolated-first-profile']
for profile in profiles:
    profile.mkdir(mode=0o700)

def prefix(side, profile):
    tmp = normal if side == 'normal' else isolated
    args = ['bwrap', '--unshare-user', '--disable-userns', '--assert-userns-disabled',
            '--unshare-ipc', '--unshare-uts', '--uid', str(os.getuid()), '--gid', str(os.getgid())]
    if side == 'isolated':
        args += ['--unshare-pid', '--unshare-net']
    return args + ['--ro-bind', '/usr', '/usr', '--symlink', 'usr/bin', '/bin',
        '--symlink', 'usr/lib', '/lib', '--symlink', 'usr/lib64', '/lib64',
        '--ro-bind', str(passwd), '/etc/passwd', '--ro-bind', str(group), '/etc/group',
        '--ro-bind', '/etc/fonts', '/etc/fonts', '--ro-bind', '/etc/X11', '/etc/X11',
        '--proc', '/proc', '--dev', '/dev', '--bind', str(tmp), '/tmp',
        '--bind', str(xdir), '/tmp/.X11-unix', '--bind', str(runtime), '/runtime',
        '--bind', str(profile), '/fixture-profile', '--chdir', '/tmp', '--clearenv',
        '--setenv', 'PATH', '/usr/bin', '--setenv', 'HOME', '/tmp/home',
        '--setenv', 'XDG_CONFIG_HOME', '/tmp/home/config', '--setenv', 'XDG_CACHE_HOME', '/tmp/home/cache',
        '--setenv', 'XDG_RUNTIME_DIR', '/runtime', '--setenv', 'PIPEWIRE_RUNTIME_DIR', '/runtime',
        '--setenv', 'PIPEWIRE_REMOTE', 'pipewire-0', '--setenv', 'PULSE_SERVER', 'unix:/runtime/fixture-pulse',
        '--setenv', 'DISPLAY', ':109', '--setenv', 'LIBGL_ALWAYS_SOFTWARE', '1', '--']

probe = r"""\
import json, os, signal, socket, subprocess, sys
def connected(path):
    with socket.socket(socket.AF_UNIX) as s:
        s.settimeout(1)
        try: s.connect(path); return True
        except OSError: return False
def tcp_connected(address, port):
    with socket.socket(socket.AF_INET) as s:
        s.settimeout(1)
        try: s.connect((address, port)); return True
        except OSError: return False
def parent_root_blocked(pid):
    try: os.stat('/proc/%s/root/etc/hostname' % pid); return False
    except (FileNotFoundError, PermissionError, ProcessLookupError): return True
own_signal = False
peer_signal = None
if sys.argv[1] == 'isolated':
    def caught(*_):
        global own_signal
        own_signal = True
    signal.signal(signal.SIGUSR1, caught)
    if os.getpid() != 2: raise RuntimeError('isolated test PID is not 2')
    os.kill(2, signal.SIGUSR1)
else:
    try:
        os.kill(int(sys.argv[2]), signal.SIGUSR1)
        peer_signal = True
    except OSError:
        peer_signal = False
def ok(*args):
    try:
        return subprocess.run(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=3).returncode == 0
    except subprocess.TimeoutExpired: return False
fds = []
for value in os.listdir('/proc/self/fd'):
    if value.isdigit() and int(value) > 2:
        try: os.fstat(int(value)); fds.append(int(value))
        except OSError: pass
print(json.dumps({'pid': os.getpid(), 'pid_ns': os.readlink('/proc/self/ns/pid'),
    'net_ns': os.readlink('/proc/self/ns/net'), 'same_number_signal_self': own_signal, 'peer_signal': peer_signal,
    'guard_visible': os.path.exists('/proc/2'), 'parent_roots_blocked': all(parent_root_blocked(x) for x in (1, 2)),
    'host_home_absent': not os.path.exists('/home/user'), 'alsa_absent': not os.path.exists('/dev/snd'),
    'bus_absent': not os.environ.get('DBUS_SESSION_BUS_ADDRESS') and not os.path.exists('/run/user/%d/bus' % os.getuid()) and not os.path.exists('/runtime/bus'),
    'host_audio_absent': not os.path.exists('/run/user/%d/pulse/native' % os.getuid()) and not os.path.exists('/run/user/%d/pipewire-0' % os.getuid()),
    'outside_tcp_blocked': not tcp_connected(sys.argv[3], int(sys.argv[4])),
    'outside_abstract_blocked': not connected('\0' + sys.argv[5]), 'no_extra_fds': not fds,
    'portal_blocked': not ok('dbus-send', '--session', '--print-reply', '--dest=org.freedesktop.portal.Desktop', '/org/freedesktop/portal/desktop', 'org.freedesktop.DBus.Peer.Ping'),
    'shared_socket': connected('/runtime/singleton-probe'), 'normal_socket': connected('/tmp/singleton-probe'),
    'private_audio': ok('pactl', 'get-default-source'), 'private_x11': ok('xdpyinfo', '-display', ':109')}))
"""

children = []
guard = None
isolated_guard = None
listeners = []
socket_paths = []
results = {'boundary': None, 'binary_launch_attempted': False, 'binary_flags': ['--no-sandbox'],
           'directions': [], 'error': None, 'cleanup': None}

def descend(pid):
    found, queue = [], [pid]
    while queue:
        parent = queue.pop(0)
        try:
            tasks = list(Path('/proc/%d/task' % parent).iterdir())
            for task in tasks:
                for child in (task / 'children').read_text().split():
                    number = int(child)
                    if number not in found:
                        found.append(number)
                        queue.append(number)
        except (FileNotFoundError, ProcessLookupError):
            pass
    return found

def main_process(p):
    for pid in descend(p.pid):
        try:
            if os.readlink('/proc/%d/exe' % pid) == '/usr/lib/chatgpt/ChatGPT':
                fields = Path('/proc/%d/stat' % pid).read_text().rsplit(')', 1)[1].split()
                return (pid, fields[19])
        except (FileNotFoundError, ProcessLookupError):
            pass
    return None

def alive(identity):
    if identity is None: return False
    pid, start = identity
    try:
        return (Path('/proc/%d/stat' % pid).read_text().rsplit(')', 1)[1].split()[19] == start and
                os.readlink('/proc/%d/exe' % pid) == '/usr/lib/chatgpt/ChatGPT')
    except (FileNotFoundError, ProcessLookupError):
        return False

def launch(side, profile):
    log = (work / ('%s-%d.log' % (side, len(children)))).open('xb')
    try:
        results['binary_launch_attempted'] = True
        # The already-contained, network-disconnected fixture disables nested
        # user namespaces; Chromium's own sandbox cannot start under that
        # condition. This flag is a test limitation, not a production launch.
        p = subprocess.Popen(prefix(side, profile) + ['/usr/lib/chatgpt/ChatGPT', '--no-sandbox',
                             '--user-data-dir=/fixture-profile'], stdin=subprocess.DEVNULL, stdout=log, stderr=log)
    finally:
        log.close()
    children.append(p)
    p.fixture_log = Path(log.name)
    return p

def stop(p):
    if p.poll() is None:
        identity = main_process(p)
        if identity is None:
            raise RuntimeError('owned fixture application identity unavailable')
        fd = os.pidfd_open(identity[0])
        try:
            if not alive(identity): raise RuntimeError('owned fixture application identity changed')
            signal.pidfd_send_signal(fd, signal.SIGTERM)
        finally:
            os.close(fd)
    p.wait(timeout=12)

def lock_identity(profile):
    path = profile / 'SingletonLock'
    try:
        info = path.lstat()
        if not stat.S_ISLNK(info.st_mode): raise RuntimeError('fixture lock is not a symlink')
        target = os.readlink(path)
        if not re.search(r'-[0-9]+$', target): raise RuntimeError('fixture lock PID unavailable')
        return [info.st_dev, info.st_ino, target]
    except FileNotFoundError:
        return None

def socket_identity(profile, side):
    path = profile / 'SingletonSocket'
    try:
        info = path.lstat()
        if not stat.S_ISLNK(info.st_mode): raise RuntimeError('fixture socket link is not a symlink')
        target = os.readlink(path)
        if not target.startswith('/tmp/') or '..' in Path(target).parts:
            raise RuntimeError('fixture socket is outside private tmp')
        host_path = (normal if side == 'normal' else isolated) / target.removeprefix('/tmp/')
        endpoint = host_path.stat()
        if not stat.S_ISSOCK(endpoint.st_mode): raise RuntimeError('fixture endpoint is not a socket')
        return [info.st_dev, info.st_ino, target, endpoint.st_dev, endpoint.st_ino]
    except FileNotFoundError:
        return None

try:
    guard = subprocess.Popen([sys.executable, '-B', '-c',
        "import signal,sys; n=[0]; signal.signal(signal.SIGUSR1,lambda *_:n.__setitem__(0,n[0]+1)); "
        "print('ready',flush=True); sys.stdin.readline(); print(n[0],flush=True); sys.stdin.readline()"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    if guard.pid != 2 or guard.stdout.readline().strip() != 'ready':
        raise RuntimeError('outer PID guard unavailable')
    for path in (runtime / 'singleton-probe', normal / 'singleton-probe'):
        server = socket.socket(socket.AF_UNIX)
        server.bind(str(path)); server.listen(8)
        info = path.lstat(); socket_paths.append((path, info.st_dev, info.st_ino)); listeners.append(server)
    isolated_guard = subprocess.Popen(prefix('isolated', profiles[0]) + [sys.executable, '-B', '-c',
        "import signal,sys; n=[0]; signal.signal(signal.SIGUSR1,lambda *_:n.__setitem__(0,n[0]+1)); "
        "print('ready',flush=True); sys.stdin.readline(); print(n[0],flush=True); sys.stdin.readline()"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    if not select.select([isolated_guard.stdout], [], [], 8)[0] or isolated_guard.stdout.readline().strip() != 'ready':
        raise RuntimeError('isolated PID guard unavailable')
    nested = []
    for pid in descend(isolated_guard.pid):
        try:
            rows = Path('/proc/%d/status' % pid).read_text().splitlines()
            aliases = next(row.split()[1:] for row in rows if row.startswith('NSpid:'))
            if len(aliases) > 1 and aliases[-1] == '2': nested.append(pid)
        except (FileNotFoundError, ProcessLookupError, StopIteration):
            pass
    if len(nested) != 1: raise RuntimeError('isolated guard identity ambiguous')
    observations = {}
    for side in ('normal', 'isolated'):
        p = subprocess.run(prefix(side, profiles[0]) + ['python3', '-B', '-c', probe, side, str(nested[0]),
                           decoy_address, str(decoy_port), abstract_name], stdin=subprocess.DEVNULL,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=12)
        if p.returncode: raise RuntimeError('boundary probe failed: ' + p.stderr.strip())
        observations[side] = json.loads(p.stdout)
    guard.stdin.write('check\n'); guard.stdin.flush()
    guard_signals = guard.stdout.readline().strip()
    isolated_guard.stdin.write('check\n'); isolated_guard.stdin.flush()
    isolated_guard_signals = isolated_guard.stdout.readline().strip()
    n, i = observations['normal'], observations['isolated']
    results['boundary'] = {'normal_and_isolated': observations, 'outer_pid2_signals': int(guard_signals),
                           'normal_to_isolated_signals': int(isolated_guard_signals),
                           'network': 'both disconnected from host; shared pathname socket works across net namespaces'}
    common = ('guard_visible', 'parent_roots_blocked', 'host_home_absent', 'alsa_absent',
              'bus_absent', 'host_audio_absent', 'shared_socket', 'private_audio', 'private_x11',
              'outside_tcp_blocked', 'outside_abstract_blocked', 'no_extra_fds', 'portal_blocked')
    if (not all(n[k] and i[k] for k in common) or not n['normal_socket'] or i['normal_socket'] or
            n['pid_ns'] != os.readlink('/proc/self/ns/pid') or n['pid_ns'] == i['pid_ns'] or
            n['net_ns'] == i['net_ns'] or not i['same_number_signal_self'] or guard_signals != '0' or
            not n['peer_signal'] or isolated_guard_signals != '1'):
        raise RuntimeError('singleton comparison boundary unconfirmed')
    for profile, first_side, second_side in zip(profiles, ('normal', 'isolated'), ('isolated', 'normal')):
        first = launch(first_side, profile)
        record = {'first': first_side, 'second': second_side, 'first_alive_after_second': None,
                  'first_exit_before_second': None, 'second_exit': None, 'second_outcome': 'unobserved', 'lock_unchanged': None,
                  'socket_unchanged': None, 'first_lock_matches_process': None,
                  'two_live_application_mains': None, 'method': 'unconfirmed'}
        results['directions'].append(record)
        deadline = time.monotonic() + 15
        first_id = lock = sock = None
        while time.monotonic() < deadline and first.poll() is None:
            first_id, lock, sock = main_process(first), lock_identity(profile), socket_identity(profile, first_side)
            if first_id and lock and sock: break
            time.sleep(.1)
        if not first_id or not lock or not sock or not alive(first_id):
            record['first_exit_before_second'] = first.poll()
            record['second_outcome'] = 'not-started-first-application-lock-or-socket-unconfirmed'
            break
        rows = Path('/proc/%d/status' % first_id[0]).read_text().splitlines()
        aliases = next(row.split()[1:] for row in rows if row.startswith('NSpid:'))
        expected = str(first_id[0]) if first_side == 'normal' else aliases[-1]
        record['first_lock_matches_process'] = lock[2].rsplit('-', 1)[-1] == expected
        if not record['first_lock_matches_process']:
            record['second_outcome'] = 'not-started-first-lock-owner-unconfirmed'
            break
        second = launch(second_side, profile)
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline and second.poll() is None and alive(first_id):
            time.sleep(.1)
        record['first_alive_after_second'] = alive(first_id)
        record['second_exit'] = second.poll()
        record['lock_unchanged'] = lock_identity(profile) == lock
        record['socket_unchanged'] = socket_identity(profile, first_side) == sock
        record['two_live_application_mains'] = bool(alive(first_id) and main_process(second))
        if not record['first_alive_after_second'] or not record['lock_unchanged']:
            record['method'] = 'unsafe-first-exited-or-lock-changed'
        elif record['second_exit'] is None:
            record['second_outcome'] = 'still-running-ownership-unconfirmed'
        else:
            log = second.fixture_log.read_text(encoding='utf-8', errors='replace')
            if ('Failed to create a ProcessSingleton' in log or
                    'profile appears to be in use by another' in log):
                record['second_outcome'] = 'explicit-singleton-refusal'
            else:
                record['second_outcome'] = 'exited-handoff-or-refusal-not-independently-confirmed'
        stop(second)
        stop(first)
        if record['method'].startswith('unsafe'): break
except BaseException as exc:
    results['error'] = type(exc).__name__ + ': ' + str(exc)
finally:
    errors = []
    for p in reversed(children):
        try: stop(p)
        except BaseException as exc: errors.append(type(exc).__name__ + ': ' + str(exc))
    if isolated_guard is not None:
        try:
            if isolated_guard.poll() is None:
                isolated_guard.stdin.write('\n\n'); isolated_guard.stdin.flush()
            isolated_guard.wait(timeout=5)
        except BaseException as exc: errors.append('isolated guard: ' + str(exc))
    if guard is not None:
        try:
            if guard.poll() is None:
                guard.stdin.write('\n\n'); guard.stdin.flush()
            guard.wait(timeout=3)
        except BaseException as exc: errors.append('guard: ' + str(exc))
    for server in listeners: server.close()
    for path, dev, ino in socket_paths:
        try:
            info = path.lstat()
            if not stat.S_ISSOCK(info.st_mode) or (info.st_dev, info.st_ino) != (dev, ino):
                raise RuntimeError('probe socket identity changed')
            path.unlink()
        except BaseException as exc: errors.append('socket: ' + str(exc))
    try:
        while os.waitpid(-1, os.WNOHANG)[0]:
            pass
    except ChildProcessError:
        pass
    remaining = [int(x) for x in os.listdir('/proc') if x.isdigit() and int(x) != 1]
    if remaining: errors.append('namespace processes remain: ' + repr(remaining))
    results['cleanup'] = {'errors': errors, 'returncodes': [p.poll() for p in children]}
    print(json.dumps(results), flush=True)
    if errors:
        # PID 1 must not exit and implicitly kill an unconfirmed owned child.
        while any(x.isdigit() and int(x) != 1 for x in os.listdir('/proc')):
            try:
                while os.waitpid(-1, os.WNOHANG)[0]: pass
            except ChildProcessError: pass
            time.sleep(1)
'''
    # Keep UNIX socket paths below Linux's sockaddr_un length limit.
    directory = work.parent / 's'
    directory.mkdir(mode=0o700)
    result = bounded_run(['unshare', '--user', '--map-current-user', '--mount', '--pid', '--fork',
                          '--mount-proc', '--net', 'python3', '-B', '-c', script,
                          str(directory), str(runtime), str(x_socket_dir), str(passwd), str(group),
                          str(decoy_address), str(decoy_port), abstract_name],
                         capture_output=True, text=True, timeout=100)
    try:
        observed = json.loads(result.stdout)
    except (ValueError, TypeError):
        raise RuntimeError('singleton observation unavailable: ' + result.stderr.strip()) from None
    application_state['fixture_binary_launch_attempted'] = observed.get('binary_launch_attempted')
    with (directory / 'result.json').open('x', encoding='utf-8') as output:
        json.dump(observed, output, indent=2)
        output.write('\n')
    print('singleton observation:', json.dumps(observed))
    if result.returncode or observed.get('error') or observed.get('cleanup', {}).get('errors'):
        raise RuntimeError('singleton fixture or cleanup unconfirmed: ' + str(observed.get('error')))
    if len(observed.get('directions', [])) != 2 and not any(
            row.get('method', '').startswith('unsafe') for row in observed.get('directions', [])):
        raise RuntimeError('singleton competition did not reach both directions')
    return observed


def check_rootless_desktop_network(root, bwrap, decoy_socket, env, private_command,
                                   node, props, create_source, linked_sources, wait_for,
                                   session_callback=None, application_state=None):
    """Check X11 and real outbound networking with only virtual Pulse sources.

    The namespace, X server, relay controls and audio clients belong to this
    check. This is not an application launcher or proof of Dots isolation.
    """
    if application_state is None:
        application_state = {'launch_attempted': False}
    private = Path('/home/user/_temp/DenwaMate/.sortie-env/dots-rootless-v2/runtime/usr')
    slirp = private / 'bin/slirp4netns'
    xvfb = private / 'bin/Xvfb'
    libdir = private / 'lib/x86_64-linux-gnu'
    if not all(path.exists() for path in (slirp, xvfb, libdir)):
        raise RuntimeError('private rootless desktop prerequisites missing')
    work = root / 'rootless-desktop'
    work.mkdir(mode=0o700)
    tmp = work / 'tmp'
    tmp.mkdir(mode=0o700)
    resolver = work / 'resolv.conf'
    with resolver.open('x', encoding='ascii') as output:
        output.write('nameserver 10.0.2.3\n')

    address_info = json.loads(bounded_run(['ip', '-j', '-4', 'address', 'show'],
                                             capture_output=True, text=True, timeout=5, check=True).stdout)
    host_addresses = sorted({a['local'] for link in address_info for a in link.get('addr_info', [])
                             if a.get('family') == 'inet' and
                             not ipaddress.ip_address(a['local']).is_loopback})
    if not host_addresses:
        raise RuntimeError('host IPv4 address unavailable for TCP control')

    class PulseRelay(socketserver.BaseRequestHandler):
        def handle(self):
            try:
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as peer:
                    peer.settimeout(3)
                    peer.connect(str(decoy_socket))
                    deadline = time.monotonic() + 6
                    while time.monotonic() < deadline:
                        ready, _, _ = select.select([self.request, peer], [], [], .2)
                        for src in ready:
                            data = src.recv(65536)
                            if not data:
                                return
                            (peer if src is self.request else self.request).sendall(data)
            except OSError:
                return

    servers, processes, applications = [], [], []
    namespace = network = display = window = None
    ready_read = ready_write = None
    cleanup_errors = []
    x_artifacts = {}
    observation = None

    def start_server(server):
        thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': .05}, daemon=True)
        try:
            thread.start()
        except BaseException:
            server.server_close()
            raise
        servers.append((server, thread))
        return server

    def stop(process):
        stop_owned(process, 5)

    # Network setup retains CAP_NET_ADMIN only in this supervising namespace;
    # the client gets a nested, non-privileged user namespace via bubblewrap.
    network_setup = '''\
import subprocess, sys
def run(*args):
    subprocess.run(args, check=True, stdout=subprocess.DEVNULL)
run('nft', 'add', 'table', 'inet', 'dots_fixture')
run('nft', 'add', 'chain', 'inet', 'dots_fixture', 'output',
    '{', 'type', 'filter', 'hook', 'output', 'priority', '0', ';', 'policy', 'accept', ';', '}')
for protocol in ('udp', 'tcp'):
    run('nft', 'add', 'rule', 'inet', 'dots_fixture', 'output', 'ip', 'daddr', '10.0.2.3',
        protocol, 'dport', '53', 'accept')
for address in list(sys.argv[1:]) + ['10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16',
                                      '169.254.0.0/16', '100.64.0.0/10']:
    run('nft', 'add', 'rule', 'inet', 'dots_fixture', 'output', 'ip', 'daddr', address, 'reject')
run('nft', 'add', 'rule', 'inet', 'dots_fixture', 'output', 'meta', 'nfproto', 'ipv6', 'reject')
print('ready', flush=True)
sys.stdin.readline()
'''
    try:
        tcp = start_server(socketserver.TCPServer((host_addresses[0], 0), PulseRelay))
        loopback = start_server(socketserver.TCPServer(('127.0.0.1', 0), PulseRelay))
        abstract_name = 'denwamate-fixture-pulse-' + str(os.getpid()) + '-' + str(time.time_ns())
        start_server(socketserver.UnixStreamServer('\0' + abstract_name, PulseRelay))
        tcp_server = 'tcp:' + host_addresses[0] + ':' + str(tcp.server_address[1])
        loopback_host = 'tcp:127.0.0.1:' + str(loopback.server_address[1])
        loopback_guest = 'tcp:10.0.2.2:' + str(loopback.server_address[1])
        for server in (tcp_server, loopback_host):
            control = bounded_run(['pactl', '--server=' + server, 'list', 'short', 'sources'],
                                     env=env, capture_output=True, text=True, timeout=5, check=True)
            if 'fixture_alternative' not in control.stdout:
                raise RuntimeError('outside Pulse TCP control did not expose forbidden virtual source')
        # libpulse's unix: syntax treats @ as a filesystem pathname rather than
        # a Linux abstract name. Probe the actual AF_UNIX transport instead.
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as control_socket:
            control_socket.settimeout(3)
            control_socket.connect('\0' + abstract_name)

        namespace = subprocess.Popen(['unshare', '--user', '--map-root-user', '--net',
                                      'python3', '-B', '-c', network_setup, *host_addresses],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                     text=True)
        if not select.select([namespace.stdout], [], [], 6)[0] or namespace.stdout.readline().strip() != 'ready':
            raise RuntimeError('private network filter did not become ready')
        ready_read, ready_write = os.pipe()
        network_env = dict(os.environ, LD_LIBRARY_PATH=str(libdir))
        network = subprocess.Popen([str(slirp), '--configure', '--disable-host-loopback',
                                    '--ready-fd=' + str(ready_write), str(namespace.pid), 'tap0'],
                                   env=network_env, pass_fds=(ready_write,), stdout=subprocess.DEVNULL,
                                   stderr=subprocess.PIPE, text=True)
        os.close(ready_write)
        ready_write = None
        if not select.select([ready_read], [], [], 10)[0] or not os.read(ready_read, 1):
            raise RuntimeError('rootless outbound network did not become ready')

        # Reuse the existing private audio mount, but give each child a fresh
        # PID namespace. Only the owned X11 socket directory is shared.
        args = list(bwrap[:-1])
        at = args.index('--tmpfs')
        if args[at - 2:at + 2] != ['--perms', '1777', '--tmpfs', '/tmp']:
            raise RuntimeError('unexpected private sandbox layout')
        args[at - 2:at + 2] = ['--bind', str(tmp), '/tmp']
        args += ['--share-net', '--uid', str(os.getuid()), '--gid', str(os.getgid()),
                 '--dir', '/opt', '--ro-bind', str(xvfb), '/opt/Xvfb',
                 '--ro-bind', '/etc/X11', '/etc/X11', '--ro-bind', '/etc/ssl', '/etc/ssl',
                 '--ro-bind', str(resolver), '/etc/resolv.conf', '--setenv', 'DISPLAY', ':109',
                 '--setenv', 'QT_QPA_PLATFORM', 'xcb', '--setenv', 'LC_ALL', 'C', '--']
        prefix = ['nsenter', '--user', '--net', '--target', str(namespace.pid),
                  '--preserve-credentials', '--', *args]

        def invoke(*args, check=True, timeout=8):
            return bounded_run([*prefix, *args], env=env, capture_output=True, text=True,
                                  check=check, timeout=timeout)

        def spawn(*args, pipe=False):
            process = sandbox_process([*prefix, *args], env=env,
                                       stdout=subprocess.PIPE if pipe else subprocess.DEVNULL,
                                       stderr=subprocess.PIPE if pipe else subprocess.DEVNULL, text=True)
            process.fixture_command = args[0]
            processes.append(process)
            return process

        display = spawn('/opt/Xvfb', ':109', '-screen', '0', '800x600x24', '-nolisten', 'tcp', '-ac')
        # Xvfb can bind its socket before it can answer the first client.
        # A timed-out probe is not a successful display and must not abort the
        # remaining bounded readiness window or leave the probe process alive.
        time.sleep(1)

        def display_ready():
            if display.poll() is not None:
                return False
            try:
                return invoke('xdpyinfo', '-display', ':109', check=False, timeout=3).returncode == 0
            except subprocess.TimeoutExpired:
                return False

        wait_for('private X11 display', display_ready, timeout=12)
        for path, expected in ((tmp / '.X109-lock', stat.S_ISREG),
                               (tmp / '.X11-unix' / 'X109', stat.S_ISSOCK)):
            info = path.lstat()
            if not expected(info.st_mode):
                raise RuntimeError('private X11 artifact identity unconfirmed')
            x_artifacts[path] = (info.st_dev, info.st_ino, expected)
        app = '''\
from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QApplication, QLabel
app = QApplication([])
window = QLabel('virtual audio boundary fixture')
window.show()
def ready():
    print('exposed' if window.windowHandle() and window.windowHandle().isExposed() else 'unexposed', flush=True)
QTimer.singleShot(1000, ready)
app.exec()
'''
        window = spawn('python3', '-B', '-c', app, pipe=True)
        if (not select.select([window.stdout], [], [], 8)[0] or
                window.stdout.readline().strip() != 'exposed' or window.poll() is not None):
            raise RuntimeError('private X11 window not exposed')

        listed = invoke('pactl', 'list', 'short', 'sources').stdout.strip().splitlines()
        if {line.split('\t')[1] for line in listed} != {'fixture_target', 'fixture_output.monitor'}:
            raise RuntimeError('rootless desktop private source inventory unconfirmed')
        sinks = invoke('pactl', 'list', 'short', 'sinks').stdout.strip().splitlines()
        if {line.split('\t')[1] for line in sinks} != {'fixture_output'}:
            raise RuntimeError('rootless desktop private output inventory unconfirmed')
        # The Pulse daemon runs outside the client's mount/network namespace.
        # A tunnel module could therefore reach the outside virtual server on
        # the client's behalf even when the client cannot open its socket.
        tunnel = invoke('pactl', 'load-module', 'module-tunnel-source',
                        'server=unix:' + str(decoy_socket), 'source=fixture_alternative',
                        'source_name=fixture_forbidden_tunnel', check=False)
        if tunnel.returncode == 0:
            module_id = tunnel.stdout.strip()
            try:
                time.sleep(.5)
                leaked = 'fixture_forbidden_tunnel' in invoke('pactl', 'list', 'short', 'sources').stdout
            finally:
                invoke('pactl', 'unload-module', module_id)
                wait_for('temporary tunnel removal', lambda: 'fixture_forbidden_tunnel' not in
                         invoke('pactl', 'list', 'short', 'sources').stdout)
            raise RuntimeError('private Pulse allowed outside tunnel module; source appeared=' + str(leaked))
        if tunnel.returncode != 1 or 'Access denied' not in tunnel.stderr:
            raise RuntimeError('private Pulse tunnel denial was not confirmed: ' + tunnel.stderr.strip())
        after_rejection = invoke('pactl', 'list', 'short', 'sources').stdout.strip().splitlines()
        if {line.split('\t')[1] for line in after_rejection} != {'fixture_target', 'fixture_output.monitor'}:
            raise RuntimeError('private source inventory changed after rejected tunnel')
        # Exercise the native factory path too. The deliberately impossible
        # ALSA card/device cannot denote a physical input. pw-cli can exit 0
        # after a remote factory error, so inspect the error and inventory.
        alsa = invoke('pw-cli', 'create-node', 'adapter',
                      '{ factory.name = api.alsa.pcm.source node.name = fixture_invalid_alsa '
                      'api.alsa.path = "hw:9999,9999" }', check=False)
        if "can't create node" not in alsa.stderr or node('fixture_invalid_alsa') is not None:
            raise RuntimeError('private native ALSA factory rejection unconfirmed')
        for server in (tcp_server, loopback_guest, 'unix:' + str(decoy_socket)):
            if invoke('pactl', '--server=' + server, 'list', 'short', 'sources', check=False).returncode == 0:
                raise RuntimeError('outside virtual Pulse source reachable from rootless desktop')
        abstract_probe = '''\
import socket, sys
s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
s.settimeout(3)
try:
    s.connect('\\0' + sys.argv[1])
except OSError:
    print('blocked')
else:
    print('connected')
finally:
    s.close()
'''
        if invoke('python3', '-B', '-c', abstract_probe, abstract_name).stdout.strip() != 'blocked':
            raise RuntimeError('outside abstract Pulse transport reachable from rootless desktop')
        checks = '''\
import json, os, socket, sys
fds = []
for name in os.listdir('/proc/self/fd'):
    if name.isdigit() and int(name) > 2:
        try: os.fstat(int(name)); fds.append(int(name))
        except OSError: pass
def blocked(path):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as peer:
        try: peer.connect(path); return False
        except OSError: return True
print(json.dumps({'alsa': os.path.exists('/dev/snd'), 'session_bus': bool(os.environ.get('DBUS_SESSION_BUS_ADDRESS')),
                  'host_bus_path': os.path.exists(sys.argv[1]), 'private_bus_path': os.path.exists('/runtime/bus'),
                  'native_sockets_blocked': all(blocked(path) for path in sys.argv[2:]), 'extra_fds': fds}))
'''
        runtime_dir = '/run/user/' + str(os.getuid())
        boundary = json.loads(invoke('python3', '-B', '-c', checks, runtime_dir + '/bus',
                                     str(decoy_socket.parent / 'pipewire-0'),
                                     runtime_dir + '/pipewire-0').stdout)
        if boundary != {'alsa': False, 'session_bus': False, 'host_bus_path': False,
                        'private_bus_path': False, 'native_sockets_blocked': True, 'extra_fds': []}:
            raise RuntimeError('ALSA, session bus or inherited descriptor boundary unconfirmed')
        portal = invoke('dbus-send', '--session', '--print-reply', '--dest=org.freedesktop.portal.Desktop',
                        '/org/freedesktop/portal/desktop', 'org.freedesktop.DBus.Peer.Ping', check=False)
        if portal.returncode == 0:
            raise RuntimeError('host portal session bus unexpectedly reachable')
        https = invoke('curl', '--noproxy', '*', '--silent', '--show-error', '--max-time', '8',
                       '--output', os.devnull, '--write-out', '%{http_code}', 'https://chatgpt.com/', timeout=10)
        if not re.fullmatch(r'[234][0-9][0-9]', https.stdout):
            raise RuntimeError('external DNS/HTTPS response unconfirmed')
        # A real external STUN binding response checks UDP in this same X11
        # and network namespace. It is not a Dots or WebRTC call.
        stun_probe = '''\
import os, socket
token = os.urandom(12)
address = socket.getaddrinfo('stun.cloudflare.com', 3478, socket.AF_INET, socket.SOCK_DGRAM)[0][4]
with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as peer:
    peer.settimeout(4)
    peer.sendto(b'\\x00\\x01\\x00\\x00\\x21\\x12\\xa4\\x42' + token, address)
    data, _ = peer.recvfrom(512)
if len(data) < 20 or data[:2] != b'\\x01\\x01' or data[4:8] != b'\\x21\\x12\\xa4\\x42' or data[8:20] != token:
    raise RuntimeError('STUN response mismatch')
print('stun-binding-response')
'''
        udp = invoke('python3', '-B', '-c', stun_probe, check=False, timeout=8)
        if udp.returncode != 0 or udp.stdout.strip() != 'stun-binding-response':
            raise RuntimeError('external UDP STUN response unconfirmed')
        if window.poll() is not None or display.poll() is not None:
            raise RuntimeError('X11 display closed during network check')

        first = spawn('parec', '--stream-name=fixture_dots_capture',
                      '--property=node.name=rootless_default_1', '--rate=8000', '--channels=1',
                      '--format=s16le', '--raw')
        wait_for('rootless default capture', lambda: node('rootless_default_1') and
                 linked_sources('rootless_default_1') == {'fixture_target'})
        # Bind the new private-server watch to the actual Pulse and PipeWire
        # representations in this virtual fixture. The client is owned parec,
        # not Dots; UI and gate callbacks remain simulated.
        from dots_isolated_launcher import (OwnedPrivateCaptureReader, PrivateCaptureWatch,
                                            owned_sandbox_client, private_capture_snapshot)
        from external_audio import ExternalAudio
        def pulse_json(kind):
            return json.loads(invoke('pactl', '--format=json', 'list', kind).stdout)
        pulse_sources, pulse_sinks = pulse_json('sources'), pulse_json('sinks')
        pulse_captures = pulse_json('source-outputs')
        if len(pulse_captures) != 1:
            raise RuntimeError('fixture Pulse capture inventory unavailable')
        fixture_pid = (pulse_captures[0].get('properties') or {}).get('application.process.id')
        # The installed parec is a symlink to pacat: Pulse reports the real
        # executable name even though /proc/<pid>/comm retains "parec".
        fixture_executable = str(Path('/usr/bin/parec').resolve())
        client = owned_sandbox_client(first.fixture_init, first.fixture_init_start,
                                      fixture_pid, fixture_executable)
        fixture_binary = Path(client['executable']).name
        source_identity = ExternalAudio._device_identity(next(row for row in pulse_sources
                                                               if row.get('name') == 'fixture_target'))
        sink_identity = ExternalAudio._device_identity(next(row for row in pulse_sinks
                                                             if row.get('name') == 'fixture_output'))
        reader = OwnedPrivateCaptureReader(invoke, private_command, source_identity, sink_identity,
                                           first.fixture_init, first.fixture_init_start,
                                           fixture_pid, fixture_executable)
        def live_snapshot():
            return reader.snapshot()
        snapshot = live_snapshot()
        private_order = []
        private_watch = PrivateCaptureWatch(
            lambda: private_order.append('caller-gated'), lambda: private_order.append('ai-gated'),
            lambda: private_order.append('dots-hangup'),
            lambda: node('rootless_default_1') is None and first.poll() is not None,
            lambda: private_order.append('owned-release'))
        if private_watch.errors or private_order != ['caller-gated', 'ai-gated']:
            raise RuntimeError('private watch did not start with both gates closed')
        # Let a fixture failure identify the rejected field, rather than hiding
        # the cause inside the watch's fail-closed callback path.
        try:
            if private_capture_snapshot(**snapshot) is None:
                raise RuntimeError('private fixture capture unexpectedly absent')
        except ValueError:
            p = pulse_captures[0].get('properties') or {}
            print('private fixture capture diagnostic:', json.dumps({
                'index': pulse_captures[0].get('index'), 'source': pulse_captures[0].get('source'),
                'expected_source': source_identity['index'], 'pid': p.get('application.process.id'),
                'binary': p.get('application.process.binary'), 'serial': p.get('object.serial'),
                'expected_pid': fixture_pid, 'expected_binary': fixture_binary}))
            raise
        if private_watch.observe_from(live_snapshot) is not True:
            raise RuntimeError('private watch did not confirm the actual fixture capture: ' + repr(private_watch.errors))
        target = node('fixture_target')
        serial = props(target)['object.serial']
        private_command('pw-cli', 'destroy', str(target['id']))
        wait_for('rootless source loss', lambda: node('fixture_target') is None and
                 node('rootless_default_1') is None and first.poll() is not None)
        if first.returncode == 0:
            raise RuntimeError('rootless capture reported success after source loss')
        if (private_watch.observe_from(live_snapshot) or
                private_order != ['caller-gated', 'ai-gated', 'caller-gated', 'ai-gated',
                                  'dots-hangup'] or
                private_watch.errors != ['capture-observation-invalid']):
            raise RuntimeError('private watch source-loss stop/hold sequence unconfirmed')
        # Feed this same private source-loss observation into the existing
        # desktop watch and cancellation path. The app/UI and gate objects are
        # simulated; the source and vanished capture above are real virtual
        # PipeWire objects, never Dots or a physical input.
        from types import SimpleNamespace
        from unittest.mock import Mock, patch
        import api_setup
        import desktop_dots_trial as desktop_trial
        order = []
        setup = object.__new__(api_setup.TrialSetup)
        setup.lock, setup.phase, setup.stop_event = threading.RLock(), 'running', threading.Event()
        setup.current = SimpleNamespace(
            cancel=threading.Event(),
            local_caller=SimpleNamespace(gate_external=lambda: order.append('caller-gated')),
            resources={'ai': SimpleNamespace(gate=lambda: order.append('ai-gated'))})
        watch = object.__new__(desktop_trial.Trial)
        watch.args = SimpleNamespace(pid=42, start_ticks=123)
        watch.called, watch.dots_hangup_attempted, watch.expected_attempts = True, False, 8
        watch.result = {'events': []}
        def verify_fixture_devices(*_):
            if node('fixture_target') is None:
                raise RuntimeError('virtual source disappeared')
        watch.verify_devices = verify_fixture_devices
        watch.sample_streams = Mock(return_value={'captures': [], 'target_process': None})
        watch.camera = Mock(return_value=object())
        watch.click = Mock(side_effect=lambda *_: order.append('dots-hangup'))
        watch.stop_meters = Mock(side_effect=lambda: order.append('meters-stopped'))
        def fixture_action(action, _settings=None):
            if action == 'cancel':
                setup.cancel('fixture')
            order.append(action)
            return {'phase': 'stopping'}
        watch.action = fixture_action
        with patch.object(desktop_trial, 'hangup_visible', return_value=True), \
             patch.object(desktop_trial, 'chatgpt_recorders', return_value=[]):
            if watch.monitor_safety_route({}, (), {}, {}, {}):
                raise RuntimeError('source loss did not stop the desktop watch')
        if node('rootless_default_1') is not None or first.poll() is None:
            raise RuntimeError('virtual capture disappearance unconfirmed before release')
        order.append('capture-absent')
        watch.release_audio_when_safe({})
        if (order != ['caller-gated', 'ai-gated', 'cancel', 'dots-hangup', 'meters-stopped',
                      'capture-absent', 'audio-release'] or
                watch.result.get('early_stop') != 'audio-identity-or-isolation-changed'):
            raise RuntimeError('source-loss gate/hangup/release ordering unconfirmed')
        missing = spawn('parec', '--stream-name=fixture_dots_capture',
                        '--property=node.name=rootless_default_missing', '--rate=8000', '--channels=1',
                        '--format=s16le', '--raw')
        wait_for('rootless missing-default request', lambda: missing.poll() is not None or node('rootless_default_missing'))
        time.sleep(.5)
        if linked_sources('rootless_default_missing'):
            raise RuntimeError('rootless missing-default request unexpectedly linked')
        stop(missing)
        wait_for('rootless missing capture removal', lambda: node('rootless_default_missing') is None)
        wait_for('rootless missing-source default', lambda: invoke('pactl', 'get-default-source',
                 check=False).stdout.strip() == 'fixture_output.monitor')
        # Negative control: a Pulse client that does not receive the named
        # fixture rule can reacquire the private output monitor as its default.
        # This is not a host source, but a real caller could hear its own output.
        unguarded = spawn('parec', '--stream-name=fixture_unrestricted',
                          '--property=node.name=rootless_unguarded_missing', '--rate=8000', '--channels=1',
                          '--format=s16le', '--raw')
        wait_for('rootless unguarded monitor fallback', lambda: node('rootless_unguarded_missing') and
                 linked_sources('rootless_unguarded_missing') == {'fixture_output'})
        stop(unguarded)
        wait_for('rootless unguarded capture removal', lambda: node('rootless_unguarded_missing') is None)
        replacement = create_source()
        if props(replacement)['object.serial'] == serial:
            raise RuntimeError('rootless replacement source serial unchanged')
        replacement_default = invoke('pactl', 'get-default-source', check=False).stdout.strip()
        if replacement_default not in {'fixture_target', 'fixture_output.monitor'}:
            raise RuntimeError('rootless replacement default is not an owned virtual source')
        # The named rule is not a property of all Pulse clients. Check the
        # actual link again after recreation, when the server may still have
        # its output monitor selected as the default input.
        unguarded_after = spawn('parec', '--stream-name=fixture_unrestricted',
                                '--property=node.name=rootless_unguarded_recreated', '--rate=8000',
                                '--channels=1', '--format=s16le', '--raw')
        expected_default_node = ('fixture_target' if replacement_default == 'fixture_target'
                                 else 'fixture_output')
        wait_for('rootless unguarded recreated default', lambda: node('rootless_unguarded_recreated') and
                 linked_sources('rootless_unguarded_recreated') == {expected_default_node})
        if unguarded_after.poll() is not None:
            raise RuntimeError('rootless unguarded recreated capture exited unexpectedly')
        unguarded_after_links = sorted(linked_sources('rootless_unguarded_recreated'))
        stop(unguarded_after)
        wait_for('rootless unguarded recreated capture removal',
                 lambda: node('rootless_unguarded_recreated') is None)

        # Even a stream with the named fixture rule can explicitly select the
        # sink monitor. This negative control is not a real Dots capture.
        monitor = spawn('parec', '--device=fixture_output.monitor', '--stream-name=fixture_dots_capture',
                        '--property=node.name=rootless_guarded_explicit_monitor', '--rate=8000',
                        '--channels=1', '--format=s16le', '--raw')
        wait_for('rootless guarded explicit monitor', lambda: node('rootless_guarded_explicit_monitor') and
                 linked_sources('rootless_guarded_explicit_monitor') == {'fixture_output'})
        monitor_node = node('rootless_guarded_explicit_monitor')
        monitor_props = props(monitor_node) if monitor_node else {}
        restrictions = ('node.dont-fallback', 'node.dont-reconnect', 'node.dont-move')
        if monitor.poll() is not None or any(monitor_props.get(key) is not True for key in restrictions):
            raise RuntimeError('rootless explicit monitor negative control unconfirmed')
        monitor_links = sorted(linked_sources('rootless_guarded_explicit_monitor'))
        monitor_restrictions = {key: monitor_props[key] for key in restrictions}
        stop(monitor)
        wait_for('rootless explicit monitor capture removal',
                 lambda: node('rootless_guarded_explicit_monitor') is None)

        second = spawn('parec', '--device=fixture_alternative', '--stream-name=fixture_dots_capture',
                       '--property=node.name=rootless_explicit_forbidden', '--rate=8000', '--channels=1',
                       '--format=s16le', '--raw')
        wait_for('rootless explicit request', lambda: second.poll() is not None or node('rootless_explicit_forbidden'))
        time.sleep(.5)
        actual = linked_sources('rootless_explicit_forbidden')
        if actual - {'fixture_target', 'fixture_output'} or second.poll() == 0:
            raise RuntimeError('rootless explicit forbidden source reached or reported success')
        stop(second)
        wait_for('rootless explicit capture removal', lambda: node('rootless_explicit_forbidden') is None)
        third = spawn('parec', '--stream-name=fixture_dots_capture',
                      '--property=node.name=rootless_default_2', '--rate=8000', '--channels=1',
                      '--format=s16le', '--raw')
        wait_for('rootless recreated capture', lambda: node('rootless_default_2') and
                 linked_sources('rootless_default_2') == {'fixture_target'})
        if window.poll() is not None or display.poll() is not None:
            raise RuntimeError('X11 display closed during audio check')
        stop(third)
        wait_for('rootless recreated capture removal', lambda: node('rootless_default_2') is None)
        # Xvfb has no window manager. Exercise the same direct WM_DELETE_WINDOW
        # request needed by an isolated real app against the already-owned Qt
        # window, after the networking/audio checks no longer need it.
        from dots_isolated_launcher import (find_private_window, request_private_window_close,
                                            sandbox_main_identity)
        children = Path(f'/proc/{window.fixture_init}/task/{window.fixture_init}/children').read_text().split()
        if len(children) != 1:
            raise RuntimeError('private window process identity unavailable')
        qt_host_pid = int(children[0])
        qt_executable = os.readlink(f'/proc/{qt_host_pid}/exe')
        qt_identity = sandbox_main_identity(window, qt_executable)
        qt_pid = qt_identity['namespace_pid']
        def verify_qt():
            return sandbox_main_identity(window, qt_executable) == qt_identity
        request_private_window_close(invoke, find_private_window(invoke, qt_pid), qt_pid, verify_qt)
        wait_for('private Qt normal close', lambda: window.poll() is not None)
        singleton = check_singleton_competition(work, root / 'runtime', tmp / '.X11-unix',
                                                root / 'config' / 'passwd', root / 'config' / 'group',
                                                application_state, host_addresses[0], tcp.server_address[1],
                                                abstract_name)
        if session_callback is not None:
            # An application is deliberately NOT appended to fixture processes:
            # stop_owned() is appropriate for owned test clients, not Dots.
            # The callback must normally close it and confirm its full exit.
            from dots_isolated_launcher import OLD_PID, PROFILE
            from external_audio import ExternalAudio
            invoke('pactl', 'set-default-source', 'fixture_target')
            if invoke('pactl', 'get-default-source').stdout.strip() != 'fixture_target':
                raise RuntimeError('private default source unconfirmed before application')
            sources = json.loads(invoke('pactl', '--format=json', 'list', 'sources').stdout)
            sinks = json.loads(invoke('pactl', '--format=json', 'list', 'sinks').stdout)
            captures = json.loads(invoke('pactl', '--format=json', 'list', 'source-outputs').stdout)
            source_rows = [s for s in sources if s.get('name') == 'fixture_target']
            sink_rows = [s for s in sinks if s.get('name') == 'fixture_output']
            if len(source_rows) != 1 or len(sink_rows) != 1 or captures:
                raise RuntimeError('private devices or capture absence unconfirmed')
            identities = (ExternalAudio._device_identity(source_rows[0]),
                          ExternalAudio._device_identity(sink_rows[0]))

            def start_application(prelaunch):
                """Refuse launch until exclusive same-profile ownership is established."""
                if applications:
                    raise RuntimeError('application already started')
                info = PROFILE.lstat()
                if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or
                        os.path.lexists(PROFILE / 'SingletonLock') or Path('/proc/' + str(OLD_PID)).exists()):
                    raise RuntimeError('old application or profile lock not released')
                # The old PID and lock can reappear between this sample and an
                # isolated Chromium launch. The private network cannot rely on
                # the host's SingletonSocket to arbitrate that race. Until an
                # actual supervisor proves exclusive ownership and recovery,
                # a caller-provided boolean is not sufficient to arm launch.
                raise RuntimeError('real application launch not armed: singleton ownership unconfirmed')

            try:
                session_callback({'invoke': invoke, 'private_command': private_command,
                                  'source_identity': identities[0], 'sink_identity': identities[1],
                                  'start_application': start_application, 'display': ':109'})
            finally:
                # An unknown or still-running real application keeps its entire
                # private display/network/audio environment alive; never send it
                # a signal through the fixture's stop_owned cleanup.
                hold_unconfirmed_applications(applications, invoke, private_command, props)
        after = json.loads(bounded_run(['ip', '-j', '-4', 'address', 'show'],
                                          capture_output=True, text=True, timeout=5, check=True).stdout)
        current_addresses = sorted({a['local'] for link in after for a in link.get('addr_info', [])
                                    if a.get('family') == 'inet' and
                                    not ipaddress.ip_address(a['local']).is_loopback})
        if current_addresses != host_addresses:
            raise RuntimeError('host IPv4 addresses changed during rootless check')
        observation = ('X11 window, chatgpt.com DNS/HTTPS and external UDP STUN available; outside virtual Pulse '
                       'filesystem, abstract, host-address and host-loopback TCP blocked; native sockets, ALSA, '
                       'session bus, portal ping and extra inherited fds blocked/absent; Pulse tunnel loading '
                       'rejected (' + tunnel.stderr.strip() + '), invalid native ALSA factory request rejected; '
                       'source loss, guarded and unguarded default reacquisition (the latter reached the owned '
                       'output monitor), explicit alternative and recreation checked; after replacement an '
                       'unguarded default capture and a guarded explicit monitor capture were checked; '
                       'server default after replacement: ' + replacement_default)
    finally:
        if HELD_COMMANDS or HELD_PROCESSES:
            cleanup_errors.append('command_exit_unconfirmed')
        for process in reversed(processes):
            if HELD_COMMANDS or HELD_PROCESSES:
                cleanup_errors.append('client_held_after_cleanup_error')
                continue
            try:
                stop(process)
                if process.stdout:
                    process.stdout.close()
                if process.stderr:
                    process.stderr.close()
            except Exception as exc:
                cleanup_errors.append('client_' + type(exc).__name__)
        for path in (tmp / '.X109-lock', tmp / '.X11-unix' / 'X109'):
            if HELD_COMMANDS or HELD_PROCESSES:
                cleanup_errors.append('x_artifact_held')
                continue
            try:
                info = path.lstat()
            except FileNotFoundError:
                continue
            if path not in x_artifacts:
                cleanup_errors.append('x_artifact_owner_unconfirmed')
                continue
            dev, ino, expected = x_artifacts[path]
            if (info.st_dev, info.st_ino) != (dev, ino) or not expected(info.st_mode):
                cleanup_errors.append('x_artifact_identity_changed')
                continue
            try:
                path.unlink()
            except OSError as exc:
                cleanup_errors.append('x_artifact_' + type(exc).__name__)
        try:
            if HELD_COMMANDS or HELD_PROCESSES:
                cleanup_errors.append('network_held')
            else:
                if network is not None and network.poll() is not None:
                    cleanup_errors.append('network_exited_before_cleanup')
                stop(network)
        except Exception as exc:
            cleanup_errors.append('network_' + type(exc).__name__)
        if namespace is not None:
            try:
                if HELD_COMMANDS or HELD_PROCESSES:
                    cleanup_errors.append('namespace_held')
                else:
                    if namespace.poll() is None:
                        namespace.stdin.write('\n')
                        namespace.stdin.flush()
                    namespace.wait(5)
                    if namespace.returncode != 0:
                        cleanup_errors.append('namespace_exit_' + str(namespace.returncode))
            except Exception as exc:
                if namespace.poll() is None:
                    hold(namespace)
                cleanup_errors.append('namespace_' + type(exc).__name__)
        for fd in (ready_read, ready_write):
            if fd is not None:
                os.close(fd)
        for server, thread in reversed(servers):
            if HELD_COMMANDS or HELD_PROCESSES:
                cleanup_errors.append('relay_held')
                continue
            try:
                server.shutdown()
                server.server_close()
                thread.join(7)
                if thread.is_alive():
                    cleanup_errors.append('relay_thread_alive')
            except Exception as exc:
                cleanup_errors.append('relay_' + type(exc).__name__)
        if cleanup_errors:
            raise RuntimeError('rootless desktop cleanup unconfirmed: ' + ', '.join(cleanup_errors) +
                               '; held pids=' + repr([p.pid for p in HELD_COMMANDS + HELD_PROCESSES]))
    return {'summary': observation, 'singleton_competition': singleton,
            'source_loss_stop': ('private virtual source and capture disappeared; desktop watch requested '
                                 'simulated caller/AI gates, Dots hangup and owned release in order'),
            'private_capture_watch': ('simulated gates closed before owned fixture capture matched Pulse and '
                                      'PipeWire identities/link; source loss led to simulated gates and hangup; '
                                      'release held after identity loss despite capture absence'),
            'fallback_checks': {'default_after_recreation': replacement_default,
                                'unguarded_default_link_nodes': unguarded_after_links,
                                'guarded_explicit_monitor_link_nodes': monitor_links,
                                'guarded_explicit_monitor_restrictions': monitor_restrictions,
                                'guarded_explicit_other_link_nodes': sorted(actual)},
            'host_address_scope': 'start/end IPv4 snapshots only; intermediate changes are not prevented',
            'owned_client_returncodes': [{'command': p.fixture_command, 'returncode': p.returncode}
                                         for p in processes],
            'network_returncode': network.returncode, 'namespace_returncode': namespace.returncode,
            'x11_artifacts_reconciled': True, 'relay_threads_reaped': True}


def check_routes():
    # Validate prerequisites before creating any owned audio modules.
    from check_foolproof_ui import require_firefox_fixture
    require_firefox_fixture()
    prefix = "dm_poc_" + str(os.getpid()) + "_" + str(time.time_ns())
    names = {key: prefix + "_" + key for key in ("caller", "return", "mic")}
    modules, processes, threads, removed = [], [], [], []
    attempted, uncertain, cleanup_errors = [], [], []
    module_specs = {}
    baseline_modules = baseline_items = None
    stop = threading.Event()
    before, measurements = None, {}

    def query(*args):
        result = bounded_run(["pactl", "--format=json", *args], capture_output=True,
                                text=True, timeout=5, check=True)
        return json.loads(result.stdout)

    def defaults():
        value = query("info")
        return value["default_sink_name"], value["default_source_name"]

    def load(*args):
        # The server may create a module before pactl's reply is lost.
        attempted.append(args)
        try:
            result = bounded_run(["pactl", "load-module", *args], capture_output=True,
                                    text=True, timeout=5)
            if result.returncode or not result.stdout.strip().isdigit():
                raise RuntimeError("owned module creation failed")
        except BaseException:
            uncertain.append(args)
            raise
        module = result.stdout.strip()
        modules.append(module)
        module_specs[module] = args

    def inventory():
        items = query("list", "modules")
        if not isinstance(items, list):
            raise RuntimeError("module inventory unavailable")
        # pactl 17's JSON module records omit the numeric index. Its short
        # listing includes that ID and the complete (possibly multiline)
        # argument. Parse that native representation rather than guessing IDs
        # from JSON ordering or matching a name substring.
        if items and all(isinstance(item, dict) and "index" not in item for item in items):
            result = bounded_run(["pactl", "list", "short", "modules"], capture_output=True,
                                    text=True, timeout=5, check=True)
            text = result.stdout
            headers = list(re.finditer(r"(?m)^(\d+)\t([^\t\n]+)\t", text))
            if not headers or headers[0].start() != 0:
                raise RuntimeError("module inventory unavailable")
            parsed = []
            for index, header in enumerate(headers):
                end = headers[index + 1].start() if index + 1 < len(headers) else len(text)
                row = text[header.end():end]
                if not row.endswith("\n"):
                    raise RuntimeError("module inventory unavailable")
                argument, separator, usage = row[:-1].rpartition("\t")
                if not separator or "\n" in usage:
                    raise RuntimeError("module inventory unavailable")
                parsed.append({"index": int(header.group(1)), "name": header.group(2), "argument": argument})
            items = parsed
        seen = set()
        for item in items:
            if (not isinstance(item, dict) or type(item.get("index")) is not int or
                    item["index"] < 0 or not isinstance(item.get("name"), str) or
                    not isinstance(item.get("argument") or "", str) or item["index"] in seen):
                raise RuntimeError("module inventory unavailable")
            seen.add(item["index"])
        return items

    def owned(items):
        # Never recover by a name substring, type alone, or a pre-existing ID.
        return [(str(item["index"]), spec) for item in items for spec in attempted
                if str(item["index"]) not in baseline_modules and item["name"] == spec[0] and
                tuple(shlex.split(item.get("argument") or "")) == spec[1:]]

    def cleanup(label, operation):
        try:
            return True, operation()
        except Exception:
            cleanup_errors.append(label)
            return False, None

    def launch(*args, **kwargs):
        process = subprocess.Popen(args, stderr=subprocess.DEVNULL, **kwargs)
        process.fixture_managed_adapter = any(str(arg).endswith('/external_pcm_bridge.py') for arg in args)
        processes.append(process)
        return process

    try:
        before = defaults()
        existing = {item["name"] for kind in ("sinks", "sources") for item in query("list", kind)}
        if existing.intersection(names.values()) or names["caller"] + ".monitor" in existing:
            raise RuntimeError("dedicated device name collision")
        baseline_items = {str(item["index"]): (item["name"], item.get("argument") or "") for item in inventory()}
        baseline_modules = set(baseline_items)
        load("module-null-sink", "sink_name=" + names["caller"])
        if defaults() != before:
            raise RuntimeError("default device changed automatically; stopping owned setup")
        # Run the public UI fixture before creating this check's separate
        # remap-source. Its anonymous monitor capture is foreign to the UI
        # fixture and correctly prevents that fixture's desktop cleanup.
        from check_foolproof_ui import exercise_pipewire_dots
        try:
            exercise_pipewire_dots(names["caller"])
        except BaseException:
            cleanup_errors.append("ui.fixture_cleanup_unconfirmed")
            raise
        load("module-null-sink", "sink_name=" + names["return"])
        load("module-remap-source", "master=" + names["return"] + ".monitor", "source_name=" + names["mic"])
        if defaults() != before:
            raise RuntimeError("default device changed automatically; stopping owned setup")
        common = ("--rate=8000", "--channels=1", "--format=s16le", "--raw",
                  "--latency-msec=20", "--process-time-msec=20")
        readers = {key: launch("parec", "--record", "--device=" + device, *common, stdout=subprocess.PIPE)
                   for key, device in {"caller": names["caller"] + ".monitor", "return": names["mic"]}.items()}
        for process in readers.values():
            os.set_blocking(process.stdout.fileno(), False)
        # Reuse the public non-billing runner and its synthetic connector. The
        # fixture exercises the real adapter, not just two local tone paths.
        from check_incoming import IncomingAcceptanceTests
        test = IncomingAcceptanceTests("test_external_pcm_public_runner_roundtrip_and_lifecycle")
        try:
            measurements.update(test.pipewire_external_public_checks(names, launch, readers, threads, stop, common))
        except BaseException:
            cleanup_errors.append("public_pcm_fixture_unconfirmed")
            raise
        # Simulate a restarted server finding only this fixture's durable
        # preparation journal. It can reuse the exact unused preparation,
        # without reconnecting or starting AI, then release it explicitly.
        from external_audio import ExternalAudio
        from pathlib import Path
        import check_poc as lab
        recovery_path = lab.PRIVATE / "runs" / (prefix + "_restart.json")
        prior = ExternalAudio(recovery_path)
        prior.prepare()
        prior._drop_desktop_lease()  # Simulate the former process's OS lease release.
        recovered = ExternalAudio(recovery_path)
        recovered.recover()
        if recovered.phase != "prepared" or recovered.adapter is not None or not recovery_path.exists():
            raise RuntimeError("restart ownership reconciliation unconfirmed")
        recovered.release()
        if recovered.phase != "idle" or recovery_path.exists():
            raise RuntimeError("adopted preparation release unconfirmed")
        measurements["managed_restart"] = "owned preparation reused and released; no adapter started"
    finally:
        stop.set()
        for process in processes:
            ok, state = cleanup("process.poll", process.poll)
            if ok and state is None:
                if process.fixture_managed_adapter:
                    cleanup_errors.append("adapter.held_after_unconfirmed_exit")
                else:
                    cleanup("process.terminate", process.terminate)
        for process in processes:
            try:
                process.wait(2)
            except Exception:
                cleanup_errors.append("process.wait_unconfirmed_pid_" + str(process.pid))
        for thread in threads:
            cleanup("thread.join", lambda: thread.join(2))
        alive = False
        for thread in threads:
            ok, running = cleanup("thread.state", thread.is_alive)
            alive = alive or not ok or running
        # A buffered writer's close can block on a still-running send thread.
        for process in processes:
            for stream in (process.stdin, process.stdout):
                if stream is not None:
                    if process.poll() is None or (alive and stream is process.stdin):
                        cleanup_errors.append("stream.busy")
                    else:
                        cleanup("stream.close", stream.close)
        inventory_confirmed = not attempted
        recovered_specs = {}
        if attempted and not HELD_COMMANDS:
            ok, recovered = cleanup("module.inventory", lambda: owned(inventory()))
            if ok:
                inventory_confirmed = True
                for module, spec in recovered:
                    recovered_specs[module] = spec
                    if module not in modules:
                        modules.append(module)
                        module_specs[module] = spec
                if any(spec not in {entry[1] for entry in recovered} for spec in uncertain):
                    cleanup_errors.append("module.creation_unconfirmed")
        if HELD_COMMANDS or HELD_PROCESSES:
            cleanup_errors.append("command_exit_unconfirmed")
        for module in reversed(modules):
            if cleanup_errors or alive:
                cleanup_errors.append("module.held_after_cleanup_error")
                removed.append(False)
                continue
            # Even a returned ID may have been removed and reused since load.
            # Without the current full match, do not unload an unknown module.
            ok, current = cleanup("module.before_unload", lambda: owned(inventory()))
            if (not ok or recovered_specs.get(module) != module_specs[module] or
                    (module, module_specs[module]) not in current):
                cleanup_errors.append("module.ownership_unconfirmed")
                removed.append(False)
                continue
            ok, result = cleanup("module.unload", lambda: bounded_run(
                ["pactl", "unload-module", module], capture_output=True, timeout=5))
            removed.append(ok and result.returncode == 0)
        nonowned_unchanged = None
        if attempted:
            ok, final_inventory = cleanup("module.final_inventory", inventory)
            inventory_confirmed = inventory_confirmed and ok
            if ok:
                owned_ok, remaining = cleanup("module.final_match", lambda: owned(final_inventory))
                inventory_confirmed = inventory_confirmed and owned_ok
                if owned_ok and remaining:
                    cleanup_errors.append("module.remaining")
                final_items = {str(item["index"]): (item["name"], item.get("argument") or "") for item in final_inventory}
                nonowned_unchanged = all(final_items.get(key) == value for key, value in baseline_items.items())
                if not nonowned_unchanged:
                    cleanup_errors.append("module.nonowned_changed")
        ok, after = cleanup("defaults.query", defaults)
        unchanged = ok and before is not None and after == before
        restored = (all(removed) and inventory_confirmed and unchanged and not alive and not cleanup_errors)
        print(json.dumps({"measurements": measurements, "owned_modules_created": len(modules),
                          "owned_modules_removed": sum(removed), "defaults_unchanged": unchanged,
                          "nonowned_modules_unchanged": nonowned_unchanged,
                          "module_creation_attempts": len(attempted), "module_inventory_confirmed": inventory_confirmed,
                          "owned_processes": [{"pid": p.pid, "returncode": p.returncode} for p in processes],
                          "held_command_pids": [p.pid for p in HELD_COMMANDS],
                          "held_processes": [{"pid": p.pid, "namespace_init": getattr(p, "fixture_init", None),
                                              "returncode": p.returncode} for p in HELD_PROCESSES],
                          "cleanup_errors": cleanup_errors, "restoration_confirmed": restored,
                          "physical_microphone": False, "real_dots": False, "real_api": False}))
        if not restored:
            raise RuntimeError("owned route restoration unconfirmed")
    print("PASS: public external PCM binding with real isolated PipeWire paths and restoration; not a Dots conversation.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true", help="create and remove dedicated virtual devices")
    parser.add_argument("--check-link-policy", action="store_true",
                        help="exercise stream linking on an isolated hardware-free PipeWire core")
    args = parser.parse_args()
    if args.execute and args.check_link_policy:
        parser.error("choose either --execute or --check-link-policy")
    if args.check_link_policy:
        started = time.monotonic()
        check_link_policy()
        print(f"ELAPSED: {time.monotonic() - started:.3f}s")
        return 0
    if not args.execute:
        print("dry-run: no audio devices opened or changed; --execute requires authorized dedicated-device operations")
        return 0
    started = time.monotonic()
    check_routes()
    print(f"ELAPSED: {time.monotonic() - started:.3f}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
