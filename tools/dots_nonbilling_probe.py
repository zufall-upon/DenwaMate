#!/usr/bin/env python3
"""One bounded Dots audio-path probe using an isolated desktop route.

The optional direct-only mode never starts the loopback test connector. The
normal mode is separate from 8767's real, billable start-test and may repeat
the greeting once directly only if no caller activity was observed. Neither
mode opens a physical microphone or PC-wide monitor. Not a conversation test.
"""
import argparse
import array
import csv
import hashlib
import heapq
import io
import json
import math
import os
from pathlib import Path
import re
import signal
import socket
import stat
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
import wave

from websockets.sync.client import connect

import check_api_setup
import check_poc as lab
import desktop_dots_trial as dt
import poc_server as app
from live_transport import BoundedWebSocketTransport
from speech_media import anchors, correlation


PORT = 18767
RUN = Path('/home/user/_temp/DenwaMate/runs/dots-input-receipt-20261112')
GREETING_SHA = '088413610fab93e2ea3f8110ef2925d20c00e3bf07c5892144af172b783f164d'
VOICE_REFERENCE = dt.IMAGES / 'dots-input-receipt-20261112-voice.png'
ACCOUNT_REFERENCE = dt.IMAGES / 'dots-input-receipt-20261112-account-menu.png'
MENU_REFERENCE = dt.IMAGES / 'settings-navigation-microphone-menu-20261112.png'
HOME_REFERENCE = dt.IMAGES / 'dots-input-receipt-20261112-home.png'
SIDEBAR_REFERENCE = dt.IMAGES / 'dots-input-receipt-20261112-sidebar-loaded.png'


