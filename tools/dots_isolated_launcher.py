#!/usr/bin/env python3
"""Fail-closed preparation for one non-call Dots isolation attempt.

The real application session/restore supervisor is not implemented yet.  In
particular, the virtual fixture in check_pipewire_routes is not such a
supervisor.  --execute records a blocked preflight rather than closing the
user's application or treating that fixture as isolation of the real app.
"""
import argparse
import ctypes as C
import ctypes.util
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import tempfile
import select
import time

import desktop_dots
from external_audio import ExternalAudio


OLD_WINDOW = 0x100000d
OLD_PID = 2705517
OLD_START = 18801945
PROFILE = Path('/home/user/.config/Codex')
PREFLIGHT_IMAGE = Path('/home/user/_temp/DenwaMate/runs/dots-noncall-isolation-preflight-spectacle-20261113.png')
REGRESSION_CACHE = Path('/home/user/_temp/DenwaMate/cache/dots-isolation-regressions')
UNIMPLEMENTED_BLOCKERS = (
    'real-app-private-session-supervisor-not-implemented',
    'private-capture-watch-not-bound-to-real-app-or-gates',
    'normal-exit-and-restore-supervisor-not-implemented',
)
_normal_restore_process = None


def stamp():
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds')


def _serial(value):
    if isinstance(value, bool) or not isinstance(value, (str, int)) or not str(value).isdigit():
        raise ValueError('serial unavailable')
    return str(value)


def private_capture_snapshot(sources, sinks, captures, objects, source_identity, sink_identity,
                             allowed_pids, allowed_binary='ChatGPT'):
    """Classify a *private* Pulse/PipeWire snapshot, without recording audio.

    Inputs use pactl JSON and pw-dump representations, not the host Trial's
    physical-device assumptions.  This predicate does not establish the
    namespace boundary, process ancestry, or trustworthiness of the server;
    those must be established by the future real-session supervisor.  PID
    values must already be authenticated in the client's PID namespace.
    """
    if not all(isinstance(x, list) for x in (sources, sinks, captures, objects)):
        raise ValueError('incomplete inventory')
    if not isinstance(allowed_pids, set) or not allowed_pids or any(
            not isinstance(pid, str) or not pid.isdigit() for pid in allowed_pids):
        raise ValueError('process identity unavailable')
    if not isinstance(allowed_binary, str) or not allowed_binary:
        raise ValueError('process binary unavailable')
    for rows, expected in ((sources, source_identity), (sinks, sink_identity)):
        found = [x for x in rows if isinstance(x, dict) and x.get('name') == expected.get('name')]
        if len(found) != 1 or ExternalAudio._device_identity(found[0]) != expected:
            raise ValueError('device identity changed')
    if any(not isinstance(obj, dict) for obj in objects):
        raise ValueError('invalid PipeWire inventory')
    if any(obj.get('type') == 'PipeWire:Interface:Device' for obj in objects):
        raise ValueError('private core exposes a device')
    nodes = [obj for obj in objects if obj.get('type') == 'PipeWire:Interface:Node']
    def props(node):
        info = node.get('info')
        if not isinstance(info, dict) or not isinstance(info.get('props'), dict):
            raise ValueError('node properties unavailable')
        return info['props']
    def virtual_node(identity, media_class):
        found = [obj for obj in nodes if props(obj).get('node.name') == identity['name']]
        if len(found) != 1:
            raise ValueError('virtual node unavailable')
        node = found[0]
        p = props(node)
        if (p.get('factory.name') != 'support.null-audio-sink' or p.get('media.class') != media_class or
                _serial(p.get('object.serial')) != identity['serial'] or type(node.get('id')) is not int):
            raise ValueError('virtual node identity changed')
        return node
    source = virtual_node(source_identity, 'Audio/Source/Virtual')
    virtual_node(sink_identity, 'Audio/Sink')
    for node in nodes:
        p = props(node)
        if str(p.get('media.class', '')).startswith('Audio/Source') and node is not source:
            raise ValueError('unexpected private source')
    names = [row.get('name') for row in sources if isinstance(row, dict)]
    if (len(names) != len(sources) or len(names) != 2 or
            set(names) != {source_identity['name'], sink_identity['name'] + '.monitor'} or
            len(sinks) != 1):
        raise ValueError('private Pulse device inventory changed')
    input_nodes = [node for node in nodes if props(node).get('media.class') == 'Stream/Input/Audio']
    if len(captures) > 1:
        raise ValueError('multiple capture streams')
    if not captures:
        if input_nodes:
            raise ValueError('unidentified native capture')
        return None
    capture = captures[0]
    if not isinstance(capture, dict) or not isinstance(capture.get('properties'), dict):
        raise ValueError('capture identity unavailable')
    p = capture['properties']
    pid, serial = p.get('application.process.id'), _serial(p.get('object.serial'))
    if (type(capture.get('index')) is not int or capture['index'] < 0 or
            type(capture.get('source')) is not int or capture['source'] != source_identity['index'] or
            capture.get('corked') is not False or capture.get('mute') is not False or
            p.get('application.process.binary') != allowed_binary or pid not in allowed_pids):
        raise ValueError('capture source, state or owner changed')
    matches = [node for node in nodes if _serial(props(node).get('object.serial')) == serial]
    if len(matches) != 1 or input_nodes != matches:
        raise ValueError('capture node identity unavailable')
    capture_node = matches[0]
    if type(capture_node.get('id')) is not int:
        raise ValueError('capture node ID unavailable')
    links = [obj for obj in objects if obj.get('type') == 'PipeWire:Interface:Link']
    linked = set()
    for link in links:
        info = link.get('info')
        if not isinstance(info, dict) or type(info.get('input-node-id')) is not int or type(info.get('output-node-id')) is not int:
            raise ValueError('link identity unavailable')
        if info['input-node-id'] == capture_node['id']:
            linked.add(info['output-node-id'])
    if linked != {source['id']}:
        raise ValueError('capture link changed or unavailable')
    return (capture['index'], serial, pid)


def read_private_capture_snapshot(invoke, private_command, source_identity, sink_identity,
                                  allowed_pids, allowed_binary='ChatGPT'):
    """Read only metadata from the active private Pulse/PipeWire session.

    The invokers must be bound to the same isolated session; the caller must
    independently authenticate the application PIDs and pin both device
    identities. An exception is a lost observation, never an empty capture.
    """
    def pulse(kind):
        return json.loads(invoke('pactl', '--format=json', 'list', kind).stdout)
    return {'sources': pulse('sources'), 'sinks': pulse('sinks'),
            'captures': pulse('source-outputs'),
            'objects': json.loads(private_command('pw-dump').stdout),
            'source_identity': source_identity, 'sink_identity': sink_identity,
            'allowed_pids': allowed_pids, 'allowed_binary': allowed_binary}


