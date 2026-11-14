#!/usr/bin/env python3
"""Small X11 UI adapter for the observed ChatGPT desktop window.

Coordinates must come from a current local screenshot, not a guessed layout.
This does not start a DenwaMate API trial or claim speech/UX success.
"""
import argparse
import ctypes as C
import ctypes.util
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import time

OUTPUT = Path('/home/user/_temp/DenwaMate/runs/desktop-dots-automation')


def stamp():
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds')


def text(*args):
    return subprocess.check_output(args, text=True, timeout=5)


def inspect(window, pid, ticks):
    stat = Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()
    if int(stat[19]) != ticks or os.path.basename(os.readlink(f'/proc/{pid}/exe')) != 'ChatGPT':
        raise RuntimeError('target process changed')
    props = text('xprop', '-id', hex(window), '_NET_WM_PID', 'WM_CLASS')
    found = re.search(r'_NET_WM_PID\(CARDINAL\) = (\d+)', props)
    if not found or int(found[1]) != pid or '"Chatgpt"' not in props:
        raise RuntimeError('target window changed')
    info = text('xwininfo', '-id', hex(window))
    if 'Map State: IsViewable' not in info:
        raise RuntimeError('target window is not visible')
    fields = {}
    for key, label in (('x', 'Absolute upper-left X'), ('y', 'Absolute upper-left Y'),
                       ('width', 'Width'), ('height', 'Height')):
        match = re.search(r'\b' + re.escape(label) + r':\s*(-?\d+)', info)
        if not match:
            raise RuntimeError('window geometry unavailable')
        fields[key] = int(match[1])
    return {'window': hex(window), 'pid': pid, 'start_ticks': ticks, **fields}


def active():
    match = re.search(r'window id # (0x[0-9a-f]+)', text('xprop', '-root', '_NET_ACTIVE_WINDOW'))
    return int(match[1], 16) if match else None


class ClientMessage(C.Structure):
    _fields_ = [('type', C.c_int), ('serial', C.c_ulong), ('send_event', C.c_int),
                ('display', C.c_void_p), ('window', C.c_ulong),
                ('message_type', C.c_ulong), ('format', C.c_int), ('data', C.c_long * 5)]


class XEvent(C.Union):
    _fields_ = [('client', ClientMessage), ('pad', C.c_long * 24)]


def point(window, pid, ticks, x, y, size, press):
    info = inspect(window, pid, ticks)
    if (info['width'], info['height']) != tuple(size):
        raise RuntimeError('layout size changed; take a fresh screenshot')
    if not 0 <= x < info['width'] or not 0 <= y < info['height']:
        raise ValueError('click outside target window')
    lib = C.CDLL(ctypes.util.find_library('X11'))
    xt = C.CDLL(ctypes.util.find_library('Xtst'))
    lib.XOpenDisplay.argtypes = [C.c_char_p]; lib.XOpenDisplay.restype = C.c_void_p
    lib.XDefaultRootWindow.argtypes = [C.c_void_p]; lib.XDefaultRootWindow.restype = C.c_ulong
    lib.XInternAtom.argtypes = [C.c_void_p, C.c_char_p, C.c_int]; lib.XInternAtom.restype = C.c_ulong
    lib.XSendEvent.argtypes = [C.c_void_p, C.c_ulong, C.c_int, C.c_long, C.POINTER(XEvent)]
    lib.XFlush.argtypes = [C.c_void_p]
    lib.XSync.argtypes = [C.c_void_p, C.c_int]
    lib.XCloseDisplay.argtypes = [C.c_void_p]
    xt.XTestFakeMotionEvent.argtypes = [C.c_void_p, C.c_int, C.c_int, C.c_int, C.c_ulong]
    xt.XTestFakeButtonEvent.argtypes = [C.c_void_p, C.c_uint, C.c_int, C.c_ulong]
    display = lib.XOpenDisplay(None)
    if not display:
        raise RuntimeError('X11 display unavailable')
    button_down = False
    try:
        if active() != window:
            event = XEvent()
            event.client.type = 33
            event.client.send_event = 1
            event.client.display = display
            event.client.window = window
            event.client.message_type = lib.XInternAtom(display, b'_NET_ACTIVE_WINDOW', 0)
            event.client.format = 32
            event.client.data[0] = 2
            lib.XSendEvent(display, lib.XDefaultRootWindow(display), 0, (1 << 19) | (1 << 20), C.byref(event))
            lib.XFlush(display)
            deadline = time.monotonic() + 2
            while active() != window:
                if time.monotonic() >= deadline:
                    raise RuntimeError('target did not become active')
                time.sleep(.02)
        if inspect(window, pid, ticks) != info or active() != window:
            raise RuntimeError('target changed before click')
        if not xt.XTestFakeMotionEvent(display, -1, info['x'] + x, info['y'] + y, 0):
            raise RuntimeError('pointer operation failed')
        lib.XSync(display, 0)
        if press:
            if inspect(window, pid, ticks) != info or active() != window:
                raise RuntimeError('target changed after pointer motion')
            if not xt.XTestFakeButtonEvent(display, 1, 1, 0):
                raise RuntimeError('button press failed')
            button_down = True
            if not xt.XTestFakeButtonEvent(display, 1, 0, 0):
                raise RuntimeError('button release failed')
            button_down = False
        lib.XSync(display, 0)
        return {**info, 'action': 'click' if press else 'hover', 'relative': [x, y], 'at': stamp()}
    finally:
        if button_down:
            xt.XTestFakeButtonEvent(display, 1, 0, 0)
            lib.XSync(display, 0)
        lib.XCloseDisplay(display)