def pcm_values(data):
    result = array.array('h', data[:len(data) // 2 * 2])
    if sys.byteorder != 'little':
        result.byteswap()
    return result


def greeting_scores(data, reference):
    """Coarse diagnostic only; a low score cannot exclude echo or loss."""
    samples = pcm_values(data)
    expected = [frame for _, frame in anchors(reference)]
    best = [0.0] * len(expected)
    for start in range(0, max(0, len(samples) - 159), 40):
        frame = samples[start:start + 160]
        if max(map(abs, frame), default=0) < 500:
            continue
        for n, pattern in enumerate(expected):
            best[n] = max(best[n], correlation(pattern, frame))
    return best


class IncrementalEcho:
    """The same anchor/phase oracle, without rescanning the growing recording."""
    def __init__(self, reference):
        self.patterns = [frame for _, frame in anchors(reference)]
        self.best = [0.0] * len(self.patterns)
        self.next_start = 0

    def observe(self, data):
        samples = pcm_values(data)
        while self.next_start + 160 <= len(samples):
            frame = samples[self.next_start:self.next_start + 160]
            self.next_start += 40
            if max(map(abs, frame), default=0) >= 500:
                for n, pattern in enumerate(self.patterns):
                    self.best[n] = max(self.best[n], correlation(pattern, frame))
        return self.best


def same_region(image, reference, rect):
    return dt.region_matches(image, reference, rect)


def require_original_mic_page(owner):
    """The saved reference is an actual screenshot of this same window today."""
    image = owner.camera()
    original = dt.QImage(str(VOICE_REFERENCE))
    if not (same_region(image, original, (360, 76, 70, 34)) and
            same_region(image, original, (430, 262, 160, 28))):
        raise RuntimeError('original-app-microphone-not-confirmed')
    owner.result['app_mic_original'] = 'default'
    return image


def microphone_option(image):
    """Locate a unique explicit device label from the actual dropdown pixels."""
    crop = image.copy(349, 290, 250, 260).scaled(750, 780)
    data = dt.QByteArray()
    buffer = dt.QBuffer(data)
    buffer.open(dt.QIODevice.OpenModeFlag.WriteOnly)
    crop.save(buffer, 'PNG')
    buffer.close()
    result = subprocess.run(['tesseract', 'stdin', 'stdout', '--psm', '6', 'tsv'],
                            input=bytes(data), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            check=True, timeout=5)
    words = []
    for row in csv.DictReader(io.StringIO(result.stdout.decode()), delimiter='\t'):
        word = ''.join(ch for ch in row['text'].lower() if ch.isalnum())
        if word:
            words.append((word, 349 + int(row['left']) / 3, 290 + int(row['top']) / 3,
                          int(row['width']) / 3, int(row['height']) / 3))
    # A label can be wrapped; restrict the combined words to a small visual row.
    matches = []
    for word, x, y, width, height in words:
        if 'denwamate' not in word:
            continue
        nearby = [item for item in words if y - 3 <= item[2] <= y + 32]
        label = ''.join(item[0] for item in nearby)
        if 'denwamatedotsmicrophone' in label:
            matches.append((round(x + width / 2), round(y + height / 2)))
    if len(matches) != 1:
        raise RuntimeError('app-microphone-not-selectable')
    return matches[0]


def selected_check_visible(image, option_y):
    """Compare the real checkmark, not just the device label or field change."""
    ref = dt.QImage(str(MENU_REFERENCE))
    if image.isNull() or ref.isNull():
        return False
    width, height = 16, 16
    for y in range(max(292, option_y - 18), min(image.height() - height, option_y + 10)):
        for x in range(550, 599):
            good = 0
            for dy in range(height):
                for dx in range(width):
                    a, b = image.pixelColor(x + dx, y + dy), ref.pixelColor(560 + dx, 305 + dy)
                    good += max(abs(a.red()-b.red()), abs(a.green()-b.green()), abs(a.blue()-b.blue())) <= 24
            if good / (width * height) >= .97:
                return True
    return False


def selected_mic_button(image):
    """Locate the selected field after its longer label changes the layout."""
    crop = image.copy(395, 200, 215, 280).scaled(645, 840)
    data = dt.QByteArray()
    buffer = dt.QBuffer(data)
    buffer.open(dt.QIODevice.OpenModeFlag.WriteOnly)
    crop.save(buffer, 'PNG')
    buffer.close()
    result = subprocess.run(['tesseract', 'stdin', 'stdout', '--psm', '6', 'tsv'],
                            input=bytes(data), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            check=True, timeout=5)
    matches = []
    for row in csv.DictReader(io.StringIO(result.stdout.decode()), delimiter='\t'):
        label = ''.join(ch for ch in row['text'].lower() if ch.isalnum())
        if label.startswith('denwamatedotsmicro'):
            matches.append((round(395 + (int(row['left']) + int(row['width']) / 2) / 3),
                            round(200 + (int(row['top']) + int(row['height']) / 2) / 3)))
    if len(matches) != 1:
        raise RuntimeError('selected-microphone-field-unavailable')
    return matches[0]


def default_mic_option(image, button_y):
    """Find the observed Japanese default label at its actual translated position."""
    ref = dt.QImage(str(MENU_REFERENCE))
    width, height = 118, 16
    for y in range(max(0, button_y + 22), min(image.height() - height, button_y + 36)):
        for x in range(350, 393):
            good = 0
            for dy in range(height):
                for dx in range(width):
                    a, b = image.pixelColor(x + dx, y + dy), ref.pixelColor(360 + dx, 305 + dy)
                    good += max(abs(a.red()-b.red()), abs(a.green()-b.green()), abs(a.blue()-b.blue())) <= 24
            if good / (width * height) >= .97:
                return x + 40, y + height // 2
    raise RuntimeError('original-app-microphone-item-unavailable')


def unavailable_default_mic_button(image):
    """Locate the displayed default after the selected device disappeared."""
    ref = dt.QImage(str(VOICE_REFERENCE))
    if image.isNull() or ref.isNull() or image.size() != ref.size():
        raise RuntimeError('unavailable-microphone-field-unconfirmed')
    matches = []
    for y in range(220, 481):
        good = 0
        for dy in range(28):
            for dx in range(160):
                a, b = image.pixelColor(430 + dx, y + dy), ref.pixelColor(430 + dx, 262 + dy)
                good += max(abs(a.red() - b.red()), abs(a.green() - b.green()), abs(a.blue() - b.blue())) <= 24
        if good / (160 * 28) >= .97:
            matches.append(y)
    if len(matches) != 1:
        raise RuntimeError('unavailable-microphone-field-unconfirmed')
    return 510, matches[0] + 14


def dots_conversation_visible(image):
    # The phone control alone also appears in other conversations. Match the
    # fixed Dots title from the previously inspected real window as well.
    return (dt.phone_visible(image) and
            same_region(image, dt.QImage(str(dt.IDLE)), (325, 160, 38, 17)))


def return_to_dots(owner):
    owner.click(26, 70)
    deadline = time.monotonic() + 8
    home = dt.QImage(str(HOME_REFERENCE))
    while True:
        image = owner.camera()
        # Leaving settings can restore the same Dots conversation directly,
        # rather than the home view. Do not mistake it for an unknown page.
        if dots_conversation_visible(image):
            return
        # The home greeting rotates; identify the stable mode and composer
        # controls instead of requiring the previous greeting text.
        if (same_region(image, home, (232, 58, 222, 34)) and
                same_region(image, home, (80, 407, 300, 44))):
            break
        if time.monotonic() >= deadline:
            raise RuntimeError('dots-conversation-not-confirmed')
    owner.click(87, 18)
    deadline = time.monotonic() + 8
    while not same_region(owner.camera(), dt.QImage(str(SIDEBAR_REFERENCE)), (68, 130, 85, 25)):
        if time.monotonic() >= deadline:
            raise RuntimeError('dots-conversation-not-confirmed')
    owner.click(108, 143)
    deadline = time.monotonic() + 8
    while not dt.phone_visible(owner.camera()):
        if time.monotonic() >= deadline:
            raise RuntimeError('dots-conversation-not-confirmed')
    owner.click(87, 18)
    deadline = time.monotonic() + 8
    while not dots_conversation_visible(owner.camera()):
        if time.monotonic() >= deadline:
            raise RuntimeError('dots-conversation-not-confirmed')


def await_explicit_mic_selection(owner, devices, mic, caller, original):
    """Select only the unique OCR-labelled mic and verify its actual checkmark."""
    sources = dt.pactl(['list', 'sources'])
    matches = [s for s in sources if (s.get('properties') or {}).get('device.description') ==
               'DenwaMate_Dots_microphone']
    if len(matches) != 1 or matches[0].get('name') != devices['mic']:
        raise RuntimeError('app-microphone-not-selectable')
    owner.verify_devices(devices, mic, caller)
    if dt.chatgpt_recorders():
        raise RuntimeError('unexpected-desktop-recording-before-call')
    owner.app_mic_selection_attempted = True  # Must precede any possible click.
    owner.click(510, 276)
    menu = owner.camera()
    x, y = microphone_option(menu)
    owner.event('app-mic-option-located', x=x, y=y)
    owner.click(x, y)
    selected = owner.camera()
    owner.app_mic_selected = selected
    if same_region(selected, original, (430, 262, 160, 28)):
        raise RuntimeError('app-microphone-selection-unconfirmed')
    button_x, button_y = selected_mic_button(selected)
    owner.click(button_x, button_y)
    checked = owner.camera()
    _, checked_y = microphone_option(checked)
    if not selected_check_visible(checked, checked_y):
        raise RuntimeError('app-microphone-selection-unconfirmed')
    owner.event('app-mic-selection-confirmed', source=devices['mic'], option_y=checked_y)
    owner.result['app_mic_selection'] = {'observed': 'dedicated', 'option_y': checked_y}
    owner.click(button_x, button_y)  # Close the dropdown before navigating away.
    return_to_dots(owner)
    owner.verify_devices(devices, mic, caller)


def restore_app_mic(owner):
    """Restore only the original observed default; never choose an unknown item."""
    if not getattr(owner, 'app_mic_selection_attempted', False):
        return
    # The screenshot references are from this window and were inspected before
    # the run. Do not click through a changed menu or a changed app selection.
    if not same_region(owner.camera(), dt.QImage(str(VOICE_REFERENCE)), (360, 76, 70, 34)):
        owner.click(26, 942)
        deadline = time.monotonic() + 8
        while not same_region(owner.camera(), dt.QImage(str(ACCOUNT_REFERENCE)), (60, 864, 70, 24)):
            if time.monotonic() >= deadline:
                raise RuntimeError('account-menu-changed')
        owner.click(98, 876)
        deadline = time.monotonic() + 8
        while True:
            image = owner.camera()
            if same_region(image, dt.QImage(str(VOICE_REFERENCE)), (60, 60, 65, 25)):
                break
            if time.monotonic() >= deadline:
                raise RuntimeError('settings-page-unavailable')
        owner.click(108, 471)
    deadline = time.monotonic() + 8
    while True:
        image = owner.camera()
        if same_region(image, dt.QImage(str(VOICE_REFERENCE)), (360, 76, 70, 34)):
            break
        if time.monotonic() >= deadline:
            raise RuntimeError('voice-settings-unavailable')
    original = dt.QImage(str(VOICE_REFERENCE))
    is_default = same_region(image, original, (430, 262, 160, 28))
    selected = getattr(owner, 'app_mic_selected', None)
    if is_default:
        button_x, button_y = 510, 276
    else:
        try:
            button_x, button_y = selected_mic_button(image)
        except RuntimeError:
            # On the observed post-hangup path, the owned virtual mic may have
            # already been unloaded. The UI displays a shifted default fallback,
            # but has not actually selected it. Do not overwrite another device.
            mic_name = (getattr(owner, 'audio_devices', None) or {}).get('mic')
            if (not isinstance(mic_name, str) or not re.fullmatch(r'dm_dots_[0-9a-f]{32}_mic', mic_name) or
                    any(row.get('name') == mic_name for row in dt.pactl(['list', 'sources']))):
                raise RuntimeError('app-microphone-changed-externally') from None
            button_x, button_y = unavailable_default_mic_button(image)
        else:
            if selected is not None and not same_region(image, selected, (403, 327, 203, 27)):
                raise RuntimeError('app-microphone-changed-externally')
    try:
        default_x, default_y = default_mic_option(image, button_y)
    except RuntimeError:
        owner.click(button_x, button_y)
        image = owner.camera()
        default_x, default_y = default_mic_option(image, button_y)
    owner.click(default_x, default_y)
    image = owner.camera()
    if not same_region(image, original, (430, 262, 160, 28)):
        raise RuntimeError('original-app-microphone-restore-unconfirmed')
    owner.click(510, 276)
    menu = owner.camera()
    _, default_y = default_mic_option(menu, 276)
    if not selected_check_visible(menu, default_y):
        raise RuntimeError('original-app-microphone-restore-unconfirmed')
    owner.click(510, 276)
    owner.result['app_mic_restored'] = True
    owner.event('app-mic-restored', value='default')


def verify_return_isolation(devices, expected, adapter, direct, direct_identity=None):
    sinks = [s for s in dt.pactl(['list', 'sinks']) if s.get('name') == devices['return']]
    if len(sinks) != 1 or dt.ExternalAudio._device_identity(sinks[0]) != expected:
        raise RuntimeError('return-sink-changed')
    for row in dt.pactl(['list', 'sink-inputs']):
        if row.get('sink') != expected['index']:
            continue
        props = row.get('properties') or {}
        pid = props.get('application.process.id')
        if not isinstance(pid, str) or not pid.isdigit():
            raise RuntimeError('foreign-return-input')
        if direct is not None and int(pid) == direct.pid:
            if direct_identity is not None and (props.get('application.process.binary') != 'pacat' or
                    dt.ExternalAudio._process_identity(pid) != direct_identity):
                raise RuntimeError('direct-process-changed')
            continue
        stat = Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()
        if adapter is None or int(stat[1]) != adapter.pid or props.get('application.process.binary') != 'pacat':
            raise RuntimeError('foreign-return-input')


def input_waveform_score(caller_pcm, frames):
    """Compare loud loopback frames to the dedicated caller recording."""
    candidates = sorted(frames, key=lambda frame: sum(x*x for x in frame), reverse=True)[:3]
    caller = pcm_values(caller_pcm)
    best = 0.0
    for frame in candidates:
        if len(frame) != 160 or max(map(abs, frame), default=0) < 500:
            continue
        # Screen every possible phase using a small subset, then evaluate full
        # frames at the best candidate offsets. Coarse 8-sample stepping alone
        # can miss an identical waveform with a different PCM frame phase.
        subset = range(0, 160, 20)
        finalists = []
        for start in range(max(0, len(caller)-159)):
            dot = sum(frame[i] * caller[start+i] for i in subset)
            energy = sum(caller[start+i] ** 2 for i in subset)
            if energy:
                item = (dot / math.sqrt(energy), start)
                if len(finalists) < 64:
                    heapq.heappush(finalists, item)
                elif item > finalists[0]:
                    heapq.heapreplace(finalists, item)
        for _, start in finalists:
            best = max(best, correlation(frame, caller[start:start+160]))
    return best


SAFE_FAILURE_CODES = frozenset({
    'original-app-microphone-not-confirmed', 'app-microphone-selection-unconfirmed',
    'app-microphone-not-selectable', 'dots-conversation-not-confirmed',
    'unexpected-desktop-recording-before-call', 'call-or-baseline-unavailable',
    'dedicated-capture-unavailable', 'process-instance-changed',
    'ambiguous-playback-identity', 'playback-state-not-stable',
    'recording-or-process-changed', 'playback-candidates-changed',
    'other-playback-state-changed', 'dedicated-sink-not-isolated',
    'selected-playback-state-changed', 'call-output-ambiguous',
    'call-output-not-stable-or-correlated', 'playback-changed-before-route',
    'dedicated-sink-not-empty', 'public-candidate-mismatch',
    'audio-identity-or-isolation-changed', 'dedicated-recorders-not-ready',
    'multiple-desktop-captures', 'desktop-process-not-owned',
    'dedicated-capture-ended', 'baseline-process-unavailable',
    'dedicated-monitor-unavailable', 'dedicated-recorders-unavailable',
    'dedicated-monitor-changed', 'dedicated-recorder-exited',
    'dedicated-recorder-source-changed', 'dedicated-microphone-muted',
    'dots-call-ui-lost', 'desktop-or-dedicated-sink-not-idle',
})


def record_safe_failure(result, error):
    # Only fixed, locally defined codes may be persisted; arbitrary exception
    # contents can include credentials or other private process data.
    if type(error) is RuntimeError and len(error.args) == 1:
        code = error.args[0]
        if isinstance(code, str) and code in SAFE_FAILURE_CODES:
            result['blocked_reason'] = code


def recover_owned_audio_once(server, token, on_attempt=lambda: None, *, detached_audio=None):
    """Reconcile the same setup owner's journal under its current port guard."""
    setup = server.setup
    with setup.lock:
        if detached_audio is None:
            audio, audio_owner = setup.audio, setup.audio_owner
        else:
            if (setup.audio is not None or setup.audio_owner is not None or
                    getattr(setup, '_probe_deferred_audio', None) is not detached_audio or
                    getattr(setup, '_probe_deferred_owner', None) != token):
                raise ValueError('recovery handoff changed')
            audio, audio_owner = detached_audio, token
        if (not isinstance(token, str) or not token or not isinstance(audio, dt.ExternalAudio) or
                audio_owner != token or
                setup.phase not in {'idle', 'finished'} or audio.phase != 'unconfirmed'):
            raise ValueError('recovery owner or state unconfirmed')
        with audio.lock:
            if not audio.path.exists() or not isinstance(audio.record, dict):
                raise ValueError('recovery journal unavailable')
            # Compare the exact durable record to the same owner's state before
            # recover reloads it. Never substitute a second ExternalAudio.
            fd = os.open(audio.path, os.O_RDONLY | os.O_NOFOLLOW)
            try:
                metadata = os.fstat(fd)
                if (not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != os.getuid() or
                        metadata.st_mode & 0o077 or metadata.st_size > 65536):
                    raise ValueError('unsafe recovery journal')
                with os.fdopen(fd, 'r', closefd=False) as journal:
                    durable = json.load(journal)
            finally:
                os.close(fd)
            if durable != audio.record or durable.get('adapter_pending'):
                raise ValueError('recovery journal changed')
            modules = audio._inventory()
            owned_sinks, owned_sources = set(), set()
            internal_monitor = remap_owner = None
            entries = durable.get('attempts')
            if not isinstance(entries, list):
                raise ValueError('recovery attempts unavailable')
            for entry in entries:
                matches = audio._matching_modules(modules, entry['spec'])
                if not matches and audio._owned_module_absent(entry, modules):
                    continue
                if (len(matches) != 1 or str(matches[0]['index']) != entry.get('id') or
                        not isinstance(entry.get('devices'), list) or
                        audio._module_devices(entry, matches[0]['index']) != entry['devices']):
                    raise ValueError('recovery identity changed')
                if entry['spec'][0] == 'module-null-sink':
                    owned_sinks.add(entry['devices'][0]['index'])
                    owned_sources.add(entry['devices'][1]['index'])
                    if entry['devices'][0]['name'] == durable['prefix'] + '_return':
                        internal_monitor = entry['devices'][1]['index']
                elif entry['spec'][0] == 'module-remap-source':
                    owned_sources.add(entry['devices'][0]['index'])
                    remap_owner = matches[0]['index']
                else:
                    raise ValueError('recovery module unavailable')
            streams, outputs = audio._routing_streams()
            if any(row['sink'] in owned_sinks for row in streams):
                raise ValueError('recovery streams unavailable')
            # The remapped microphone itself may own one internal return-monitor
            # capture. All other streams using an owned device prevent recovery.
            internal = [row for row in outputs if row['source'] == internal_monitor]
            props = internal[0].get('properties') if len(internal) == 1 else None
            allowed_internal = (len(internal) == 1 and type(internal[0].get('index')) is int and
                                audio._owner_matches(internal[0].get('owner_module'), remap_owner) and
                                isinstance(props, dict) and
                                props.get('media.name') == 'DenwaMate_Dots_microphone input' and
                                props.get('application.process.id') is None and
                                props.get('application.process.binary') is None)
            for row in outputs:
                if row['source'] in owned_sources and not (row in internal and allowed_internal):
                    raise ValueError('recovery source in use')
            on_attempt()
            audio.recover()  # Only after all guards, on the same owned object.
            recovered = audio.phase == 'idle' and not audio.path.exists()
            if recovered and detached_audio is None:
                # Disconnect must not call release again on an idle, cleared
                # journal: release without a record deliberately refuses.
                setup.audio_owner = None
            return recovered


def recover_after_server_shutdown(server, token, audio, port, on_attempt):
    """Hold the former server's port and recheck its detached owner's journal."""
    setup = server.setup
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as port_guard:
        port_guard.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        port_guard.bind(('127.0.0.1', port))
        # A bound but non-listening SO_REUSEADDR socket need not exclude a
        # second binder. Listening makes this handoff exclusive until recovery.
        port_guard.listen(1)
        with setup.lock:
            if (setup.audio is not None or setup.audio_owner is not None or
                    getattr(setup, '_probe_deferred_audio', None) is not audio or
                    getattr(setup, '_probe_deferred_owner', None) != token or
                    setup.phase not in {'idle', 'finished'} or
                    (setup.thread is not None and setup.thread.is_alive())):
                raise ValueError('recovery handoff changed')
        # shutdown() closes the listener, but existing websocket handlers may
        # still run. Keep audio detached from their setup for the entire retry.
        return recover_owned_audio_once(server, token, on_attempt, detached_audio=audio)


class DirectOnlyComplete(Exception):
    """Internal control flow: the local test connector must not be started."""


def observe_direct_only(owner, devices, mic, caller, returned, reference_route, selected,
                        greeting, reference, call_started):
    """Send the verified existing WAV once and observe only dedicated devices."""
    owner.verify_route(reference_route, selected, devices, mic, caller, 'before-direct')
    if not owner.verify_meters():
        raise RuntimeError('dedicated-recorders-not-ready')
    if next(s for s in dt.pactl(['list', 'sources']) if s['name'] == devices['mic']).get('mute') is not False:
        raise RuntimeError('dedicated-microphone-muted')
    image = owner.camera()
    if not dt.hangup_visible(image) or dt.timer_text(image) is None:
        raise RuntimeError('dots-call-ui-lost')
    if time.monotonic() - call_started >= 60:
        raise RuntimeError('controller-elapsed-limit')
    if hashlib.sha256(greeting.read_bytes()).hexdigest() != GREETING_SHA:
        raise RuntimeError('greeting-identity-changed')
    owner.verify_route(reference_route, selected, devices, mic, caller, 'immediately-before-direct')
    verify_return_isolation(devices, returned, None, None)
    # Count the intent before spawning so an ambiguous spawn cannot be replayed.
    owner.result['direct_greeting_sends'] = 1
    owner.direct = subprocess.Popen(['pacat', '--playback', '--file-format=wav',
                                     '--device=' + devices['return'], str(greeting)],
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    direct = owner.direct
    direct_identity = dt.ExternalAudio._process_identity(direct.pid)
    if not direct_identity or direct_identity['binary'] != 'pacat':
        raise RuntimeError('direct-process-changed')
    owner.result['direct_process'] = direct_identity
    owner.result['direct_return_device'] = returned
    started = time.monotonic()
    owner.event('direct-greeting-start', reason='prior-content-unassessed', sha256=GREETING_SHA)
    echo, inactivity = IncrementalEcho(reference), dt.InactivityWatch(started)
    attached = None
    next_image = started
    outcome = 'direct-observation-timeout'
    while time.monotonic() - started < 12:
        now = time.monotonic()
        owner.verify_route(reference_route, selected, devices, mic, caller)
        if not owner.verify_meters():
            raise RuntimeError('dedicated-recorders-not-ready')
        if next(s for s in dt.pactl(['list', 'sources']) if s['name'] == devices['mic']).get('mute') is not False:
            raise RuntimeError('dedicated-microphone-muted')
        verify_return_isolation(devices, returned, None, direct, direct_identity)
        inputs = [r for r in dt.pactl(['list', 'sink-inputs']) if r.get('sink') == returned['index']]
        if inputs:
            if len(inputs) != 1:
                raise RuntimeError('foreign-return-input')
            row = inputs[0]
            identity = (row.get('index'), dt.ExternalAudio._fingerprint(row))
            if (type(identity[0]) is not int or not str(identity[1].get('object.serial', '')).isdigit() or
                    row.get('mute') is not False or row.get('corked') is not False or
                    (attached is not None and identity != attached)):
                raise RuntimeError('direct-stream-changed')
            attached = identity
            owner.result['direct_stream'] = {'index': identity[0], **identity[1]}
        elif attached is not None and direct.poll() is None:
            raise RuntimeError('direct-stream-disappeared')
        if now >= next_image:
            image = owner.camera()
            if not dt.hangup_visible(image) or dt.timer_text(image) is None:
                raise RuntimeError('dots-call-ui-lost')
            next_image = now + 2
        inbound, outbound = [m.snapshot() for m in owner.meters]
        with owner.meters[0].lock:
            observed = bytes(owner.meters[0].data)
        scores = echo.observe(observed)
        if sum(x > .9 for x in scores) >= 2:
            owner.event('possible-audio-echo', anchor_scores=[round(x, 4) for x in scores])
            outcome = 'possible-audio-echo'
            break
        if inactivity.observe(now, inbound['last'], outbound['last'], 'running', 'active') == 'stop':
            outcome = 'no-audio-activity-18s'
            break
        if now - call_started >= 60:
            outcome = 'controller-elapsed-limit'
            break
        code = direct.poll()
        if code not in (None, 0):
            outcome = 'direct-playback-failed'
            break
        if code is None and now - started >= 9:
            outcome = 'direct-playback-delay'
            break
        if now - started >= 10:
            outcome = ('direct-caller-activity-content-unassessed' if attached and code == 0 and
                       inbound['last'] is not None and inbound['last'] >= started else
                       'direct-content-unassessed' if attached and code == 0 else
                       'direct-playback-unconfirmed')
            break
        time.sleep(.25)
    owner.result['direct_stream_observed'] = attached is not None
    owner.result['caller_meter'] = owner.meters[0].snapshot()
    owner.result['return_meter'] = owner.meters[1].snapshot()
    return outcome


def run(args):
    if args.window != 0x100000d or args.pid != 2705517 or args.start_ticks != 18801945 or args.size != [641, 968]:
        raise ValueError('observed desktop identity and geometry are required')
    run_dir = getattr(args, 'run_dir', None) or RUN
    if getattr(args, 'run_dir', None) is not None and (
            run_dir.parent != dt.RUNS or not re.fullmatch(
                r'dots-input-receipt-[a-z0-9]+(?:-[a-z0-9]+)*', run_dir.name)):
        raise ValueError('new input-receipt run directory under the runs directory required')
    if run_dir.exists():
        raise ValueError('single-use run already exists')
    greeting = lab.ROOT / 'fixtures/greeting.wav'
    if hashlib.sha256(greeting.read_bytes()).hexdigest() != GREETING_SHA:
        raise ValueError('greeting identity changed')
    with wave.open(str(greeting), 'rb') as wav:
        if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) != (1, 2, 8000):
            raise ValueError('greeting format changed')
        greeting_pcm = wav.readframes(wav.getnframes())
        reference = pcm_values(greeting_pcm)
    run_dir.mkdir(mode=0o700)
    owner = object.__new__(dt.Trial)
    owner.args, owner.output_dir, owner.image_prefix = args, run_dir, run_dir.name
    owner.image_counter, owner.called, owner.meters = 0, False, []
    owner.target_process, owner.meter_sources = None, {}
    owner.app_mic_selection_attempted, owner.app_mic_selected = False, None
    owner.direct = None
    owner.result = {'started_at': dt.stamp(), 'events': [], 'api_start_calls': 0,
                    'local_test_start_calls': 0, 'quality': 'not-evaluated',
                    'paid_8767_start_test': False, 'comparison': 'not-evaluated',
                    'direct_greeting_sends': 0,
                    'mode': 'direct-only' if getattr(args, 'direct_only', False) else 'normal-probe',
                    'greeting_fixture': {'sha256': GREETING_SHA, 'channels': 1,
                                         'sample_width_bytes': 2, 'rate_hz': 8000,
                                         'frames': len(greeting_pcm) // 2}}
    owner.ws = owner.token = None
    live = mock = server = server_thread = adapter = console = direct = None
    caller = None
    outcome = 'not-started'
    failures = []
    stage = 'desktop-preflight'
    caller_pcm = return_pcm = b''
    frames = []
    greeting_done = None
    defer_unconfirmed_audio = False
    deferred_audio = None
    release_failed = status_failed = False
    def interrupted(_signum, _frame):
        raise InterruptedError('probe interrupted')
    previous_sigterm = signal.signal(signal.SIGTERM, interrupted)
    try:
        if not dt.audio_restored():
            raise RuntimeError('initial audio state is not restored')
        original_mic_page = require_original_mic_page(owner)
        stage = 'local-test-server'
        if not getattr(args, 'direct_only', False):
            live = app.LoopbackLiveServer()
            # MockLiveTransport normally produces a continuous tone. This probe
            # suppresses it: Rust's existing greeting is the only played speech.
            live.engine.produce = lambda: live.engine.stop.wait()
            def connector(**options):
                if options.get('api_key') != 'synthetic-key':
                    raise ValueError('fixture key only')
                owner.event('loopback-connector', host='127.0.0.1', port=live.port)
                ai = app.OpenAILiveAdapter.connect_local(f'ws://127.0.0.1:{live.port}/v1/live/sessions')
                ai.transport = BoundedWebSocketTransport(ai.transport)
                return ai
        else:
            def connector(**_options):
                raise RuntimeError('direct-only connector must never start')
        mock = app.Console(run_dir)
        store = SimpleNamespace(exists=lambda: False, close=lambda: None)
        server = app.run_server(mock, PORT, setup_connector=connector, setup_key_store=store)
        server.setup.budget_ledger = SimpleNamespace(snapshot=lambda: {'allowed': False})
        server_thread = threading.Thread(target=server.serve_forever, daemon=True)
        server_thread.start()
        origin = f'http://127.0.0.1:{PORT}'
        owner.ws = connect(f'ws://127.0.0.1:{PORT}/setup', origin=origin, proxy=None,
                           open_timeout=3, close_timeout=1)
        ready = json.loads(owner.ws.recv(timeout=3))
        owner.token = ready['token']
        if ready['phase'] != 'idle' or not ready['test_backend'] or ready['key_state'] != 'not_saved':
            raise RuntimeError('nonbilling connector/fixture identity changed')
        stage = 'audio-prepare'
        prepared = owner.action('audio-prepare')
        devices = prepared['external_audio']['devices']
        sources = dt.pactl(['list', 'sources'])
        mic_row = next(s for s in sources if s['name'] == devices['mic'])
        mic = dt.ExternalAudio._device_identity(mic_row)
        owner.result['expected_app_mic'] = {key: mic[key] for key in
                                            ('name', 'index', 'serial', 'owner_module')}
        caller = dt.ExternalAudio._device_identity(next(s for s in dt.pactl(['list', 'sinks'])
                                                        if s['name'] == devices['caller']))
        returned = dt.ExternalAudio._device_identity(next(s for s in dt.pactl(['list', 'sinks'])
                                                          if s['name'] == devices['return']))
        owner.verify_devices(devices, mic, caller)
        if mic_row.get('mute') is not False or dt.chatgpt_recorders():
            raise RuntimeError('dedicated input not isolated')
        stage = 'app-microphone-selection'
        await_explicit_mic_selection(owner, devices, mic, caller, original_mic_page)
        before = owner.sample_streams('before-start')
        if before['captures'] or any(r.get('sink') == caller['index'] for r in dt.pactl(['list', 'sink-inputs'])):
            raise RuntimeError('desktop-or-dedicated-sink-not-idle')
        if not dt.phone_visible(owner.camera()):
            raise RuntimeError('Dots start control changed')
        stage = 'dots-connect'
        owner.called = True
        owner.click(613, 120)
        owner.event('dots-start')
        deadline = time.monotonic() + 15
        call_started = time.monotonic()
        timer = timer_at = None
        next_image = 0
        samples = []
        while time.monotonic() < deadline:
            samples.append(owner.sample_streams('call', timer=timer, expected_mic=mic))
            owner.verify_devices(devices, mic, caller)
            if timer_at is not None and time.monotonic() - timer_at >= .8:
                break
            if time.monotonic() >= next_image:
                image = owner.camera()
                observed = dt.timer_text(image) if dt.hangup_visible(image) else None
                if observed is not None and timer is None:
                    timer, timer_at = observed, time.monotonic()
                    owner.event('dots-timer', value=timer)
                elif timer is not None and observed is None:
                    raise RuntimeError('dots-call-ui-lost')
                next_image = time.monotonic() + .4
            time.sleep(.15)
        if timer is None or timer_at is None or time.monotonic() - timer_at < .8:
            raise RuntimeError('Dots call timer not observed')
        stage = 'isolated-route'
        route_reference, selected = owner.select_call_output(before, samples, devices, mic, caller)
        owner.result['app_mic_recording'] = route_reference['captures'][0]
        owner.start_meters(devices)
        owner.bind_meter_sources(devices)
        deadline = time.monotonic() + 5
        while True:
            owner.verify_route(route_reference, selected, devices, mic, caller, 'before-prepare')
            if owner.verify_meters():
                owner.event('dedicated-recorders-confirmed', monitors=owner.meter_sources)
                break
            if time.monotonic() >= deadline:
                raise RuntimeError('dedicated-recorders-not-ready')
            time.sleep(.2)
        if getattr(args, 'direct_only', False):
            stage = 'direct-only-observation'
            outcome = observe_direct_only(owner, devices, mic, caller, returned, route_reference,
                                          selected, greeting, reference, call_started)
            with owner.meters[0].lock:
                caller_pcm = bytes(owner.meters[0].data)
            with owner.meters[1].lock:
                return_pcm = bytes(owner.meters[1].data)
            raise DirectOnlyComplete()
        config = check_api_setup.settings(source='external-pcm', external_audio_consent=True,
                                           backend='client', backend_model='', backend_consent=False,
                                           elapsed=45, usage=60, nonbilling_fixed_greeting=True)
        stage = 'local-test-prepare'
        owner.action('prepare', dict(config))
        # Check the captured per-call mode, not the subsequently edited UI data.
        config.update(source='phone-free', external_audio_consent=False)
        captured = server.setup.prepared
        if (captured is None or captured[2] is not connector or
                captured[0].incoming_caller_source != 'external-pcm' or
                captured[0].incoming_external_consent is not True or
                captured[0].incoming_managed_audio is not False or
                captured[0].incoming_fixed_test_greeting is not True):
            raise RuntimeError('captured test mode changed')
        stage = 'local-test-start'
        owner.result['local_test_start_calls'] = 1
        owner.action('start-test')
        lab.wait_for(lambda: server.setup.current is not None and
                     getattr(server.setup.current, 'local_caller', None) is not None, 15,
                     'local caller unavailable')
        console = server.setup.current
        if console.caller_source != 'external-pcm':
            raise RuntimeError('captured caller source differs')
        stage = 'pcm-bridge'
        adapter = subprocess.Popen([sys.executable, '-B', str(Path(dt.__file__).with_name('external_pcm_bridge.py')),
                                    '--port', str(PORT), '--capture-target', devices['caller'] + '.monitor',
                                    '--playback-target', devices['return'], '--max-seconds', '40',
                                    '--execute', '--confirm-audio'], stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL)
        lab.wait_for(lambda: console.call is not None or adapter.poll() is not None, 15, 'local call unavailable')
        if console.call is None or adapter.poll() is not None:
            raise RuntimeError('adapter or local admission failed')
        stage = 'bounded-observation'
        start = time.monotonic()
        inactivity = dt.InactivityWatch(start)
        echo = IncrementalEcho(reference)
        next_image = start + 2
        direct_started = None
        while time.monotonic() - start < 32:
            if adapter.poll() is not None or server.setup.snapshot()['phase'] == 'finished':
                raise RuntimeError('probe path stopped unexpectedly')
            try:
                owner.verify_route(route_reference, selected, devices, mic, caller)
                if not owner.verify_meters():
                    raise RuntimeError('dedicated-recorders-not-ready')
                if next(s for s in dt.pactl(['list', 'sources']) if s['name'] == devices['mic']).get('mute') is not False:
                    raise RuntimeError('dedicated-microphone-muted')
                verify_return_isolation(devices, returned, adapter, direct)
                if time.monotonic() >= next_image:
                    image = owner.camera()
                    if not dt.hangup_visible(image) or dt.timer_text(image) is None:
                        raise RuntimeError('dots-call-ui-lost')
                    next_image = time.monotonic() + 2
            except Exception as error:
                record_safe_failure(owner.result, error)
                outcome = 'audio-identity-or-isolation-changed'
                break
            counts = dict(console.local_caller.external_counts)
            if counts.get('input_overflow', 0) or counts.get('output_overflow', 0):
                outcome = 'bounded-audio-queue-pressure'
                break
            if counts.get('input_stale', 0) + counts.get('output_stale', 0) > 15:
                outcome = 'accumulated-audio-delay'
                break
            media = lab.send_control(console.resources['control_port'], 'MEDIA')
            if greeting_done is None and 'greeting_done=true' in media:
                greeting_done = time.monotonic()
                owner.event('greeting-finished-by-rust', elapsed=round(greeting_done-start, 3))
            inbound, outbound = [m.snapshot() for m in owner.meters]
            with owner.meters[0].lock:
                observed = bytes(owner.meters[0].data)
            scores = echo.observe(observed)
            if sum(x > .9 for x in scores) >= 2:
                owner.event('possible-audio-echo', anchor_scores=[round(x, 4) for x in scores])
                outcome = 'possible-audio-echo'
                break
            if inactivity.observe(time.monotonic(), inbound['last'], outbound['last'], 'running', 'active') == 'stop':
                outcome = 'no-audio-activity-18s'
                break
            if time.monotonic() - call_started >= 60:
                outcome = 'controller-elapsed-limit'
                break
            if direct is not None and direct.poll() not in (None, 0):
                outcome = 'direct-playback-failed'
                break
            if greeting_done is not None and time.monotonic() - greeting_done >= 12 and direct_started is None:
                # Activity cannot establish content. If anything was observed,
                # do not claim no response and do not send a second greeting.
                if inbound['last'] is not None and inbound['last'] >= greeting_done:
                    outcome = 'caller-activity-content-unassessed'
                    break
                if not counts.get('output_forwarded') or outbound['peak'] < 500:
                    outcome = 'normal-path-send-unconfirmed'
                    break
                owner.verify_route(route_reference, selected, devices, mic, caller, 'before-direct')
                verify_return_isolation(devices, returned, adapter, None)
                owner.result['direct_greeting_sends'] = 1
                direct = subprocess.Popen(['pacat', '--playback', '--file-format=wav',
                                           '--device=' + devices['return'], str(greeting)],
                                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                direct_started = time.monotonic()
                owner.event('direct-greeting-start', reason='no-caller-activity-observed',
                            sha256=GREETING_SHA)
            if direct_started is not None and time.monotonic() - direct_started >= 9:
                if direct.poll() != 0:
                    outcome = 'direct-playback-unconfirmed'
                elif inbound['last'] is not None and inbound['last'] >= direct_started:
                    outcome = 'direct-caller-activity-content-unassessed'
                else:
                    outcome = 'no-caller-activity-observed-on-either-path'
                break
            time.sleep(.25)
        else:
            outcome = 'bounded-observation-timeout'
        owner.result['counts'] = dict(console.local_caller.external_counts)
        owner.result['greeting_done_observed'] = greeting_done is not None
        owner.result['caller_meter'] = owner.meters[0].snapshot()
        owner.result['return_meter'] = owner.meters[1].snapshot()
        with owner.meters[0].lock:
            caller_pcm = bytes(owner.meters[0].data)
        with owner.meters[1].lock:
            return_pcm = bytes(owner.meters[1].data)
        frames = list(live.engine.inputs)
    except DirectOnlyComplete:
        pass
    except Exception as error:
        owner.result['failure_class'] = type(error).__name__
        owner.result['failure_stage'] = stage
        record_safe_failure(owner.result, error)
        owner.event('probe-failed', stage=stage)
        outcome = 'failed'
    finally:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        if owner.direct is not None:
            direct = owner.direct
        # Stop an in-flight direct repeat before any potentially slow cleanup.
        if direct is not None:
            try:
                if direct.poll() is None:
                    direct.terminate()
                owner.result['direct_exit'] = direct.wait(timeout=3)
            except Exception:
                failures.append('direct-playback')
        # Gate Local/Rust, collect owned recorders and hang up Dots before
        # restoring the app selection or releasing virtual devices/defaults.
        if owner.ws is not None:
            try:
                current = owner.action('status')
                if current['phase'] in {'prepared', 'starting', 'running'}:
                    owner.action('cancel')
                deadline = time.monotonic() + 25
                while current['phase'] not in {'idle', 'finished'} and time.monotonic() < deadline:
                    time.sleep(.2); current = owner.action('status')
                owner.result['runner'] = current.get('result')
                if current['phase'] not in {'idle', 'finished'}:
                    failures.append('runner')
            except Exception:
                failures.append('runner')
        if adapter is not None:
            try:
                if adapter.poll() is None:
                    adapter.send_signal(signal.SIGINT)
                owner.result['adapter_exit'] = adapter.wait(timeout=8)
            except subprocess.TimeoutExpired:
                failures.append('adapter-timeout')
                try: adapter.kill(); adapter.wait(timeout=3)
                except Exception: failures.append('adapter-reap')
            except Exception:
                failures.append('adapter')
        try:
            owner.stop_meters()
        except Exception:
            failures.append('meters')
        owner.hangup_dots()
        if owner.result.get('ui_hangup_unconfirmed') or owner.result.get('desktop_cleanup_unconfirmed'):
            failures.append('dots-hangup')
        try:
            restore_app_mic(owner)
        except Exception:
            owner.result['app_mic_restored'] = False
            failures.append('app-mic-restore')
        if owner.ws is not None:
            try:
                current = owner.action('status')
            except Exception:
                current = None
                status_failed = True
                failures.append('audio-status')
                owner.result['audio_release'] = 'not-attempted'
            if current is not None and current['external_audio']['phase'] != 'idle':
                try:
                    owner.action('audio-release')
                    owner.result['audio_release'] = 'succeeded'
                except Exception as error:
                    release_failed = True
                    failures.append('audio-release')
                    owner.result['audio_release'] = 'failed'
                    owner.result['audio_release_failure_class'] = type(error).__name__
            elif current is not None:
                owner.result['audio_release'] = 'already-idle'
            if release_failed:
                owner.result['audio_recovery'] = {'attempted': False, 'status': 'refused'}
                owner.result['audio_recovery_after_shutdown'] = {'attempted': False, 'status': 'not-attempted'}
                try:
                    if server is None:
                        raise ValueError('recovery server unavailable')
                    # The helper raises before recover if ownership, journal,
                    # module/device identity or stream isolation is uncertain.
                    def recovery_attempted():
                        owner.result['audio_recovery'] = {'attempted': True, 'status': 'unconfirmed'}
                    recovered = recover_owned_audio_once(server, owner.token, recovery_attempted)
                    owner.result['audio_recovery'] = {'attempted': True,
                                                       'status': 'succeeded' if recovered else 'unconfirmed'}
                except Exception as error:
                    owner.result['audio_recovery']['failure_class'] = type(error).__name__
            try:
                owner.result['final_audio_phase'] = owner.action('status')['external_audio']['phase']
            except Exception:
                owner.result['final_audio_phase'] = 'unconfirmed'
                status_failed = True
                if 'audio-status' not in failures:
                    failures.append('audio-status')
            owner.result['audio_phase_before_shutdown'] = owner.result['final_audio_phase']
            if release_failed or status_failed:
                # TrialSetup.disconnected/close normally retry release. Once
                # this bounded recovery was refused or left unconfirmed, keep
                # its journal rather than silently retrying during shutdown.
                try:
                    setup = server.setup
                    with setup.lock:
                        if (isinstance(owner.token, str) and owner.token and
                                setup.audio_owner == owner.token and setup.audio.phase != 'idle' and
                                setup.phase in {'idle', 'finished'} and
                                (setup.thread is None or not setup.thread.is_alive()) and
                                not hasattr(setup, '_probe_deferred_audio')):
                            # Detach before closing the socket, so neither its
                            # disconnect nor another setup token can retry it.
                            deferred_audio = setup.audio
                            setup._probe_deferred_audio = deferred_audio
                            setup._probe_deferred_owner = owner.token
                            setup.audio = None
                            setup.audio_owner = None
                            defer_unconfirmed_audio = True
                            owner.result['audio_cleanup_deferred'] = True
                except Exception:
                    failures.append('audio-cleanup-handoff')
            try:
                owner.ws.close()
            except Exception:
                failures.append('setup-socket')
        if server is not None:
            try:
                server.shutdown()
                owner.result['test_server_shutdown'] = 'succeeded'
            except Exception:
                failures.append('test-server')
                owner.result['test_server_shutdown'] = 'failed'
            finally:
                if server_thread:
                    try:
                        server_thread.join(timeout=3)
                        if server_thread.is_alive() and 'test-server' not in failures:
                            failures.append('test-server')
                            owner.result['test_server_shutdown'] = 'unconfirmed'
                    except Exception:
                        if 'test-server' not in failures:
                            failures.append('test-server')
                        owner.result['test_server_shutdown'] = 'unconfirmed'
            # A successful join above already checked is_alive(); do not make
            # a second unchecked thread query while persisting cleanup results.
            server_stopped = (owner.result.get('test_server_shutdown') == 'succeeded' and
                              server_thread is not None)
            if defer_unconfirmed_audio and server_stopped:
                try:
                    setup = server.setup
                    with setup.lock:
                        if (setup.audio is not None or setup.audio_owner is not None or
                                getattr(setup, '_probe_deferred_audio', None) is not deferred_audio or
                                getattr(setup, '_probe_deferred_owner', None) != owner.token):
                            raise ValueError('recovery handoff changed')
                except Exception:
                    failures.append('audio-cleanup-handoff')
                    server_stopped = False
            if release_failed:
                after = owner.result['audio_recovery_after_shutdown']
                if owner.result['audio_recovery']['attempted']:
                    after['status'] = 'not-attempted-prior-recovery'
                elif not defer_unconfirmed_audio:
                    after['status'] = 'not-attempted-handoff-unconfirmed'
                elif not server_stopped:
                    after['status'] = 'not-attempted-server-unconfirmed'
                else:
                    after['status'] = 'refused'
                    try:
                        def post_shutdown_attempted():
                            after.update(attempted=True, status='unconfirmed')
                        recovered = recover_after_server_shutdown(
                            server, owner.token, deferred_audio, PORT, post_shutdown_attempted)
                        after['status'] = 'succeeded' if recovered else 'unconfirmed'
                    except Exception as error:
                        if after['attempted']:
                            after['status'] = 'failed'
                        after['failure_class'] = type(error).__name__
                if after['status'] in {'refused', 'failed', 'unconfirmed'}:
                    failures.append('audio-recovery-after-shutdown')
            if defer_unconfirmed_audio:
                owner.result['final_audio_phase'] = deferred_audio.phase if server_stopped else 'unconfirmed'
        if mock is not None:
            try: mock.close()
            except Exception: failures.append('mock')
        if live is not None:
            try: live.close()
            except Exception: failures.append('loopback')
        try: owner.result['audio_restored'] = (dt.audio_restored() and not any(
            s.get('name', '').startswith('dm_dots_') for s in dt.pactl(['list', 'sinks'])) and
            (not (release_failed or status_failed) or owner.result.get('final_audio_phase') == 'idle') and
            (deferred_audio is None or (deferred_audio.phase == 'idle' and not deferred_audio.path.exists())))
        except Exception: owner.result['audio_restored'] = False
        # Signal analysis is deliberately after gating, hangup and device
        # release: expensive correlations must not delay an abnormal stop.
        if caller_pcm and return_pcm:
            try:
                owner.result['caller_greeting_anchor_scores'] = [round(x, 4) for x in greeting_scores(caller_pcm, reference)]
                owner.result['return_greeting_anchor_scores'] = [round(x, 4) for x in greeting_scores(return_pcm, reference)]
                if sum(x > .9 for x in owner.result['caller_greeting_anchor_scores']) >= 2:
                    outcome = 'possible-audio-echo'
                if frames:
                    with wave.open(str(run_dir / 'loopback-input.wav'), 'wb') as wav:
                        wav.setnchannels(1); wav.setsampwidth(2); wav.setframerate(8000)
                        wav.writeframes(b''.join(data for _, data in frames))
                    os.chmod(run_dir / 'loopback-input.wav', 0o600)
                    post = [pcm_values(data) for stamp, data in frames if greeting_done is not None and stamp > greeting_done]
                    owner.result['loopback_after_greeting_peak'] = max((max(map(abs, data), default=0) for data in post), default=0)
                    owner.result['loopback_after_greeting_frames'] = len(post)
                    owner.result['caller_to_loopback_waveform_score'] = round(input_waveform_score(caller_pcm, post), 4)
            except Exception:
                failures.append('signal-analysis')
        owner.result.update(outcome=outcome, cleanup_errors=failures, ended_at=dt.stamp())
        with (run_dir / 'result.json').open('x', encoding='utf-8') as result:
            json.dump(owner.result, result, ensure_ascii=False, indent=2)
        os.chmod(run_dir / 'result.json', 0o600)
        signal.signal(signal.SIGTERM, previous_sigterm)
    print(json.dumps({'result': str(run_dir / 'result.json'), 'outcome': outcome,
                      'audio_restored': owner.result['audio_restored'], 'cleanup_errors': failures,
                      'api_start_calls': 0, 'quality': 'not-evaluated'}, ensure_ascii=False))
    return 0 if outcome in {'caller-activity-content-unassessed', 'direct-caller-activity-content-unassessed',
                            'direct-content-unassessed',
                            'no-caller-activity-observed-on-either-path'} and not failures and owner.result['audio_restored'] else 2


def check_return_to_dots_regression():
    """Use the actual rejected image and retained home path without a call."""
    from unittest.mock import patch
    from PyQt6.QtGui import QColor, QPainter

    images = dt.IMAGES
    direct = dt.QImage(str(images / 'dots-input-receipt-paced-20261112-image-006.png'))
    home = dt.QImage(str(images / 'dots-input-receipt-paced-20261112-home.png'))
    sidebar = dt.QImage(str(images / 'dots-input-receipt-paced-20261112-sidebar.png'))
    sidebar_dots = dt.QImage(str(images / 'dots-input-receipt-paced-20261112-conversation.png'))
    assert dots_conversation_visible(direct) and not dots_conversation_visible(home)

    class Owner:
        def __init__(self, frames):
            self.frames, self.clicks = iter(frames), []
        def click(self, x, y):
            self.clicks.append((x, y))
        def camera(self):
            return next(self.frames)

    owner = Owner([direct])
    return_to_dots(owner)
    assert owner.clicks == [(26, 70)]
    owner = Owner([home, sidebar, sidebar_dots, direct])
    return_to_dots(owner)
    assert owner.clicks == [(26, 70), (87, 18), (108, 143), (87, 18)]

    missing_title = direct.copy()
    painter = QPainter(missing_title)
    painter.fillRect(325, 160, 38, 17, QColor('white'))
    painter.end()
    assert dt.phone_visible(missing_title) and not dots_conversation_visible(missing_title)
    owner = Owner([missing_title])
    with patch.object(time, 'monotonic', side_effect=[0, 9]):
        try:
            return_to_dots(owner)
        except RuntimeError as error:
            assert str(error) == 'dots-conversation-not-confirmed'
        else:
            raise AssertionError('a phone control without the Dots title was accepted')
    assert owner.clicks == [(26, 70)]


def check_missing_mic_restoration():
    """Replay the real post-trial screenshots without clicking or using audio."""
    from unittest.mock import patch

    def image(name):
        result = dt.QImage(str(dt.IMAGES / name))
        assert not result.isNull(), name
        return result
    unavailable = image('dots-live-trial11-normal-risk-20261113-image-037.png')
    selected = image('dots-live-trial11-normal-risk-20261113-image-002.png')
    selected_menu = image('dots-live-trial11-normal-risk-20261113-image-003.png')
    menu = image('dots-live-trial11-risk-mic-menu-20261113.png')
    restored = image('dots-live-trial11-risk-mic-restored-20261113.png')
    checked = image('dots-live-trial11-risk-mic-restored-check-20261113.png')
    assert unavailable_default_mic_button(unavailable) == (510, 404)
    try:
        unavailable_default_mic_button(selected)
    except RuntimeError:
        pass
    else:
        raise AssertionError('a selected non-default device looked like the unavailable fallback')

    class Owner:
        app_mic_selection_attempted = True
        app_mic_selected = selected
        audio_devices = {'mic': 'dm_dots_' + 'a' * 32 + '_mic'}
        def __init__(self, frames):
            self.frames, self.clicks, self.result, self.events = iter(frames), [], {}, []
        def camera(self): return next(self.frames)
        def click(self, x, y): self.clicks.append((x, y))
        def event(self, kind, **values): self.events.append((kind, values))

    owner = Owner([unavailable, unavailable, menu, restored, checked])
    with patch.object(dt, 'pactl', return_value=[]):
        restore_app_mic(owner)
    assert owner.clicks == [(510, 404), (400, 441), (510, 276), (510, 276)]
    assert owner.result['app_mic_restored'] is True
    owner = Owner([selected, selected, selected_menu, restored, checked])
    with patch.object(dt, 'pactl') as inventory:
        restore_app_mic(owner)
    inventory.assert_not_called()
    assert owner.clicks == [(496, 342), (424, 378), (510, 276), (510, 276)]
    assert owner.result['app_mic_restored'] is True
    owner = Owner([unavailable, unavailable])
    with patch.object(dt, 'pactl', return_value=[{'name': owner.audio_devices['mic']}]):
        try:
            restore_app_mic(owner)
        except RuntimeError as error:
            assert str(error) == 'app-microphone-changed-externally'
        else:
            raise AssertionError('an existing selected device was overwritten')
    assert owner.clicks == []


def check_hangup_failure_cleanup():
    """Exercise the probe's actual finally block without any desktop/audio IO."""
    import io
    import tempfile
    from contextlib import ExitStack
    from unittest.mock import MagicMock, Mock, patch
    from api_setup import TrialSetup

    args = SimpleNamespace(window=0x100000d, pid=2705517, start_ticks=18801945, size=[641, 968])
    state = {'called': False, 'alive': True}
    target = MagicMock()
    target.exists.return_value = False
    saved = []

    class SavedResult(io.StringIO):
        def close(self):
            saved.append(self.getvalue())
            super().close()

    target.__truediv__.return_value.open.side_effect = lambda *a, **k: SavedResult()
    server = Mock()

    class SetupSocket:
        action = None
        def send(self, raw):
            self.action = json.loads(raw)['action']
        def recv(self, timeout):
            if self.action is None:
                return json.dumps({'phase': 'idle', 'test_backend': True,
                                   'key_state': 'not_saved', 'token': 'fixture-only'})
            return json.dumps({'action': self.action, 'ok': True, 'phase': 'idle',
                               'external_audio': {'phase': 'routed', 'devices': {
                                   'mic': 'fixture-mic', 'caller': 'fixture-caller',
                                   'return': 'fixture-return'}}})
        def close(self):
            if state.get('socket_close_failure'):
                raise OSError('fixture setup socket close')

    def click(_owner, x, y):
        state['called'] = True

    def recorders():
        return [{'source': 1}] if state['called'] and state['alive'] else []

    def terminate(pid, sig):
        assert (pid, sig) == (args.pid, signal.SIGTERM)
        state['alive'] = False

    clock = iter(range(1000))
    # /proc stat field 22 is index 19 after the closing parenthesis.
    stat = 'fixture) ' + ' '.join(['0'] * 19 + [str(args.start_ticks)])
    with ExitStack() as stack:
        for obj, name, value in (
                (sys.modules[__name__], 'RUN', target),
                (app, 'LoopbackLiveServer', Mock()), (app, 'Console', Mock()),
                (app, 'run_server', Mock(return_value=server)),
                (threading, 'Thread', Mock()),
                (sys.modules[__name__], 'connect', Mock(return_value=SetupSocket())),
                (sys.modules[__name__], 'require_original_mic_page', Mock(return_value='original')),
                (sys.modules[__name__], 'await_explicit_mic_selection', Mock()),
                (dt, 'audio_restored', Mock(return_value=True)),
                (dt, 'phone_visible', Mock(return_value=True)),
                (dt, 'pactl', Mock(side_effect=lambda kind:
                    [{'name': 'fixture-mic', 'index': 1, 'serial': '10', 'owner_module': 7,
                      'mute': False}] if kind == ['list', 'sources'] else
                    [{'name': 'fixture-caller', 'index': 2}, {'name': 'fixture-return', 'index': 3}]
                    if kind == ['list', 'sinks'] else [])),
                (dt, 'chatgpt_recorders', Mock(side_effect=recorders)),
                (dt.ExternalAudio, '_device_identity', Mock(side_effect=lambda row: row)),
                (dt.Trial, 'verify_devices', Mock()),
                (dt.Trial, 'sample_streams', Mock(return_value={'captures': []})),
                (dt.Trial, 'camera', Mock(side_effect=['idle', OSError('fixture timer image'),
                                                       OSError('fixture hangup image')])),
                (dt.Trial, 'click', click),
                (time, 'monotonic', Mock(side_effect=lambda: next(clock))),
                (time, 'sleep', Mock()), (os, 'chmod', Mock()),
                (Path, 'read_text', Mock(return_value=stat)),
                (os, 'readlink', Mock(return_value='/usr/lib/chatgpt/ChatGPT'))):
            stack.enter_context(patch.object(obj, name, value))
        kill = stack.enter_context(patch.object(os, 'kill', side_effect=terminate))
        stack.enter_context(patch('sys.stdout', new=io.StringIO()))
        threading.Thread.return_value.is_alive.return_value = False
        for error, expected in ((RuntimeError('playback-candidates-changed'), 'playback-candidates-changed'),
                                (OSError('private-example-not-for-results'), None)):
            state.update(called=False, alive=True)
            connect.return_value.action = None
            dt.Trial.camera.side_effect = ['idle', error, OSError('fixture hangup image')]
            kill.reset_mock()
            assert run(args) == 2  # Both failures remain failures.
            assert kill.call_args_list and not state['alive'], (
                'probe left its unchanged owned Dots process recording after a screenshot failure')
            result = json.loads(saved[-1])
            assert result.get('blocked_reason') == expected
            assert result['expected_app_mic'] == {'name': 'fixture-mic', 'index': 1,
                                                  'serial': '10', 'owner_module': 7}
            assert 'private-example-not-for-results' not in saved[-1]

        # A failed setup socket close must not skip server shutdown or the
        # result. A failing setup.close inside shutdown must not skip join.
        for socket_failure, shutdown_failure, still_alive in ((True, False, False),
                                                            (False, True, False),
                                                            (False, False, True)):
            state.update(called=False, alive=True, socket_close_failure=socket_failure)
            connect.return_value.action = None
            dt.Trial.camera.side_effect = ['idle', OSError('fixture timer image'),
                                          OSError('fixture hangup image')]
            server.reset_mock()
            server.shutdown.side_effect = RuntimeError('fixture shutdown') if shutdown_failure else None
            threading.Thread.return_value.reset_mock()
            threading.Thread.return_value.is_alive.return_value = still_alive
            assert run(args) == 2
            result = json.loads(saved[-1])
            assert server.shutdown.call_count == 1
            threading.Thread.return_value.join.assert_called_once_with(timeout=3)
            assert ('setup-socket' in result['cleanup_errors']) == socket_failure
            assert ('test-server' in result['cleanup_errors']) == (shutdown_failure or still_alive)
            assert result['outcome'] == 'failed'

        # Exercise direct-only dispatch through run(), not merely the parser:
        # the loopback Live server and local prepare/start must stay untouched.
        class FixtureMeter:
            def __init__(self):
                self.lock, self.data = threading.RLock(), bytearray()
        def fixture_meters(owner, _devices):
            owner.meters = [FixtureMeter(), FixtureMeter()]
        def fixture_direct(owner, *_args):
            owner.result['direct_greeting_sends'] = 1
            return 'direct-content-unassessed'
        def fixture_restore(owner):
            owner.result['app_mic_restored'] = True
        state.update(called=False, alive=True, socket_close_failure=False)
        connect.return_value.action = None
        clock = iter(range(1000))
        dt.Trial.camera.side_effect = None
        dt.Trial.camera.return_value = 'fixture-image'
        server.shutdown.side_effect = None
        threading.Thread.return_value.is_alive.return_value = False
        app.LoopbackLiveServer.reset_mock()
        args.direct_only = True
        with ExitStack() as direct_stack:
            for obj, name, value in (
                    (dt, 'hangup_visible', Mock(return_value=True)),
                    (dt, 'timer_text', Mock(return_value='00:00')),
                    (dt.Trial, 'select_call_output', Mock(return_value=({'captures': [{}]}, ('selected',)))),
                    (dt.Trial, 'start_meters', fixture_meters),
                    (dt.Trial, 'bind_meter_sources', Mock()),
                    (dt.Trial, 'verify_route', Mock()),
                    (dt.Trial, 'verify_meters', Mock(return_value=True)),
                    (dt.Trial, 'stop_meters', Mock()),
                    (dt.Trial, 'hangup_dots', Mock()),
                    (sys.modules[__name__], 'restore_app_mic', fixture_restore),
                    (sys.modules[__name__], 'observe_direct_only', fixture_direct)):
                direct_stack.enter_context(patch.object(obj, name, value))
            code = run(args)
            assert code == 0, json.loads(saved[-1])
        result = json.loads(saved[-1])
        assert result['local_test_start_calls'] == result['api_start_calls'] == 0
        assert result['direct_greeting_sends'] == 1 and result['app_mic_restored']
        assert not any(e.get('action') in {'prepare', 'start-test'} for e in result['events'])
        app.LoopbackLiveServer.assert_not_called()
        try:
            app.run_server.call_args.kwargs['setup_connector']()
        except RuntimeError:
            pass
        else:
            raise AssertionError('direct-only connector unexpectedly opened a path')
        args.direct_only = False

    # Exercise direct-process/return isolation without starting any audio IO.
    from itertools import count
    from threading import RLock
    direct_process = Mock(pid=321, poll=Mock(return_value=0))
    identity = {'pid': '321', 'binary': 'pacat', 'start': '1234'}
    return_sink = {'index': 21, 'name': 'fixture-return', 'owner_module': 4,
                   'properties': {'object.serial': '21'}}
    return_identity = dt.ExternalAudio._device_identity(return_sink)
    playback = {'index': 31, 'sink': 21, 'mute': False, 'corked': False,
                'properties': {'object.serial': '31', 'application.process.id': '321',
                               'application.process.binary': 'pacat'}}
    class DirectMeter:
        def __init__(self):
            self.lock, self.data = RLock(), bytearray()
        def snapshot(self):
            return {'first': None, 'last': None, 'peak': 0, 'bytes': 320}
    def direct_owner():
        return SimpleNamespace(result={'direct_greeting_sends': 0}, direct=None,
                               meters=[DirectMeter(), DirectMeter()], verify_route=Mock(),
                               verify_meters=Mock(return_value=True), camera=Mock(return_value='image'),
                               event=Mock())
    def direct_inventory(kind):
        return {('list', 'sinks'): [return_sink],
                ('list', 'sources'): [{'name': 'fixture-mic', 'mute': False}],
                ('list', 'sink-inputs'): [playback] if subprocess.Popen.called else []}[tuple(kind)]
    ticks = count(0, .5)
    owner = direct_owner()
    with ExitStack() as stack:
        for obj, name, value in (
                (subprocess, 'Popen', Mock(return_value=direct_process)),
                (dt, 'pactl', Mock(side_effect=direct_inventory)),
                (dt.ExternalAudio, '_process_identity', Mock(return_value=identity)),
                (dt, 'hangup_visible', Mock(return_value=True)),
                (dt, 'timer_text', Mock(return_value='00:01')),
                (sys.modules[__name__], 'IncrementalEcho', Mock(return_value=SimpleNamespace(observe=lambda _data: []))),
                (time, 'monotonic', Mock(side_effect=lambda: next(ticks))),
                (time, 'sleep', Mock())):
            stack.enter_context(patch.object(obj, name, value))
        assert observe_direct_only(owner, {'mic': 'fixture-mic', 'return': 'fixture-return'},
                                   {}, {}, return_identity, {}, (), lab.ROOT / 'fixtures/greeting.wav', [], 0) == 'direct-content-unassessed'
        assert owner.result['direct_greeting_sends'] == 1 and owner.result['direct_stream_observed'] is True
        subprocess.Popen.assert_called_once()
        playback['properties']['application.process.id'] = '322'
        try:
            verify_return_isolation({'return': 'fixture-return'}, return_identity, None, direct_process, identity)
        except RuntimeError as error:
            assert str(error) == 'foreign-return-input'
        else:
            raise AssertionError('foreign playback was accepted on the dedicated return')

    # A successful click can also leave the recording alive. The fallback must
    # wait for disappearance, but must never signal a reused process instance.
    for changed_instance in (False, True):
        state['alive'] = True
        owner = object.__new__(dt.Trial)
        owner.args, owner.called, owner.result = args, True, {'events': []}
        owner.camera, owner.click = Mock(return_value='connected'), Mock()
        observed_stat = stat if not changed_instance else 'fixture) ' + ' '.join(['0'] * 20)
        with patch.object(dt, 'hangup_visible', return_value=True), patch.object(
                dt, 'chatgpt_recorders', side_effect=recorders), patch.object(
                time, 'monotonic', side_effect=lambda: next(clock)), patch.object(
                time, 'sleep'), patch.object(Path, 'read_text', return_value=observed_stat), patch.object(
                os, 'readlink', return_value='/usr/lib/chatgpt/ChatGPT'), patch.object(
                os, 'kill', side_effect=terminate) as kill:
            owner.hangup_dots()
        assert owner.click.call_args.args == (546, 183)
        if changed_instance:
            assert not kill.called and state['alive'] and owner.result['desktop_cleanup_unconfirmed']
        else:
            assert kill.call_count == 1 and not state['alive']
            assert not owner.result.get('desktop_cleanup_unconfirmed')

    # Model an unload that took effect but whose reply was lost. The next
    # release is the real TrialSetup.close path, not a fabricated final status.
    prefix = 'dm_dots_' + 'a' * 32
    spec = ['module-null-sink', 'sink_name=' + prefix + '_caller',
            'sink_properties=device.description=DenwaMate_Dots_caller']
    physical = 'alsa_input.pci-0000_c8_00.6.analog-stereo'
    speaker = 'alsa_output.pci-0000_c8_00.6.analog-stereo'

    def device(index, name, module):
        return {'index': index, 'name': name, 'owner_module': module,
                'properties': {'object.serial': str(index)}, 'mute': False}

    class FakeAudio(dt.ExternalAudio):
        def __init__(self, path):
            super().__init__(path)
            caller = device(101, prefix + '_caller', 1)
            caller['monitor_source'] = 201
            monitor = device(201, prefix + '_caller.monitor', 1)
            self.sinks = [device(7, speaker, 70), caller, device(102, 'fixture-return', 2)]
            self.sources = [device(8, physical, 70), device(103, 'fixture-mic', 3), monitor]
            for source, kind in zip(self.sources, ('sound', 'filter', 'monitor')):
                source['properties']['device.class'] = kind
            self.modules = [{'index': 1, 'name': spec[0], 'argument': ' '.join(spec[1:])}]
            self.streams = [{'index': 44, 'sink': 7, 'properties': {'object.serial': '999'}}]
            self.outputs, self.actions = [], []
            self.fail_once, self.fail_always = set(), set()
            self.lost_unload_reply = True
            self.on_command = None
            self.info = {'default_sink_name': speaker, 'default_source_name': physical}
            self.phase = 'routed'
            self.record = {'version': 1, 'prefix': prefix, 'baseline': ['70'],
                           'defaults': [speaker, physical], 'adapter_pending': False,
                           'route': {'index': 11, 'fingerprint': {
                               'object.serial': '501', 'application.process.id': '42',
                               'application.process.binary': 'fixture-app',
                               'application.name': 'fixture', 'media.name': 'call'},
                               'original_index': 7, 'original_name': speaker, 'target_index': 101,
                               'original_device': self._device_identity(self.sinks[0]),
                               'target_device': self._device_identity(caller), 'capture_index': 12,
                               'capture_fingerprint': {'object.serial': '502', 'application.process.id': '42',
                                   'application.process.binary': 'fixture-app',
                                   'application.name': 'fixture', 'media.name': 'call input'},
                               'process': {'pid': '42', 'binary': 'fixture-app', 'start': '123'}},
                           'attempts': [{'id': '1', 'spec': spec,
                                         'devices': [self._device_identity(caller),
                                                     self._device_identity(monitor)]}]}
            self._save(create=True)

        def _inventory(self): return list(self.modules)
        def _sinks(self): return list(self.sinks)
        def _sources(self): return list(self.sources)
        def _streams(self): return list(self.streams)
        def _query(self, *args):
            return {('info',): self.info, ('list', 'sinks'): self._sinks(),
                    ('list', 'sources'): self._sources(), ('list', 'source-outputs'): list(self.outputs),
                    ('list', 'sink-inputs'): self._streams()}[args]
        def _command(self, *args):
            self.actions.append(args)
            if self.on_command:
                self.on_command(args)
            if args in self.fail_always or args in self.fail_once:
                self.fail_once.discard(args)
                raise subprocess.TimeoutExpired('fixture-before-effect', 5)
            if args == ('set-default-source', physical):
                self.info['default_source_name'] = physical
                return ''
            if args == ('set-source-mute', physical, '0'):
                next(x for x in self.sources if x['name'] == physical)['mute'] = False
                return ''
            ident = int(self.record['attempts'][0]['id'])
            assert args == ('unload-module', str(ident)) and self.record['route'] is None
            self.modules.clear()
            self.sinks[:] = [x for x in self.sinks if x['owner_module'] != ident]
            self.sources[:] = [x for x in self.sources if x['owner_module'] != ident]
            if self.lost_unload_reply:
                raise subprocess.TimeoutExpired('fixture-unload', 5)
            return ''

    # Exercise the recovery caller's own guard with the real pactl JSON owner
    # representations, before its call to ExternalAudio.recover().
    for owner in ('3', 3, '70', None):
        with tempfile.TemporaryDirectory(prefix='dots-internal-owner-', dir=dt.RUNS) as temp:
            audio = FakeAudio(Path(temp) / 'journal.json')
            returned = next(x for x in audio.sinks if x['name'] == 'fixture-return')
            returned.update(name=prefix + '_return', monitor_source=202)
            monitor = device(202, prefix + '_return.monitor', 2)
            audio.sources.append(monitor)
            microphone = next(x for x in audio.sources if x['name'] == 'fixture-mic')
            microphone['name'] = prefix + '_mic'
            return_spec = ['module-null-sink', 'sink_name=' + prefix + '_return',
                           'sink_properties=device.description=DenwaMate_Dots_return']
            mic_spec = ['module-remap-source', 'master=' + prefix + '_return.monitor',
                        'source_name=' + prefix + '_mic',
                        'source_properties=device.description=DenwaMate_Dots_microphone']
            audio.modules.extend([{'index': 2, 'name': return_spec[0], 'argument': ' '.join(return_spec[1:])},
                                  {'index': 3, 'name': mic_spec[0], 'argument': ' '.join(mic_spec[1:])}])
            audio.record['attempts'].extend([
                {'id': '2', 'spec': return_spec, 'devices': [audio._device_identity(returned), audio._device_identity(monitor)]},
                {'id': '3', 'spec': mic_spec, 'devices': [audio._device_identity(microphone)]}])
            audio.outputs = [{'index': 400, 'source': 202, 'owner_module': owner,
                              'properties': {'media.name': 'DenwaMate_Dots_microphone input'}}]
            audio.phase = 'unconfirmed'
            audio._save()
            setup = TrialSetup(Mock(), audio=audio, key_store=Mock())
            setup.phase, setup.audio_owner = 'finished', 'fixture-owner'
            with patch.object(audio, 'recover') as recover:
                if owner in ('3', 3):
                    assert not recover_owned_audio_once(SimpleNamespace(setup=setup), 'fixture-owner')
                    recover.assert_called_once()
                else:
                    try:
                        recover_owned_audio_once(SimpleNamespace(setup=setup), 'fixture-owner')
                    except ValueError:
                        pass
                    else:
                        raise AssertionError('foreign internal monitor capture was accepted')
                    assert not recover.called
            assert audio.actions == [] and audio.path.exists()

    with tempfile.TemporaryDirectory(prefix='dots-cleanup-check-', dir=dt.RUNS) as temp:
        audio = FakeAudio(Path(temp) / 'journal.json')
        original_source = next(x for x in audio.sources if x['name'] == physical)
        microphone = next(x for x in audio.sources if x['name'] == 'fixture-mic')
        original_source['mute'] = True
        audio.info['default_source_name'] = microphone['name']
        audio.record['desktop'] = {
            'source': audio._device_identity(original_source),
            'sink': audio._device_identity(audio.sinks[0]),
            'mic': audio._device_identity(microphone), 'default_intent': True,
            'mutes': [{'device': audio._device_identity(original_source),
                       'original': False, 'intent': True}],
        }
        audio._save()
        setup = TrialSetup(Mock(), audio=audio, key_store=Mock())
        setup.phase, setup.audio_owner = 'finished', 'fixture-owner'
        server = Mock()
        server.setup = setup
        server.shutdown.side_effect = setup.close
        release_observations = []

        class AudioSocket(SetupSocket):
            def recv(self, timeout):
                if self.action == 'audio-release':
                    try:
                        setup.audio_action('fixture-owner', 'audio-release')
                        ok = True
                    except ValueError:
                        ok = False
                    release_observations.append((ok, audio.phase, audio.path.exists(),
                                                 len(audio.record['attempts']) if audio.record else 0))
                    return json.dumps({'action': self.action, 'ok': ok, 'phase': 'finished',
                                       'external_audio': {'phase': audio.phase}})
                if self.action is None:
                    return json.dumps({'phase': 'idle', 'test_backend': True,
                                       'key_state': 'not_saved', 'token': 'fixture-owner'})
                return json.dumps({'action': self.action, 'ok': True, 'phase': 'idle',
                                   'external_audio': {'phase': audio.phase, 'devices': {
                                       'mic': 'fixture-mic', 'caller': prefix + '_caller',
                                       'return': 'fixture-return'}}})
            def close(self):
                setup.disconnected('fixture-owner')

        target = MagicMock()
        target.exists.return_value = False
        target.__truediv__.return_value.open.side_effect = lambda *a, **k: SavedResult()
        state.update(called=False, alive=True, socket_close_failure=False)
        clock = iter(range(1000))
        real_audio_restored = dt.audio_restored
        with ExitStack() as stack:
            for obj, name, value in (
                    (sys.modules[__name__], 'RUN', target),
                    (app, 'LoopbackLiveServer', Mock()), (app, 'Console', Mock()),
                    (app, 'run_server', Mock(return_value=server)),
                    (threading, 'Thread', Mock()),
                    (sys.modules[__name__], 'connect', Mock(return_value=AudioSocket())),
                    (sys.modules[__name__], 'require_original_mic_page', Mock(return_value='original')),
                    (sys.modules[__name__], 'await_explicit_mic_selection', Mock()),
                    (dt, 'audio_restored', Mock()),
                    (dt, 'pactl', Mock(side_effect=lambda kind: audio._query(*kind))),
                    (dt, 'phone_visible', Mock(return_value=True)),
                    (dt, 'chatgpt_recorders', Mock(side_effect=lambda rows=None: recorders())),
                    (dt.Trial, 'verify_devices', Mock()),
                    (dt.Trial, 'sample_streams', Mock(return_value={'captures': []})),
                    (dt.Trial, 'camera', Mock(side_effect=['idle', OSError('fixture timer image'),
                                                           OSError('fixture hangup image')])),
                    (dt.Trial, 'click', click), (time, 'monotonic', Mock(side_effect=lambda: next(clock))),
                    (time, 'sleep', Mock()), (os, 'chmod', Mock()),
                    (Path, 'read_text', Mock(return_value=stat)),
                    (os, 'readlink', Mock(return_value='/usr/lib/chatgpt/ChatGPT')),
                    (os, 'kill', Mock(side_effect=terminate))):
                stack.enter_context(patch.object(obj, name, value))
            # First call represents the clean preflight; the final call uses
            # the real postcondition against the same simulated inventory.
            dt.audio_restored.side_effect = lambda: True if not state['called'] else real_audio_restored()
            stack.enter_context(patch('sys.stdout', new=io.StringIO()))
            recover = stack.enter_context(patch.object(audio, 'recover', wraps=audio.recover))
            audio.phase = 'unconfirmed'
            with patch.object(audio, 'recover', wraps=audio.recover) as refused:
                try:
                    recover_owned_audio_once(server, 'other-owner')
                except ValueError:
                    pass
                else:
                    raise AssertionError('another setup owner was accepted')
                assert not refused.called
            audio.phase = 'routed'
            threading.Thread.return_value.is_alive.return_value = False
            assert run(args) == 2
            assert recover.call_count == 1
            result = json.loads(saved[-1])
            assert result['outcome'] == 'failed' and result['audio_restored'] is True
            assert 'audio-release' in result['cleanup_errors'] and 'test-server' not in result['cleanup_errors']
            assert result['audio_release'] == 'failed'
            assert result['audio_recovery'] == {'attempted': True, 'status': 'succeeded'}
            assert result['audio_recovery_after_shutdown'] == {
                'attempted': False, 'status': 'not-attempted-prior-recovery'}
            assert result['test_server_shutdown'] == 'succeeded' and result['final_audio_phase'] == 'idle'
            assert [(e['action'], e['ok']) for e in result['events']
                    if e.get('action') == 'audio-release'] == [('audio-release', False)]
            assert release_observations == [(False, 'unconfirmed', True, 1)]
            server.shutdown.assert_called_once()
            threading.Thread.return_value.join.assert_called_once_with(timeout=3)
            # An unrelated active playback must prevent recovery and also the
            # implicit disconnected/close release retries. Keep its journal.
            first_audio = audio
            audio = FakeAudio(Path(temp) / 'foreign-journal.json')
            foreign = {'index': 45, 'sink': 101, 'properties': {'object.serial': '998'}}
            audio.streams.append(foreign)
            setup = TrialSetup(Mock(), audio=audio, key_store=Mock())
            setup.phase, setup.audio_owner = 'finished', 'fixture-owner'
            server.setup, server.shutdown.side_effect = setup, setup.close
            server.reset_mock()
            state.update(called=False, alive=True)
            connect.return_value.action = None
            dt.Trial.camera.side_effect = ['idle', OSError('fixture timer image'),
                                          OSError('fixture hangup image')]
            clock = iter(range(1000))
            # Use an ephemeral fixture port; never probe the production port.
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as reservation:
                reservation.bind(('127.0.0.1', 0))
                fixture_port = reservation.getsockname()[1]
            with patch.object(sys.modules[__name__], 'PORT', fixture_port), patch.object(
                    audio, 'recover', wraps=audio.recover) as refused:
                assert run(args) == 2
                assert not refused.called
            result = json.loads(saved[-1])
            assert result['audio_recovery']['attempted'] is False
            assert result['audio_recovery']['status'] == 'refused'
            assert result['audio_recovery_after_shutdown']['status'] == 'refused'
            assert result['audio_cleanup_deferred'] is True and result['audio_restored'] is False
            assert result['test_server_shutdown'] == 'succeeded' and audio.path.exists()
            assert not audio.actions and audio.streams[-1] == foreign
            audio._drop_desktop_lease()

            # Unlike the lost-reply case, the owned module is still present.
            # Simulate a live-server inventory refusal; only after shutdown is
            # the original object remains detached and its port is held.
            for case in ('handoff', 'foreign-stream', 'foreign-capture', 'changed-serial',
                         'attempt-failed', 'busy-port', 'shutdown-failed'):
                audio = FakeAudio(Path(temp) / (case + '-journal.json'))
                original_source = next(x for x in audio.sources if x['name'] == physical)
                microphone = next(x for x in audio.sources if x['name'] == 'fixture-mic')
                original_source['mute'] = True
                audio.info['default_source_name'] = microphone['name']
                audio.record['desktop'] = {
                    'source': audio._device_identity(original_source),
                    'sink': audio._device_identity(audio.sinks[0]),
                    'mic': audio._device_identity(microphone), 'default_intent': True,
                    'mutes': [{'device': audio._device_identity(original_source),
                               'original': False, 'intent': True}],
                }
                audio._save()
                audio.lost_unload_reply = False
                audio.fail_once = {('set-default-source', physical), ('set-source-mute', physical, '0'),
                                   ('unload-module', '1')}
                if case == 'attempt-failed':
                    audio.fail_always.add(('unload-module', '1'))
                if case == 'foreign-stream':
                    foreign = {'index': 45, 'sink': 101, 'properties': {'object.serial': '998'}}
                    audio.streams.append(foreign)
                if case == 'foreign-capture':
                    foreign = {'index': 46, 'source': 201, 'properties': {'object.serial': '997'}}
                    audio.outputs.append(foreign)
                setup = TrialSetup(Mock(), audio=audio, key_store=Mock())
                setup.phase, setup.audio_owner = 'finished', 'fixture-owner'
                server.setup = setup
                server.reset_mock()
                listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                listener.bind(('127.0.0.1', 0))
                listener.listen(1)
                fixture_port = listener.getsockname()[1]
                stopped, occupied, port_checks, live_refusals, actions_at_shutdown = [False], [], [], [], []
                inventory = audio._inventory

                def live_inventory():
                    if case != 'attempt-failed' and audio.phase == 'unconfirmed' and not stopped[0]:
                        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as other:
                            other.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                            try:
                                other.bind(('127.0.0.1', fixture_port))
                            except OSError:
                                live_refusals.append('listener-held')
                            else:
                                raise AssertionError('fixture server did not hold its port')
                        raise ValueError('fixture live inventory unavailable')
                    return inventory()

                def close_fixture_server():
                    assert setup.audio is None and setup.audio_owner is None
                    assert setup._probe_deferred_audio is audio
                    setup.close()
                    actions_at_shutdown.extend(audio.actions)
                    listener.close()
                    stopped[0] = True
                    if case == 'changed-serial':
                        next(x for x in audio.sinks if x['name'] == prefix + '_caller')['properties']['object.serial'] = '9999'
                    if case == 'busy-port':
                        other = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                        other.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                        other.bind(('127.0.0.1', fixture_port))
                        other.listen(1)
                        occupied.append(other)
                    if case == 'shutdown-failed':
                        raise RuntimeError('fixture shutdown unconfirmed')

                def check_port_is_held(command):
                    if case == 'handoff' and stopped[0] and command == ('unload-module', '1'):
                        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as other:
                            other.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                            try:
                                other.bind(('127.0.0.1', fixture_port))
                            except OSError:
                                port_checks.append('exclusive')
                            else:
                                raise AssertionError('recovery did not exclusively hold the server port')
                        try:
                            setup.audio_action('foreign-owner', 'audio-release')
                        except ValueError:
                            port_checks.append('old-handler-blocked')
                        else:
                            raise AssertionError('an old handler accessed the detached audio')

                audio.on_command = check_port_is_held
                server.shutdown.side_effect = close_fixture_server
                state.update(called=False, alive=True)
                args.direct_only = case == 'handoff'
                app.LoopbackLiveServer.reset_mock()
                connect.return_value.action = None
                dt.Trial.camera.side_effect = ['idle', OSError('fixture timer image'),
                                              OSError('fixture hangup image')]
                clock = iter(range(1000))
                try:
                    with patch.object(sys.modules[__name__], 'PORT', fixture_port), patch.object(
                            audio, '_inventory', side_effect=live_inventory), patch.object(
                            audio, 'recover', wraps=audio.recover) as recover, patch.object(
                            audio, 'release', wraps=audio.release) as release:
                        assert run(args) == 2
                    result = json.loads(saved[-1])
                    assert result['mode'] == ('direct-only' if case == 'handoff' else 'normal-probe')
                    if case == 'handoff':
                        app.LoopbackLiveServer.assert_not_called()
                    assert release.call_count == 1 and server.shutdown.call_count == 1
                    assert (case == 'attempt-failed') or live_refusals == ['listener-held']
                    assert result['audio_release'] == 'failed' and 'audio-release' in result['cleanup_errors']
                    assert result['audio_cleanup_deferred'] is True
                    assert setup.audio is None and setup._probe_deferred_audio is audio
                    assert setup._probe_deferred_owner == 'fixture-owner'
                    assert result['audio_phase_before_shutdown'] == 'unconfirmed'
                    assert audio.streams[0] == {'index': 44, 'sink': 7, 'properties': {'object.serial': '999'}}
                    if case == 'attempt-failed':
                        assert recover.call_count == 1 and result['audio_recovery']['attempted'] is True
                        assert result['audio_recovery']['status'] == 'unconfirmed'
                        assert result['audio_recovery_after_shutdown'] == {
                            'attempted': False, 'status': 'not-attempted-prior-recovery'}
                    else:
                        assert result['audio_recovery']['attempted'] is False
                        assert result['audio_recovery']['status'] == 'refused'
                    if case == 'handoff':
                        assert recover.call_count == 1 and port_checks == ['exclusive', 'old-handler-blocked']
                        assert result['audio_recovery_after_shutdown'] == {'attempted': True, 'status': 'succeeded'}
                        assert result['test_server_shutdown'] == 'succeeded' and result['final_audio_phase'] == 'idle'
                        assert result['audio_restored'] is True and not audio.path.exists() and audio.record is None
                        assert not any(x['name'] == prefix + '_caller' for x in audio.sinks)
                        assert not any(x['name'] == prefix + '_caller.monitor' for x in audio.sources)
                        assert audio.info == {'default_sink_name': speaker, 'default_source_name': physical}
                        assert original_source['mute'] is False
                        assert audio.actions[-3:] == [('set-default-source', physical),
                                                      ('set-source-mute', physical, '0'), ('unload-module', '1')]
                    else:
                        assert result['audio_restored'] is False and audio.path.exists()
                        assert result['final_audio_phase'] == 'unconfirmed'
                        assert audio.actions == actions_at_shutdown
                        if case in {'foreign-stream', 'foreign-capture', 'changed-serial', 'busy-port'}:
                            assert not recover.called
                            assert result['audio_recovery_after_shutdown']['status'] == 'refused'
                            assert audio.info['default_source_name'] == 'fixture-mic' and original_source['mute'] is True
                        if case == 'foreign-stream':
                            assert audio.streams[-1] == foreign
                        if case == 'foreign-capture':
                            assert audio.outputs[-1] == foreign
                        if case == 'shutdown-failed':
                            assert not recover.called and result['test_server_shutdown'] == 'failed'
                            assert result['audio_recovery_after_shutdown']['status'] == 'not-attempted-server-unconfirmed'
                            assert setup.audio is None and setup._probe_deferred_audio is audio
                finally:
                    listener.close()
                    for other in occupied:
                        other.close()
                    audio._drop_desktop_lease()
            args.direct_only = False
            audio = first_audio
        assert audio.phase == 'idle' and audio.record is None and not audio.path.exists()
        assert audio.actions == [('set-default-source', physical),
                                 ('set-source-mute', physical, '0'), ('unload-module', '1')]
        assert not any(x['name'] == prefix + '_caller' for x in audio.sinks)
        assert not any(x['name'] == prefix + '_caller.monitor' for x in audio.sources)
        assert audio.streams == [{'index': 44, 'sink': 7, 'properties': {'object.serial': '999'}}]
        assert audio.info == {'default_sink_name': speaker, 'default_source_name': physical}
        assert not next(x for x in audio.sources if x['name'] == physical)['mute']

    # The same lost-reply reconciliation applies to the other module shape:
    # a bound remapped source, rather than a sink and its monitor.
    with tempfile.TemporaryDirectory(prefix='dots-cleanup-source-', dir=dt.RUNS) as temp:
        audio = FakeAudio(Path(temp) / 'journal.json')
        source = next(x for x in audio.sources if x['name'] == 'fixture-mic')
        source['name'] = prefix + '_mic'
        source_spec = ['module-remap-source', 'master=' + prefix + '_return.monitor',
                       'source_name=' + prefix + '_mic',
                       'source_properties=device.description=DenwaMate_Dots_microphone']
        audio.modules = [{'index': 3, 'name': source_spec[0], 'argument': ' '.join(source_spec[1:])}]
        audio.sinks[:] = [x for x in audio.sinks if x['owner_module'] != 1]
        audio.sources[:] = [x for x in audio.sources if x['owner_module'] != 1]
        audio.record['route'] = None
        audio.record['attempts'] = [{'id': '3', 'spec': source_spec,
                                     'devices': [audio._device_identity(source)]}]
        audio._save()
        try:
            audio.release()
        except ValueError:
            assert audio.phase == 'unconfirmed' and audio.path.exists()
        else:
            raise AssertionError('the lost unload reply must remain an initial failure')
        audio._drop_desktop_lease()  # Simulate the first owner exiting.
        recovered = dt.ExternalAudio(audio.path)
        with ExitStack() as stack:
            for name in ('_inventory', '_query', '_streams', '_sinks', '_sources', '_command'):
                stack.enter_context(patch.object(recovered, name, side_effect=getattr(audio, name)))
            recovered.recover()
        assert recovered.phase == 'idle' and recovered.record is None and not audio.path.exists()
        assert not any(x['name'] == prefix + '_mic' for x in audio.sources)
        assert audio.actions == [('unload-module', '3')] and audio.streams[0]['sink'] == 7

    # Reused module/device identity or unbound ownership must remain pending;
    # neither a live foreign stream nor a changed selected serial is moved.
    for case in ('reused-module', 'recreated-monitor', 'unknown-owner', 'foreign-stream', 'changed-route'):
        with tempfile.TemporaryDirectory(prefix='dots-cleanup-guard-', dir=dt.RUNS) as temp:
            audio = FakeAudio(Path(temp) / 'journal.json')
            if case in {'foreign-stream', 'changed-route'}:
                serial = '999' if case == 'foreign-stream' else '501'
                audio.streams.append({'index': 11, 'sink': 101,
                                      'properties': {'object.serial': serial, 'media.name': 'other'}})
            try:
                audio.release()
            except ValueError:
                pass
            else:
                raise AssertionError('the first unsafe or unconfirmed release was accepted')
            if case == 'reused-module':
                audio.modules.append({'index': 1, 'name': 'module-foreign', 'argument': ''})
            elif case == 'recreated-monitor':
                replacement = device(201, prefix + '_caller.monitor', 99)
                replacement['properties']['object.serial'] = '9999'
                audio.sources.append(replacement)
            elif case == 'unknown-owner':
                del audio.record['attempts'][0]['devices']
                audio._save()
            before = list(audio.actions)
            setup = TrialSetup(Mock(), audio=audio, key_store=Mock())
            setup.phase, setup.audio_owner = 'finished', 'fixture-owner'
            owner_server = SimpleNamespace(setup=setup)
            with patch.object(audio, 'recover', wraps=audio.recover) as recover:
                try:
                    recover_owned_audio_once(owner_server, 'fixture-owner')
                except (ValueError, KeyError):
                    pass
                else:
                    raise AssertionError('unsafe recovery passed the ownership guard')
                assert not recover.called and audio.actions == before
            try:
                audio.release()
            except ValueError:
                pass
            else:
                raise AssertionError('unconfirmed ownership was accepted')
            assert audio.phase == 'unconfirmed' and audio.path.exists() and audio.actions == before
            if case in {'foreign-stream', 'changed-route'}:
                assert audio.streams[-1]['sink'] == 101 and not audio.actions
            if case == 'changed-route':
                assert audio.record['route'] is not None
            audio._drop_desktop_lease()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--execute', action='store_true', required=True)
    parser.add_argument('--window', type=lambda value: int(value, 0), required=True)
    parser.add_argument('--pid', type=int, required=True)
    parser.add_argument('--start-ticks', type=int, required=True)
    parser.add_argument('--size', nargs=2, type=int, required=True)
    parser.add_argument('--run-dir', type=Path, help='unused input-receipt directory under the runs directory')
    parser.add_argument('--direct-only', action='store_true',
                        help='play the existing greeting once directly; never start LocalCaller')
    return run(parser.parse_args())


if __name__ == '__main__':
    raise SystemExit(main())