def owned_sandbox_client(init_pid, init_start, namespace_pid, executable):
    """Find a reported client PID within a pinned, owned PID namespace.

    Only public process metadata is read. Every edge and process start is
    checked again before returning; disappearing processes or inaccessible
    metadata fail closed. A Pulse process property is not authentication on
    its own, and this does not establish the audio or network boundary.
    """
    if (type(init_pid) is not int or init_pid <= 0 or not str(init_start).isdigit() or
            not isinstance(namespace_pid, str) or not namespace_pid.isdigit() or
            not isinstance(executable, str) or not executable.startswith('/')):
        raise ValueError('invalid sandbox identity')
    def start_and_parent(pid):
        fields = Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()
        return fields[19], int(fields[1])
    if start_and_parent(init_pid)[0] != str(init_start):
        raise RuntimeError('sandbox init changed')
    queue = [init_pid]
    seen = {init_pid}
    records = []
    task_children = {}
    while queue:
        parent = queue.pop()
        tasks = Path(f'/proc/{parent}/task')
        for task in tasks.iterdir():
            if not task.name.isdigit():
                raise RuntimeError('sandbox task identity unavailable')
            values = (task / 'children').read_text().split()
            task_children[(parent, task.name)] = tuple(values)
            for value in values:
                if not value.isdigit():
                    raise RuntimeError('sandbox child identity unavailable')
                pid = int(value)
                if pid in seen or len(seen) >= 512:
                    raise RuntimeError('sandbox process tree ambiguous')
                start, ppid = start_and_parent(pid)
                if ppid != parent:
                    raise RuntimeError('sandbox child parent changed')
                seen.add(pid)
                records.append((pid, start, parent))
                queue.append(pid)
    matches = []
    for pid, start, parent in records:
        lines = Path(f'/proc/{pid}/status').read_text().splitlines()
        aliases = [line.split()[1:] for line in lines if line.startswith('NSpid:')]
        if len(aliases) != 1 or not aliases[0] or not all(x.isdigit() for x in aliases[0]):
            raise RuntimeError('sandbox PID namespace unavailable')
        if aliases[0][-1] == namespace_pid:
            if os.readlink(f'/proc/{pid}/exe') != executable:
                raise RuntimeError('sandbox client executable changed')
            matches.append((pid, start))
    if len(matches) != 1:
        raise RuntimeError('sandbox client identity ambiguous')
    if os.readlink(f'/proc/{matches[0][0]}/exe') != executable:
        raise RuntimeError('sandbox client executable changed')
    for pid, start, parent in records:
        if start_and_parent(pid) != (start, parent):
            raise RuntimeError('sandbox process tree changed')
    for parent in seen:
        current = {}
        for task in Path(f'/proc/{parent}/task').iterdir():
            current[(parent, task.name)] = tuple((task / 'children').read_text().split())
        expected = {key: value for key, value in task_children.items() if key[0] == parent}
        if current != expected:
            raise RuntimeError('sandbox task tree changed')
    if start_and_parent(init_pid)[0] != str(init_start):
        raise RuntimeError('sandbox init changed')
    return {'host_pid': matches[0][0], 'start_ticks': matches[0][1],
            'namespace_pid': namespace_pid, 'executable': executable}


def sandbox_main_identity(process, executable):
    """Identify the one command under an owned bubblewrap namespace init."""
    init, start = process.fixture_init, str(process.fixture_init_start)
    if process.poll() is not None:
        raise RuntimeError('sandbox application exited')
    init_stat = Path(f'/proc/{init}/stat').read_text().rsplit(')', 1)[1].split()
    if init_stat[19] != start:
        raise RuntimeError('sandbox namespace changed')
    children = Path(f'/proc/{init}/task/{init}/children').read_text().split()
    if len(children) != 1 or not children[0].isdigit():
        raise RuntimeError('sandbox command identity ambiguous')
    host_pid = int(children[0])
    status = Path(f'/proc/{host_pid}/status').read_text().splitlines()
    nspid = [line.split()[1:] for line in status if line.startswith('NSpid:')]
    if len(nspid) != 1 or not nspid[0]:
        raise RuntimeError('sandbox command namespace PID unavailable')
    result = owned_sandbox_client(init, start, nspid[0][-1], executable)
    if result['host_pid'] != host_pid or process.poll() is not None:
        raise RuntimeError('sandbox command identity changed')
    return result


def find_private_window(invoke, namespace_pid):
    """Identify one closeable X window for the authenticated namespace PID."""
    if not isinstance(namespace_pid, str) or not namespace_pid.isdigit():
        raise ValueError('invalid private application PID')
    tree = invoke('xwininfo', '-root', '-tree').stdout
    candidates = {int(x, 16) for x in re.findall(r'0x[0-9a-fA-F]+', tree)}
    matches = []
    for candidate in candidates:
        info = invoke('xprop', '-id', hex(candidate), '_NET_WM_PID', 'WM_PROTOCOLS', check=False).stdout
        if (re.search(r'_NET_WM_PID\(CARDINAL\) = ' + re.escape(namespace_pid) + r'\b', info) and
                re.search(r'\bWM_DELETE_WINDOW\b', info)):
            matches.append(candidate)
    if len(matches) != 1:
        raise RuntimeError('private window identity ambiguous')
    return matches[0]


class OwnedPrivateCaptureReader:
    """Recheck an owned client's process identity on each private capture read.

    This binds metadata acquisition to a particular supervised namespace; it
    does not start a session or authenticate a Pulse client's self-reported PID.
    The owner still must establish the actual process, server and gate boundary.
    """
    def __init__(self, invoke, private_command, source_identity, sink_identity,
                 init_pid, init_start, namespace_pid, executable):
        self.invoke, self.private_command = invoke, private_command
        self.source_identity, self.sink_identity = source_identity, sink_identity
        self.init_pid, self.init_start = init_pid, init_start
        self.namespace_pid, self.executable = namespace_pid, executable
        self.client_identity = None

    def snapshot(self):
        # In a multi-process Electron app the audio client can be a descendant
        # rather than the browser process. Before its first capture there is no
        # PID to pin; a placeholder cannot authorize any real capture.
        allowed_pid = self.namespace_pid if self.namespace_pid is not None else '0'
        snapshot = read_private_capture_snapshot(
            self.invoke, self.private_command, self.source_identity, self.sink_identity,
            {allowed_pid}, Path(self.executable).name)
        captures = snapshot['captures']
        if not isinstance(captures, list) or len(captures) > 1:
            raise ValueError('capture inventory unavailable or ambiguous')
        if captures:
            props = captures[0].get('properties') if isinstance(captures[0], dict) else None
            pid = props.get('application.process.id') if isinstance(props, dict) else None
            if not isinstance(pid, str) or not pid.isdigit() or pid == '0':
                raise ValueError('capture process identity unavailable')
            if self.namespace_pid is not None and pid != self.namespace_pid:
                raise ValueError('capture process changed')
            current = owned_sandbox_client(self.init_pid, self.init_start,
                                           pid, self.executable)
            if self.client_identity is not None and current != self.client_identity:
                raise ValueError('capture process identity changed')
            self.client_identity = current
            self.namespace_pid = pid
            snapshot['allowed_pids'] = {pid}
        return snapshot


class PrivateCaptureWatch:
    """Fail closed; release only after a separate capture-absence check.

    The callbacks must operate on the real, already-identified owned session.
    This class is not wired into the running Dots or API processes yet.
    """
    def __init__(self, caller_gate, ai_gate, hangup, capture_absent, release):
        self.caller_gate, self.ai_gate = caller_gate, ai_gate
        self.hangup, self.capture_absent, self.release = hangup, capture_absent, release
        self.identity = None
        self.stopped = False
        self.errors = []
        self._interruption = None
        # Do not assume a new watch is attached to already-closed gates.
        # Both must be explicitly closed before any observation can authorize
        # a future caller to open its media path.
        self._gate_both()
        if self.errors:
            self.stopped = True
            self._hangup_and_release()
        self._raise_interruption()

    def _failure(self, label, error):
        self.errors.append(label)
        if not isinstance(error, Exception) and self._interruption is None:
            self._interruption = error

    def _raise_interruption(self):
        if self._interruption is not None:
            error, self._interruption = self._interruption, None
            raise error

    def _gate_both(self):
        for label, action in (('caller-gate', self.caller_gate), ('ai-gate', self.ai_gate)):
            try:
                action()
            except BaseException as error:
                self._failure(label, error)

    def _hangup_and_release(self):
        try:
            self.hangup()
        except BaseException as error:
            self._failure('hangup', error)
        try:
            absent = self.capture_absent() is True
        except BaseException as error:
            if not isinstance(error, Exception) and self._interruption is None:
                self._interruption = error
            absent = False
        if not absent:
            self.errors.append('capture-absence-unconfirmed')
        if self.errors:
            return
        try:
            self.release()
        except BaseException as error:
            self._failure('release-unconfirmed', error)

    def stop(self):
        if self.stopped:
            return
        self.stopped = True
        self._gate_both()
        self._hangup_and_release()
        self._raise_interruption()

    def observe(self, snapshot):
        """Return True only for a verified capture; no capture keeps gates shut."""
        if self.stopped:
            return False
        try:
            identity = private_capture_snapshot(**snapshot)
            if self.identity is not None and identity != self.identity:
                raise ValueError('capture lost or replaced')
            if identity is not None:
                self.identity = identity
            return identity is not None
        except BaseException as error:
            # A later empty capture list cannot repair an invalid observation:
            # the owner, link or device may have been lost or replaced. Keep
            # the owned resources held even if hangup and absence succeed.
            self.errors.append('capture-observation-invalid' if isinstance(error, Exception)
                               else 'observation-interrupted')
            self.stop()
            if not isinstance(error, Exception):
                raise
            return False

    def observe_from(self, read_snapshot):
        """Include inventory acquisition in the fail-closed watch boundary.

        A failed query is not an empty inventory.  Even if a later absence
        callback happens to succeed, hold release after losing the snapshot:
        its identity and any pending query may still be unconfirmed.
        """
        if self.stopped:
            return False
        try:
            snapshot = read_snapshot()
        except BaseException as error:
            self.errors.append('snapshot-unavailable')
            self.stop()
            if not isinstance(error, Exception):
                raise
            return False
        return self.observe(snapshot)