def paste_text(window, pid, ticks, value, size):
    """Paste one non-secret test line; never read clipboard or send a message."""
    if (not isinstance(value, str) or not 1 <= len(value) <= 1000 or
            any(ord(char) < 32 for char in value) or re.search(r'\bsk-', value)):
        raise ValueError('one bounded non-secret line required')
    info = inspect(window, pid, ticks)
    if (info['width'], info['height']) != tuple(size) or active() != window:
        raise RuntimeError('active target/layout changed; inspect the current input first')
    # Deliberately do not read or restore potentially private clipboard/history.
    subprocess.run(['qdbus6', 'org.kde.klipper', '/klipper',
                    'org.kde.klipper.klipper.setClipboardContents', value],
                   check=True, timeout=5, stdout=subprocess.DEVNULL)
    lib = C.CDLL(ctypes.util.find_library('X11'))
    xt = C.CDLL(ctypes.util.find_library('Xtst'))
    lib.XOpenDisplay.argtypes = [C.c_char_p]; lib.XOpenDisplay.restype = C.c_void_p
    lib.XStringToKeysym.argtypes = [C.c_char_p]; lib.XStringToKeysym.restype = C.c_ulong
    lib.XKeysymToKeycode.argtypes = [C.c_void_p, C.c_ulong]; lib.XKeysymToKeycode.restype = C.c_ubyte
    lib.XSync.argtypes = [C.c_void_p, C.c_int]
    lib.XCloseDisplay.argtypes = [C.c_void_p]
    xt.XTestFakeKeyEvent.argtypes = [C.c_void_p, C.c_uint, C.c_int, C.c_ulong]
    display = lib.XOpenDisplay(None)
    if not display:
        raise RuntimeError('X11 display unavailable')
    down = []
    try:
        keys = [lib.XKeysymToKeycode(display, lib.XStringToKeysym(name))
                for name in (b'Control_L', b'v')]
        if not all(keys) or inspect(window, pid, ticks) != info or active() != window:
            raise RuntimeError('keyboard/target changed before paste')
        for key in keys:
            if inspect(window, pid, ticks) != info or active() != window:
                raise RuntimeError('target changed during paste')
            if not xt.XTestFakeKeyEvent(display, key, 1, 0):
                raise RuntimeError('key press failed')
            down.append(key)
        for key in reversed(keys):
            if not xt.XTestFakeKeyEvent(display, key, 0, 0):
                raise RuntimeError('key release failed')
            down.remove(key)
        lib.XSync(display, 0)
        return {**info, 'action': 'paste', 'characters': len(value),
                'clipboard_replaced': True, 'message_sent': False, 'at': stamp()}
    finally:
        for key in reversed(down):
            xt.XTestFakeKeyEvent(display, key, 0, 0)
        lib.XSync(display, 0)
        lib.XCloseDisplay(display)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--window', type=lambda s: int(s, 0), required=True)
    p.add_argument('--pid', type=int, required=True)
    p.add_argument('--start-ticks', type=int, required=True)
    group = p.add_mutually_exclusive_group(required=True)
    group.add_argument('--inspect', action='store_true')
    group.add_argument('--capture', metavar='NAME')
    group.add_argument('--click', nargs=2, type=int)
    group.add_argument('--hover', nargs=2, type=int)
    group.add_argument('--paste-text', metavar='NON_SECRET_LINE')
    p.add_argument('--size', nargs=2, type=int)
    args = p.parse_args()
    info = inspect(args.window, args.pid, args.start_ticks)
    if args.paste_text is not None:
        if args.size is None:
            p.error('paste requires the observed --size')
        result = paste_text(args.window, args.pid, args.start_ticks, args.paste_text, args.size)
    elif args.click or args.hover:
        if args.size is None:
            p.error('pointer operations require the observed --size')
        result = point(args.window, args.pid, args.start_ticks, *(args.click or args.hover), args.size, bool(args.click))
    elif args.capture:
        if not re.fullmatch(r'[a-z0-9-]+\.png', args.capture) or active() != args.window:
            raise RuntimeError('capture name/active target mismatch')
        OUTPUT.mkdir(parents=True, exist_ok=True, mode=0o700)
        target = OUTPUT / args.capture
        if target.exists():
            raise RuntimeError('capture exists; do not overwrite historical images')
        subprocess.run(['spectacle', '-b', '-n', '-a', '-o', str(target)], check=True, timeout=20)
        os.chmod(target, 0o600)
        result = {**info, 'action': 'capture', 'path': str(target), 'at': stamp()}
    else:
        result = {**info, 'action': 'inspect', 'at': stamp()}
    print(json.dumps(result, ensure_ascii=False))


if __name__ == '__main__':
    main()