def _public_snapshot():
    # Existing helper retains only public readiness fields, not its WS token.
    from desktop_dots_trial import audio_restored, public_setup_snapshot, public_status, pactl
    before = public_setup_snapshot()
    status = public_status()
    captures = pactl(['list', 'source-outputs'])
    if not isinstance(captures, list):
        raise ValueError('capture inventory unavailable')
    restored = audio_restored()
    after = public_setup_snapshot()
    if (before != after or not isinstance(status, dict) or
            not isinstance(status.get('state'), str)):
        raise ValueError('public readiness changed or unavailable')
    # This is a sampled absence of an active console, not an acknowledgement
    # that live media gates were explicitly closed or cannot reopen later.
    return {'ready': after, 'console_state': status['state'],
            'host_audio_restored': restored, 'host_capture_count': len(captures)}


def _profile_windows():
    """Sample managed X11 windows; a missing/ambiguous property is not absence."""
    def clients():
        text = desktop_dots.text('xprop', '-root', '_NET_CLIENT_LIST')
        match = re.fullmatch(r'_NET_CLIENT_LIST\(WINDOW\): window id #\s*'
                             r'(0x[0-9a-fA-F]+(?:\s*,\s*0x[0-9a-fA-F]+)*)?\s*', text)
        if not match:
            raise RuntimeError('managed window inventory unavailable')
        result = tuple(int(item.strip(), 16) for item in match[1].split(',')) if match[1] else ()
        if not all(result) or len(set(result)) != len(result):
            raise RuntimeError('managed window inventory ambiguous')
        return result

    before = clients()
    matches = []
    for window in before:
        text = desktop_dots.text('xprop', '-id', hex(window), 'WM_CLASS')
        wm = re.fullmatch(r'WM_CLASS\(STRING\) = "([^"\\]*)", "([^"\\]*)"\s*', text)
        if not wm:
            raise RuntimeError('managed window class unavailable')
        if wm[1] == 'chatgpt (/home/user/.config/Codex)':
            if wm[2] != 'Chatgpt':
                raise RuntimeError('profile window class ambiguous')
            matches.append(window)
    if clients() != before:
        raise RuntimeError('managed window inventory changed')
    return matches


def _identity():
    info = desktop_dots.inspect(OLD_WINDOW, OLD_PID, OLD_START)
    if _profile_windows() != [OLD_WINDOW]:
        raise RuntimeError('profile window identity unavailable or ambiguous')
    lock = PROFILE / 'SingletonLock'
    if not lock.is_symlink() or os.readlink(lock) != socket.gethostname() + '-' + str(OLD_PID):
        raise RuntimeError('profile singleton identity unavailable')
    return info


def request_normal_window_close(expected, *, inspect=_identity):
    """Request the window manager's normal close, never signal the process.

    The caller must have already inspected the current screen, made its own
    gate and isolation preparations, and be prepared to leave everything held
    if the app asks a question or does not quit. A sent request is not proof of
    exit, profile unlock, or successful restoration.
    """
    if not isinstance(expected, dict) or inspect() != expected:
        raise RuntimeError('target changed before normal close')
    window = int(expected['window'], 16)
    protocols = desktop_dots.text('xprop', '-id', expected['window'], 'WM_PROTOCOLS')
    if not re.search(r'\bWM_DELETE_WINDOW\b', protocols):
        raise RuntimeError('normal window close unavailable')
    libname = ctypes.util.find_library('X11')
    if not libname:
        raise RuntimeError('X11 library unavailable')
    lib = C.CDLL(libname)
    lib.XOpenDisplay.argtypes = [C.c_char_p]
    lib.XOpenDisplay.restype = C.c_void_p
    lib.XDefaultRootWindow.argtypes = [C.c_void_p]
    lib.XDefaultRootWindow.restype = C.c_ulong
    lib.XInternAtom.argtypes = [C.c_void_p, C.c_char_p, C.c_int]
    lib.XInternAtom.restype = C.c_ulong
    lib.XSendEvent.argtypes = [C.c_void_p, C.c_ulong, C.c_int, C.c_long,
                               C.POINTER(desktop_dots.XEvent)]
    lib.XSendEvent.restype = C.c_int
    lib.XSync.argtypes = [C.c_void_p, C.c_int]
    lib.XCloseDisplay.argtypes = [C.c_void_p]
    display = lib.XOpenDisplay(None)
    if not display:
        raise RuntimeError('X11 display unavailable')
    try:
        if inspect() != expected:
            raise RuntimeError('target changed before close request')
        event = desktop_dots.XEvent()
        event.client.type = 33
        event.client.send_event = 1
        event.client.display = display
        event.client.window = window
        event.client.message_type = lib.XInternAtom(display, b'_NET_CLOSE_WINDOW', 0)
        event.client.format = 32
        event.client.data[0] = 0  # CurrentTime
        event.client.data[1] = 2  # pager/user-facing request
        if not event.client.message_type or not lib.XSendEvent(
                display, lib.XDefaultRootWindow(display), 0, (1 << 19) | (1 << 20), C.byref(event)):
            raise RuntimeError('normal close request failed')
        lib.XSync(display, 0)
    finally:
        lib.XCloseDisplay(display)


def close_existing_dots(expected, *, profile=PROFILE, timeout=10,
                        inspect=_identity, request=request_normal_window_close):
    """Request normal close and confirm pinned process exit and lock release.

    The pidfd is opened *before* requesting close, so a quick successful exit
    is not confused with an unknown or reused PID. No signal or lock removal
    is used. A timeout or dialog leaves the app and its profile untouched.
    This helper alone does not establish that isolation or restoration exists.
    """
    pid, ticks = expected.get('pid'), expected.get('start_ticks')
    if type(pid) is not int or pid <= 0 or type(ticks) is not int or ticks <= 0:
        raise ValueError('invalid process identity')
    fd = os.pidfd_open(pid)
    try:
        stat = Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()
        if (int(stat[19]) != ticks or os.readlink(f'/proc/{pid}/exe') != '/usr/lib/chatgpt/ChatGPT'
                or inspect() != expected or select.select([fd], [], [], 0)[0]):
            raise RuntimeError('target process identity changed')
        request(expected, inspect=inspect)
        deadline = time.monotonic() + timeout
        while True:
            remaining = max(0, deadline - time.monotonic())
            exited = bool(select.select([fd], [], [], min(.1, remaining))[0])
            if exited and not os.path.lexists(profile / 'SingletonLock'):
                return True
            if time.monotonic() >= deadline:
                raise RuntimeError('normal exit or singleton release unconfirmed')
    finally:
        os.close(fd)


def request_private_window_close(invoke, window, namespace_pid, verify_process):
    """Send WM_DELETE_WINDOW on a private X server without a window manager.

    `verify_process` must revalidate the owned application/namespace identity.
    A sent event is only a request: the owner must still wait for process,
    namespace, capture and singleton release. This never signals a process.
    """
    if (type(window) is not int or window <= 0 or not isinstance(namespace_pid, str)
            or not namespace_pid.isdigit()):
        raise ValueError('invalid private window identity')
    if verify_process() is not True:
        raise RuntimeError('private application identity unconfirmed')
    result = invoke('xprop', '-id', hex(window), '_NET_WM_PID', 'WM_PROTOCOLS')
    text = result.stdout
    pid = re.search(r'_NET_WM_PID\(CARDINAL\) = (\d+)', text)
    if not pid or pid[1] != namespace_pid or not re.search(r'\bWM_DELETE_WINDOW\b', text):
        raise RuntimeError('private window identity or normal close unavailable')
    if verify_process() is not True:
        raise RuntimeError('private application changed before close')
    script = '''\
import ctypes as c, sys
class Client(c.Structure):
    _fields_ = [('type',c.c_int),('serial',c.c_ulong),('send_event',c.c_int),
                ('display',c.c_void_p),('window',c.c_ulong),('message_type',c.c_ulong),
                ('format',c.c_int),('data',c.c_long*5)]
class Event(c.Union):
    _fields_ = [('client',Client),('pad',c.c_long*24)]
lib=c.CDLL('libX11.so.6')
lib.XOpenDisplay.argtypes=[c.c_char_p]; lib.XOpenDisplay.restype=c.c_void_p
lib.XInternAtom.argtypes=[c.c_void_p,c.c_char_p,c.c_int]; lib.XInternAtom.restype=c.c_ulong
lib.XSendEvent.argtypes=[c.c_void_p,c.c_ulong,c.c_int,c.c_long,c.POINTER(Event)]; lib.XSendEvent.restype=c.c_int
lib.XSync.argtypes=[c.c_void_p,c.c_int]; lib.XCloseDisplay.argtypes=[c.c_void_p]
d=lib.XOpenDisplay(None)
if not d: raise RuntimeError('private display unavailable')
try:
    w=int(sys.argv[1],16); e=Event(); e.client.type=33; e.client.send_event=1
    e.client.display=d; e.client.window=w; e.client.message_type=lib.XInternAtom(d,b'WM_PROTOCOLS',0)
    e.client.format=32; e.client.data[0]=lib.XInternAtom(d,b'WM_DELETE_WINDOW',0); e.client.data[1]=0
    if not e.client.message_type or not e.client.data[0] or not lib.XSendEvent(d,w,0,0,c.byref(e)):
        raise RuntimeError('private close request failed')
    lib.XSync(d,0)
finally: lib.XCloseDisplay(d)
'''
    invoke('python3', '-B', '-c', script, hex(window))


def restore_normal_dots(verify_private_absent, verify_host_exclusive, timeout=20):
    """Request the installed desktop entry once and identify its new window.

    This is a recovery primitive, not a supervisor: the caller must first prove
    that its isolated application, capture and private resources are gone and
    must supply a real same-profile exclusion held through startup. A one-time
    process or lock snapshot does not prove that exclusion.
    A launched or unconfirmed request is never retried or force-killed here.
    Returning an identified window does not establish authentication.
    """
    global _normal_restore_process
    if _normal_restore_process is not None:
        raise RuntimeError('normal restore already attempted')
    if verify_private_absent() is not True:
        raise RuntimeError('private session exit unconfirmed')
    if verify_host_exclusive() is not True:
        raise RuntimeError('same-profile startup exclusion unconfirmed')
    if os.path.lexists(PROFILE / 'SingletonLock') or Path(f'/proc/{OLD_PID}').exists():
        raise RuntimeError('previous singleton or process still present')
    if _profile_windows():
        raise RuntimeError('profile window already present')
    public = _public_snapshot()
    if (public['host_audio_restored'] is not True or public['host_capture_count'] != 0 or
            public['console_state'] != 'idle' or public['ready']['phase'] != 'idle' or
            public['ready']['external_audio']['phase'] != 'idle'):
        raise RuntimeError('host state is not idle before normal restore')
    # Inspect executable identity only, never another process's environment,
    # command line, data or credentials. Unknown process state is not absence.
    for entry in Path('/proc').iterdir():
        if not entry.name.isdigit():
            continue
        try:
            if entry.stat().st_uid != os.getuid():
                continue
            executable = os.readlink(entry / 'exe')
        except (FileNotFoundError, ProcessLookupError):
            continue
        except PermissionError:
            raise RuntimeError('process inventory unavailable') from None
        if executable.removesuffix(' (deleted)') == '/usr/lib/chatgpt/ChatGPT':
            raise RuntimeError('another application process remains')
    keys = ('DISPLAY', 'XAUTHORITY', 'DBUS_SESSION_BUS_ADDRESS', 'XDG_RUNTIME_DIR',
            'HOME', 'USER', 'LOGNAME', 'LANG', 'PATH')
    env = {key: os.environ[key] for key in keys if key in os.environ}
    if (not all(env.get(key) for key in ('DISPLAY', 'DBUS_SESSION_BUS_ADDRESS', 'HOME')) or
            env['HOME'] != str(PROFILE.parents[1])):
        raise RuntimeError('normal desktop environment unavailable')
    if verify_host_exclusive() is not True:
        raise RuntimeError('same-profile startup exclusion lost')
    # Mark intent before Popen; even a lost launch reply cannot be retried here.
    _normal_restore_process = 'launch-unconfirmed'
    process = subprocess.Popen(['/usr/bin/gtk-launch', 'chatgpt'], env=env,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    _normal_restore_process = process
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if verify_host_exclusive() is not True:
            raise RuntimeError('same-profile startup exclusion lost')
        if process.poll() not in (None, 0):
            raise RuntimeError('normal desktop launch failed')
        try:
            windows = _profile_windows()
        except (RuntimeError, subprocess.SubprocessError):
            time.sleep(.1)
            continue
        if len(windows) > 1:
            raise RuntimeError('multiple restored profile windows')
        if windows:
            try:
                window = windows[0]
                props = desktop_dots.text('xprop', '-id', hex(window), '_NET_WM_PID')
                match = re.search(r'_NET_WM_PID\(CARDINAL\) = (\d+)', props)
                if not match:
                    raise RuntimeError('restored process unavailable')
                pid = int(match[1])
                ticks = int(Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()[19])
                info = desktop_dots.inspect(window, pid, ticks)
                lock = PROFILE / 'SingletonLock'
                if not lock.is_symlink() or os.readlink(lock) != socket.gethostname() + '-' + str(pid):
                    raise RuntimeError('restored singleton unconfirmed')
                if process.poll() is None:
                    time.sleep(.1)
                    continue
                if process.returncode != 0:
                    raise RuntimeError('normal desktop launcher exit unconfirmed')
                return info
            except (OSError, RuntimeError, subprocess.SubprocessError):
                # The app can create a window before its PID, geometry and
                # singleton properties settle. Never infer absence or retry
                # the launch while awaiting those observations.
                pass
        time.sleep(.1)
    raise RuntimeError('normal desktop restoration unconfirmed')


def gather_preflight():
    """Read metadata only; no profile content, audio or application controls."""
    before = _identity()
    public = _public_snapshot()
    after = _identity()
    if before != after:
        raise RuntimeError('target identity changed during preflight')
    return {'target': after, 'profile_window_and_singleton_match': True,
            'public': public,
            'preflight_image': str(PREFLIGHT_IMAGE) if PREFLIGHT_IMAGE.is_file() else None,
            'preflight_image_independently_interpreted_by_cli': False}


def _write_result(out, value):
    out.seek(0)
    json.dump(value, out, ensure_ascii=False, indent=2, sort_keys=True)
    out.write('\n')
    out.truncate()
    out.flush()
    os.fsync(out.fileno())


def execute(path, gather=gather_preflight):
    """Create a new durable result even when preflight itself raises."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    result = {'schema': 'dots-noncall-isolation-v1', 'started_at': stamp(),
              'status': 'preflight-interrupted', 'real_isolated_launch': False,
              'old_application_exit_requested': False, 'real_call': False,
              'real_recording': False, 'paid_api_start': False,
              'media_gates_opened': False, 'observations': None, 'blockers': [],
              'quality': 'not-evaluated'}
    with os.fdopen(fd, 'w', encoding='utf-8') as out:
        _write_result(out, result)
        try:
            result['observations'] = gather()
            public = result['observations']['public']
            if (public['host_audio_restored'] is not True or public['host_capture_count'] != 0 or
                    public['console_state'] != 'idle' or
                    public['ready']['phase'] != 'idle' or
                    public['ready']['external_audio']['phase'] != 'idle'):
                result['blockers'].append('host-audio-or-setup-not-idle')
            # These are actual missing implementation boundaries, not claims
            # about the already-tested virtual fixture or about the user's app.
            result['blockers'].extend(UNIMPLEMENTED_BLOCKERS)
            result['status'] = 'preflight-blocked'
        except Exception as exc:
            # Exception messages can contain private data; retain only type.
            result['status'] = 'preflight-error'
            result['error_type'] = type(exc).__name__
            result['blockers'].append('preflight-observation-failed')
        finally:
            result['finished_at'] = stamp()
            _write_result(out, result)
    return result


def validate_result(result):
    if not isinstance(result, dict) or result.get('schema') != 'dots-noncall-isolation-v1':
        raise ValueError('unknown result schema')
    if result.get('status') not in ('preflight-blocked', 'preflight-error'):
        raise ValueError('result is not a completed blocked preflight')
    if not isinstance(result.get('blockers'), list) or not result['blockers'] or not all(
            isinstance(item, str) and item for item in result['blockers']):
        raise ValueError('missing blockers')
    if len(set(result['blockers'])) != len(result['blockers']):
        raise ValueError('duplicate blockers')
    for key in ('real_isolated_launch', 'old_application_exit_requested', 'real_call',
                'real_recording', 'paid_api_start', 'media_gates_opened'):
        if result.get(key) is not False:
            raise ValueError('blocked result contains an unsupported action')
    if not all(isinstance(result.get(k), str) and result[k] for k in ('started_at', 'finished_at')):
        raise ValueError('result timestamps unavailable')
    if result.get('quality') != 'not-evaluated':
        raise ValueError('quality was not assessed')
    if result['status'] == 'preflight-error':
        if (not isinstance(result.get('error_type'), str) or not result['error_type'] or
                'preflight-observation-failed' not in result['blockers']):
            raise ValueError('preflight error details unavailable')
    if result['status'] == 'preflight-blocked':
        observed = result.get('observations')
        if (not isinstance(observed, dict) or observed.get('profile_window_and_singleton_match') is not True or
                not isinstance(observed.get('target'), dict) or not isinstance(observed.get('public'), dict)):
            raise ValueError('preflight observations unavailable')
        target = observed['target']
        if (not isinstance(target.get('window'), str) or not target['window'].startswith('0x') or
                any(type(target.get(key)) is not int for key in ('pid', 'start_ticks', 'x', 'y', 'width', 'height')) or
                any(target[key] <= 0 for key in ('pid', 'start_ticks', 'width', 'height'))):
            raise ValueError('target identity unavailable')
        public = observed['public']
        if (type(public.get('host_audio_restored')) is not bool or
                type(public.get('host_capture_count')) is not int or public['host_capture_count'] < 0 or
                not isinstance(public.get('ready'), dict)):
            raise ValueError('public readiness unavailable')
        ready = public['ready']
        audio = ready.get('external_audio')
        if (not isinstance(ready.get('phase'), str) or not isinstance(audio, dict) or
                not isinstance(audio.get('phase'), str) or
                ('console_state' in public and not isinstance(public['console_state'], str))):
            raise ValueError('public phase unavailable')
        nonidle = (not public['host_audio_restored'] or public['host_capture_count'] != 0 or
                   ready['phase'] != 'idle' or audio['phase'] != 'idle' or
                   public.get('console_state', 'idle') != 'idle')
        if (not set(UNIMPLEMENTED_BLOCKERS).issubset(result['blockers']) or
                ('host-audio-or-setup-not-idle' in result['blockers']) != nonidle):
            raise ValueError('blocked preflight contradicts its observations')
    return True


def check_regressions():
    """Exercise errors and state using Pulse/PipeWire-shaped synthetic data."""
    mic = {'index': 5, 'name': 'fixture_target', 'owner_module': None,
           'properties': {'object.serial': '33'}}
    sink = {'index': 6, 'name': 'fixture_output', 'owner_module': None,
            'properties': {'object.serial': '34'}}
    source_identity, sink_identity = map(ExternalAudio._device_identity, (mic, sink))
    def node(ident, name, serial, klass, factory=None):
        p = {'node.name': name, 'object.serial': serial, 'media.class': klass}
        if factory:
            p['factory.name'] = factory
        return {'id': ident, 'type': 'PipeWire:Interface:Node', 'info': {'props': p}}
    base_objects = [node(10, 'fixture_target', 33, 'Audio/Source/Virtual', 'support.null-audio-sink'),
                    node(11, 'fixture_output', 34, 'Audio/Sink', 'support.null-audio-sink')]
    objects = base_objects + [node(12, 'capture', 35, 'Stream/Input/Audio'),
                              {'type': 'PipeWire:Interface:Link',
                               'info': {'output-node-id': 10, 'input-node-id': 12}}]
    capture = {'index': 7, 'source': 5, 'corked': False, 'mute': False,
               'properties': {'object.serial': '35',
                'application.process.id': '44', 'application.process.binary': 'ChatGPT'}}
    snapshot = {'sources': [mic, {'name': 'fixture_output.monitor'}], 'sinks': [sink],
                'captures': [], 'objects': base_objects,
                'source_identity': source_identity, 'sink_identity': sink_identity, 'allowed_pids': {'44'}}
    order = []
    watch = PrivateCaptureWatch(lambda: order.append('caller'), lambda: order.append('ai'),
                                lambda: order.append('hangup'), lambda: order.append('absent') or True,
                                lambda: order.append('release'))
    assert watch.observe(snapshot) is False and watch.identity is None and not watch.stopped
    assert order == ['caller', 'ai']
    snapshot['captures'] = [capture]
    snapshot['objects'] = objects
    assert watch.observe(snapshot) is True and watch.identity == (7, '35', '44')
    snapshot['captures'] = [dict(capture, source=6)]
    assert watch.observe(snapshot) is False and watch.stopped
    assert watch.errors == ['capture-observation-invalid']
    assert order == ['caller', 'ai', 'caller', 'ai', 'hangup', 'absent']

    # A requested normal stop may release only after verified absence. A
    # malformed observation above must not be converted into the same state.
    order = []
    watch = PrivateCaptureWatch(lambda: order.append('caller'), lambda: order.append('ai'),
                                lambda: order.append('hangup'), lambda: order.append('absent') or True,
                                lambda: order.append('release'))
    watch.stop()
    assert not watch.errors and order == ['caller', 'ai', 'caller', 'ai', 'hangup', 'absent', 'release']

    # The first actual capture must be usable, not just linked to the source.
    # Keep the pactl source-output representation, including missing fields.
    for changed in ({'corked': True}, {'mute': True}, {'corked': None}, {'mute': None}):
        bad = dict(snapshot, captures=[dict(capture, **changed)], objects=objects)
        try:
            private_capture_snapshot(**bad)
        except ValueError:
            pass
        else:
            raise AssertionError('muted, corked or unknown capture accepted')

    # Inventory failure happens *before* observe(snapshot) can be called.  It
    # must still request both gates and hangup and hold unconfirmed resources.
    order = []
    watch = PrivateCaptureWatch(lambda: order.append('caller'), lambda: order.append('ai'),
                                lambda: order.append('hangup'), lambda: order.append('absent') or True,
                                lambda: order.append('release'))
    def lost_inventory():
        raise OSError('private detail not retained')
    assert watch.observe_from(lost_inventory) is False and watch.stopped
    assert watch.errors == ['snapshot-unavailable']
    assert order == ['caller', 'ai', 'caller', 'ai', 'hangup', 'absent']

    order = []
    watch = PrivateCaptureWatch(lambda: order.append('caller'), lambda: order.append('ai'),
                                lambda: order.append('hangup'), lambda: order.append('absent') or True,
                                lambda: order.append('release'))
    def interrupt_inventory():
        raise KeyboardInterrupt()
    try:
        watch.observe_from(interrupt_inventory)
    except KeyboardInterrupt:
        pass
    else:
        raise AssertionError('inventory interruption was swallowed')
    assert watch.stopped and watch.errors == ['snapshot-unavailable']
    assert order == ['caller', 'ai', 'caller', 'ai', 'hangup', 'absent']

    order = []
    def interrupt_gate():
        order.append('caller')
        raise KeyboardInterrupt()
    try:
        PrivateCaptureWatch(interrupt_gate, lambda: order.append('ai'),
                            lambda: order.append('hangup'), lambda: order.append('absent') or True,
                            lambda: order.append('release'))
    except KeyboardInterrupt:
        pass
    else:
        raise AssertionError('gate interruption was swallowed')
    assert order == ['caller', 'ai', 'hangup', 'absent']

    order = []
    gate_count = [0]
    def fail_gate():
        order.append('caller')
        gate_count[0] += 1
        if gate_count[0] > 1:
            raise RuntimeError('injected gate failure')
    watch = PrivateCaptureWatch(fail_gate, lambda: order.append('ai'), lambda: order.append('hangup'),
                                lambda: order.append('absent') or False, lambda: order.append('release'))
    snapshot['captures'] = [capture]
    assert watch.observe(snapshot) is True
    snapshot['captures'] = []
    snapshot['objects'] = base_objects
    assert watch.observe(snapshot) is False and watch.errors == [
        'capture-observation-invalid', 'caller-gate', 'capture-absence-unconfirmed']
    assert order == ['caller', 'ai', 'caller', 'ai', 'hangup', 'absent']

    # Reject a native-only capture even if the Pulse source-output list is empty.
    order = []
    watch = PrivateCaptureWatch(lambda: order.append('caller'), lambda: order.append('ai'),
                                lambda: order.append('hangup'), lambda: False,
                                lambda: order.append('release'))
    snapshot['objects'] = objects
    assert watch.observe(snapshot) is False and watch.stopped
    assert order == ['caller', 'ai', 'caller', 'ai', 'hangup'] and watch.errors == [
        'capture-observation-invalid', 'capture-absence-unconfirmed']

    order = []
    def fail_initial_gate():
        order.append('caller')
        raise RuntimeError('injected initial gate failure')
    watch = PrivateCaptureWatch(fail_initial_gate, lambda: order.append('ai'),
                                lambda: order.append('hangup'), lambda: True,
                                lambda: order.append('release'))
    assert watch.stopped and watch.errors == ['caller-gate']
    assert order == ['caller', 'ai', 'hangup'] and watch.observe(snapshot) is False

    # The result is placed in a unique owned directory; it cannot overwrite
    # either another test run or the one-off real result.
    def fail_preflight():
        raise RuntimeError('not retained in output')
    from unittest.mock import Mock, patch
    from types import SimpleNamespace
    import desktop_dots_trial
    import check_pipewire_routes as routes
    # Unlike fixture children, a real application is never signalled by the
    # fixture cleanup. Its resources remain held on life/capture uncertainty,
    # including an interruption while reconciling the process.
    app = Mock()
    app.fixture_init, app.fixture_init_start = 1234, '99'
    app.poll.return_value = None
    empty = Mock(return_value=SimpleNamespace(stdout='[]'))
    for state, inventory, expected_hold in (
            ('alive', '[]', True), ('gone', '[{"source":1}]', True), ('gone', '[]', False),
            ('interrupt', '[]', True)):
        app.poll.return_value = None if state == 'alive' else 0
        invoke = Mock(return_value=SimpleNamespace(stdout=inventory))
        start = (KeyboardInterrupt() if state == 'interrupt' else
                 '99' if state == 'alive' else FileNotFoundError())
        with patch.object(routes, 'HELD_PROCESSES', []), \
             patch.object(routes, 'process_start', side_effect=start if isinstance(start, BaseException) else None,
                          return_value=start if not isinstance(start, BaseException) else None):
            try:
                routes.hold_unconfirmed_applications([app], invoke, empty, lambda _: {})
            except (RuntimeError, KeyboardInterrupt):
                if not expected_hold:
                    raise
            else:
                if expected_hold:
                    raise AssertionError('uncertain real application was not held')
            assert (app in routes.HELD_PROCESSES) == expected_hold
    app.terminate.assert_not_called()
    app.kill.assert_not_called()
    # Exercise the process-tree lookup against an owned non-audio child, and
    # reject a same-PID request with the wrong executable or namespace PID.
    child = subprocess.Popen([sys.executable, '-B', '-c',
                              'import sys,time; print("ready",flush=True); time.sleep(10)'],
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    try:
        if not select.select([child.stdout], [], [], 3)[0] or child.stdout.readline().strip() != 'ready':
            raise RuntimeError('owned identity fixture not ready')
        own_start = Path(f'/proc/{os.getpid()}/stat').read_text().rsplit(')', 1)[1].split()[19]
        status = Path(f'/proc/{child.pid}/status').read_text().splitlines()
        aliases = [line.split()[1:] for line in status if line.startswith('NSpid:')]
        assert len(aliases) == 1 and aliases[0]
        namespace_pid = aliases[0][-1]
        binary = os.readlink(f'/proc/{child.pid}/exe')
        identity = owned_sandbox_client(os.getpid(), own_start, namespace_pid, binary)
        assert identity['host_pid'] == child.pid
        for other_pid, other_binary in ((namespace_pid, '/not/the/executable'),
                                        ('999999999', binary)):
            try:
                owned_sandbox_client(os.getpid(), own_start, other_pid, other_binary)
            except RuntimeError:
                pass
            else:
                raise AssertionError('unowned sandbox client accepted')
    finally:
        child.terminate()
        child.wait(timeout=3)
        child.stdout.close()
    # A requested close is not an exit.  The exact process instance and a
    # naturally released singleton are both required; never delete the lock.
    expected = {'window': '0x1', 'pid': 44, 'start_ticks': 123}
    with patch.object(desktop_dots, 'text') as text:
        try:
            request_normal_window_close(expected, inspect=lambda: dict(expected, pid=45))
        except RuntimeError:
            pass
        else:
            raise AssertionError('changed target accepted for normal close')
        text.assert_not_called()
    with patch.object(desktop_dots, 'text', return_value='WM_PROTOCOLS(ATOM):\n'):
        try:
            request_normal_window_close(expected, inspect=lambda: expected)
        except RuntimeError:
            pass
        else:
            raise AssertionError('window without normal close protocol accepted')
    xlib = Mock()
    xlib.XOpenDisplay.return_value = 11
    xlib.XDefaultRootWindow.return_value = 22
    xlib.XInternAtom.return_value = 33
    def sent(_display, root, _propagate, mask, event_pointer):
        event = C.cast(event_pointer, C.POINTER(desktop_dots.XEvent)).contents.client
        assert (root, mask, event.type, event.window, event.message_type, event.format) == (
            22, (1 << 19) | (1 << 20), 33, 1, 33, 32)
        assert (event.data[0], event.data[1]) == (0, 2)
        return 1
    xlib.XSendEvent.side_effect = sent
    with patch.object(desktop_dots, 'text', return_value='WM_PROTOCOLS(ATOM): WM_DELETE_WINDOW\n'), \
         patch.object(ctypes.util, 'find_library', return_value='synthetic-X11'), \
         patch.object(C, 'CDLL', return_value=xlib):
        request_normal_window_close(expected, inspect=lambda: expected)
    xlib.XCloseDisplay.assert_called_once_with(11)
    xlib.XSendEvent.assert_called_once()
    # A reused PID with a different start tick is a lost observation, and the
    # watch must close both gates and retain resources rather than release them.
    fixture_snapshot = dict(snapshot, captures=[capture], objects=objects)
    reader = OwnedPrivateCaptureReader(None, None, source_identity, sink_identity,
                                       12, '100', '44', '/usr/lib/chatgpt/ChatGPT')
    actions = []
    watch = PrivateCaptureWatch(lambda: actions.append('caller'), lambda: actions.append('ai'),
                                lambda: actions.append('hangup'), lambda: True,
                                lambda: actions.append('release'))
    first_client = {'host_pid': 44, 'start_ticks': '100', 'namespace_pid': '44',
                    'executable': '/usr/lib/chatgpt/ChatGPT'}
    second_client = dict(first_client, start_ticks='101')
    dynamic = OwnedPrivateCaptureReader(None, None, source_identity, sink_identity,
                                        12, '100', None, '/usr/lib/chatgpt/ChatGPT')
    with patch(__name__ + '.read_private_capture_snapshot',
               side_effect=[dict(fixture_snapshot, captures=[], objects=base_objects),
                            dict(fixture_snapshot)]), \
         patch(__name__ + '.owned_sandbox_client', return_value=first_client):
        assert private_capture_snapshot(**dynamic.snapshot()) is None
        assert private_capture_snapshot(**dynamic.snapshot()) == (7, '35', '44')
        assert dynamic.namespace_pid == '44' and dynamic.client_identity == first_client
    with patch(__name__ + '.read_private_capture_snapshot', return_value=fixture_snapshot), \
         patch(__name__ + '.owned_sandbox_client', side_effect=[first_client, second_client]):
        assert watch.observe_from(reader.snapshot)
        assert not watch.observe_from(reader.snapshot)
    assert watch.stopped and watch.errors == ['snapshot-unavailable']
    assert actions == ['caller', 'ai', 'caller', 'ai', 'hangup']
    fields = ['S'] * 20
    fields[19] = '123'
    fake_stat = '44 (ChatGPT) ' + ' '.join(fields)
    with patch.object(os, 'pidfd_open', return_value=97), \
         patch.object(os, 'close') as close_fd, \
         patch.object(Path, 'read_text', return_value=fake_stat), \
         patch.object(os, 'readlink', return_value='/usr/lib/chatgpt/ChatGPT'):
        request = Mock()
        try:
            close_existing_dots(dict(expected, start_ticks=124), timeout=0,
                                inspect=lambda: expected, request=request)
        except RuntimeError:
            pass
        else:
            raise AssertionError('reused process identity accepted')
        request.assert_not_called()
        close_fd.assert_called_once_with(97)
    with patch.object(os, 'pidfd_open', return_value=97), \
         patch.object(os, 'close') as close_fd, \
         patch.object(Path, 'read_text', return_value=fake_stat), \
         patch.object(os, 'readlink', return_value='/usr/lib/chatgpt/ChatGPT'), \
         patch.object(select, 'select', side_effect=[([], [], []), ([97], [], [])]), \
         patch.object(os.path, 'lexists', return_value=False):
        request = Mock()
        assert close_existing_dots(expected, timeout=0, inspect=lambda: expected, request=request)
        request.assert_called_once()
        close_fd.assert_called_once_with(97)
    with patch.object(os, 'pidfd_open', return_value=97), \
         patch.object(os, 'close'), \
         patch.object(Path, 'read_text', return_value=fake_stat), \
         patch.object(os, 'readlink', return_value='/usr/lib/chatgpt/ChatGPT'), \
         patch.object(select, 'select', side_effect=[([], [], []), ([97], [], [])]), \
         patch.object(os.path, 'lexists', return_value=True), \
         patch.object(os, 'unlink') as unlink:
        try:
            close_existing_dots(expected, timeout=0, inspect=lambda: expected, request=Mock())
        except RuntimeError:
            pass
        else:
            raise AssertionError('singleton not naturally released')
        unlink.assert_not_called()
    with patch.object(os, 'pidfd_open', return_value=97), \
         patch.object(os, 'close'), \
         patch.object(Path, 'read_text', return_value=fake_stat), \
         patch.object(os, 'readlink', return_value='/usr/lib/chatgpt/ChatGPT'), \
         patch.object(select, 'select', return_value=([], [], [])), \
         patch.object(os.path, 'lexists', return_value=False):
        try:
            close_existing_dots(expected, timeout=0, inspect=lambda: expected, request=Mock())
        except RuntimeError:
            pass
        else:
            raise AssertionError('live app mistaken for a completed close')
    # A matching target is insufficient if another managed window presents the
    # same profile. Treat missing classes and inventory changes as unknown too.
    profile_class = 'WM_CLASS(STRING) = "chatgpt (/home/user/.config/Codex)", "Chatgpt"\n'
    one = '_NET_CLIENT_LIST(WINDOW): window id # 0x100000d\n'
    two = '_NET_CLIENT_LIST(WINDOW): window id # 0x100000d, 0x200000d\n'
    empty_windows = '_NET_CLIENT_LIST(WINDOW): window id #\n'
    with patch.object(desktop_dots, 'text', side_effect=[empty_windows, empty_windows]):
        assert _profile_windows() == []
    with patch.object(desktop_dots, 'text', side_effect=[one, profile_class, one]):
        assert _profile_windows() == [OLD_WINDOW]
    with patch.object(desktop_dots, 'text', side_effect=[two, profile_class, profile_class, two]):
        assert _profile_windows() == [OLD_WINDOW, 0x200000d]
    with patch.object(desktop_dots, 'inspect', return_value={}), \
         patch.object(desktop_dots, 'text', side_effect=[two, profile_class, profile_class, two]):
        try:
            _identity()
        except RuntimeError:
            pass
        else:
            raise AssertionError('two same-profile windows accepted as one')
    for values in ([one, 'WM_CLASS: not found.\n'], [one, profile_class, two]):
        with patch.object(desktop_dots, 'text', side_effect=values):
            try:
                _profile_windows()
            except RuntimeError:
                pass
            else:
                raise AssertionError('ambiguous window inventory accepted')
    # Restoration never launches when the private app/capture is unconfirmed,
    # and a pending launch is not automatically repeated.
    with patch(__name__ + '._normal_restore_process', None), \
         patch.object(subprocess, 'Popen') as launch:
        try:
            restore_normal_dots(lambda: False, lambda: True, timeout=0)
        except RuntimeError:
            pass
        else:
            raise AssertionError('restore allowed with unconfirmed private session')
        launch.assert_not_called()
    with patch(__name__ + '._normal_restore_process', None), \
         patch.object(subprocess, 'Popen') as launch:
        try:
            restore_normal_dots(lambda: True, lambda: False, timeout=0)
        except RuntimeError:
            pass
        else:
            raise AssertionError('restore allowed without same-profile exclusion')
        launch.assert_not_called()
    with patch(__name__ + '._normal_restore_process', 'launch-unconfirmed'), \
         patch.object(subprocess, 'Popen') as launch:
        try:
            restore_normal_dots(lambda: True, lambda: True, timeout=0)
        except RuntimeError:
            pass
        else:
            raise AssertionError('unconfirmed restore was repeated')
        launch.assert_not_called()
    normal_launcher = Mock()
    normal_launcher.poll.return_value = 0
    normal_launcher.returncode = 0
    ready_public = {'host_audio_restored': True, 'host_capture_count': 0, 'console_state': 'idle',
                    'ready': {'phase': 'idle', 'external_audio': {'phase': 'idle'}}}
    with patch(__name__ + '._normal_restore_process', None), \
         patch(__name__ + '._profile_windows', side_effect=[[], [1]]), \
         patch(__name__ + '._public_snapshot', return_value=ready_public), \
         patch.object(os.path, 'lexists', return_value=False), \
         patch.object(Path, 'exists', return_value=False), \
         patch.object(Path, 'iterdir', return_value=iter(())), \
         patch.object(Path, 'read_text', return_value=fake_stat), \
         patch.object(Path, 'is_symlink', return_value=True), \
         patch.object(os, 'readlink', return_value='fixture-host-44'), \
         patch.object(socket, 'gethostname', return_value='fixture-host'), \
         patch.object(desktop_dots, 'text', return_value='_NET_WM_PID(CARDINAL) = 44\n'), \
         patch.object(desktop_dots, 'inspect', return_value=expected), \
         patch.object(subprocess, 'Popen', return_value=normal_launcher) as launch, \
         patch.dict(os.environ, {'DISPLAY': ':999', 'DBUS_SESSION_BUS_ADDRESS': 'unix:fixture',
                                 'HOME': '/home/user'}, clear=True):
        assert restore_normal_dots(lambda: True, lambda: True) == expected
        try:
            restore_normal_dots(lambda: True, lambda: True)
        except RuntimeError:
            pass
        else:
            raise AssertionError('successful normal restore was repeated')
        launch.assert_called_once()
        normal_launcher.terminate.assert_not_called()
        normal_launcher.kill.assert_not_called()
    # The fixture child may disappear between its children-list snapshot and
    # pidfd_open.  Reconcile its real launcher/namespace, rather than holding
    # all other resources just because that race raised ProcessLookupError.
    child = Mock()
    child.fixture_init, child.fixture_init_start, child.fixture_expected = 12345, '100', 'Xvfb'
    child.poll.return_value, child.wait.return_value = None, 143
    with patch.object(routes, 'process_start', side_effect=['100', FileNotFoundError()]), \
         patch.object(routes.Path, 'read_text', return_value='54321'), \
         patch.object(routes.os, 'pidfd_open', side_effect=ProcessLookupError()):
        routes.stop_owned(child, 1)
    assert child.wait.called and child not in routes.HELD_PROCESSES

    child.wait.reset_mock()
    with patch.object(routes, 'process_start', side_effect=['100', FileNotFoundError()]), \
         patch.object(routes.Path, 'read_text', side_effect=['54321', FileNotFoundError()]), \
         patch.object(routes.os, 'pidfd_open', return_value=91), \
         patch.object(routes.os, 'close') as close:
        routes.stop_owned(child, 1)
    assert child.wait.called and child not in routes.HELD_PROCESSES
    close.assert_called_once_with(91)

    # procfs may report ESRCH as ProcessLookupError at the namespace stat or
    # children-list boundary too, not only at pidfd_open or the child stat.
    child.wait.reset_mock()
    child.poll.return_value = 0
    with patch.object(routes, 'process_start', side_effect=['100', ProcessLookupError()]):
        routes.stop_owned(child, 1)
    assert child.wait.called and child not in routes.HELD_PROCESSES

    child.wait.reset_mock()
    child.poll.return_value = None
    with patch.object(routes, 'process_start', side_effect=['100', ProcessLookupError(), ProcessLookupError()]), \
         patch.object(routes.Path, 'read_text', side_effect=ProcessLookupError()):
        routes.stop_owned(child, 1)
    assert child.wait.called and child not in routes.HELD_PROCESSES

    child.wait.reset_mock()
    with patch.object(routes, 'process_start', side_effect=['100', '100']), \
         patch.object(routes.Path, 'read_text', side_effect=ProcessLookupError()):
        try:
            routes.stop_owned(child, 1)
        except RuntimeError:
            pass
        else:
            raise AssertionError('live namespace with unknown children was not held')
    assert not child.wait.called and child in routes.HELD_PROCESSES
    routes.HELD_PROCESSES.remove(child)  # Synthetic object only.

    child.wait.reset_mock()
    with patch.object(routes, 'process_start', side_effect=['100', '100']), \
         patch.object(routes.Path, 'read_text', return_value='54321'), \
         patch.object(routes.os, 'pidfd_open', side_effect=ProcessLookupError()):
        try:
            routes.stop_owned(child, 0)
        except RuntimeError:
            pass
        else:
            raise AssertionError('live sandbox init was not held')
    assert child.wait.called and child in routes.HELD_PROCESSES
    routes.HELD_PROCESSES.remove(child)  # Synthetic object only.
    ready = {'phase': 'idle', 'external_audio': {'phase': 'idle'},
             'budget': {'allowed': False}}
    with patch.object(desktop_dots_trial, 'public_setup_snapshot', return_value=ready), \
         patch.object(desktop_dots_trial, 'public_status', return_value={'state': 'active'}), \
         patch.object(desktop_dots_trial, 'pactl', return_value=[]), \
         patch.object(desktop_dots_trial, 'audio_restored', return_value=True):
        public = _public_snapshot()
        assert public['console_state'] == 'active'
    REGRESSION_CACHE.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='check-', dir=REGRESSION_CACHE) as work:
        path = Path(work) / 'result.json'
        result = execute(path, fail_preflight)
        assert result['status'] == 'preflight-error' and result['error_type'] == 'RuntimeError'
        assert validate_result(json.loads(path.read_text(encoding='utf-8')))
        original = path.read_bytes()
        assert b'not retained in output' not in original
        try:
            execute(path, fail_preflight)
        except FileExistsError:
            pass
        else:
            raise AssertionError('existing result overwritten')
        assert path.read_bytes() == original
        active = execute(Path(work) / 'active.json', lambda: {
            'target': {'window': '0x1', 'pid': 44, 'start_ticks': 123,
                       'x': 0, 'y': 0, 'width': 641, 'height': 968},
            'profile_window_and_singleton_match': True, 'public': public})
        assert active['status'] == 'preflight-blocked'
        assert 'host-audio-or-setup-not-idle' in active['blockers']
        assert validate_result(active)
        for bad in (dict(active, blockers=['unrelated-reason']),
                    dict(active, blockers=list(UNIMPLEMENTED_BLOCKERS)),
                    dict(active, status='completed', real_isolated_launch=True)):
            try:
                validate_result(bad)
            except ValueError:
                pass
            else:
                raise AssertionError('incoherent blocked or unverified success accepted')
    print('PASS: private capture and stop state, owned exit race, public preflight, exclusive result')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument('--execute', action='store_true')
    modes.add_argument('--validate-result', type=Path)
    modes.add_argument('--check-preflight-regressions', action='store_true')
    parser.add_argument('--result', type=Path)
    args = parser.parse_args()
    if args.execute:
        if args.result is None:
            parser.error('--execute requires --result')
        try:
            result = execute(args.result)
        except OSError as exc:
            print('result creation/write failed:', type(exc).__name__, file=sys.stderr)
            return 2
        print(json.dumps(result, ensure_ascii=False))
        return 2  # This candidate intentionally has no real-session supervisor.
    if args.result is not None:
        parser.error('--result is only for --execute')
    if args.check_preflight_regressions:
        check_regressions()
        return 0
    try:
        result = json.loads(args.validate_result.read_text(encoding='utf-8'))
        validate_result(result)
    except (OSError, ValueError, TypeError) as exc:
        print('invalid result:', type(exc).__name__, file=sys.stderr)
        return 1
    print('PASS: result is a coherent blocked preflight; no real isolation is claimed')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
