#!/usr/bin/env python3
"""One bounded desktop Dots trial through the existing local public controller.

No API key is read here. --execute can incur the already authorized API charges.
The caller-role text and current window must be inspected before invoking it.
This is a PoC operator aid, not a general unattended desktop automation system.
"""
import argparse
import array
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import struct
import subprocess
import sys
import threading
import time
import urllib.request
from urllib.parse import urlsplit
import wave

from PyQt6.QtCore import QByteArray, QBuffer, QIODevice
from PyQt6.QtGui import QImage
from websockets.sync.client import connect

import desktop_dots as desktop
import api_budget
from external_audio import ExternalAudio
from voice_ai import observed_responses_reached

BASE = 'http://127.0.0.1:8767'
IMAGES = desktop.OUTPUT
IDLE = IMAGES / 'readiness-text-response.png'
CONNECTED = IMAGES / 'readiness-after-greeting.png'
RUNS = Path('/home/user/_temp/DenwaMate/runs')
TRIAL_SETTINGS = {'model': 'gpt-live-1', 'voice': 'harema', 'backend': 'responses',
                  'backend_model': 'gpt-6-luna', 'elapsed': api_budget.CONVERSATION_SECONDS,
                  'usage': api_budget.CONVERSATION_USAGE_SECONDS,
                  'source': 'external-pcm', 'managed_audio': True, 'use_saved_key': True,
                  'reception_audit': True}
LEGACY_TRIAL_SETTINGS = {'model': 'gpt-live-1', 'voice': 'harema', 'backend': 'responses',
                         'backend_model': 'gpt-6-luna', 'elapsed': 60, 'usage': 60,
                         'source': 'external-pcm', 'managed_audio': True, 'use_saved_key': True}


def configure_port(port):
    """Keep the existing default but allow a fresh, separately owned local host."""
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError('invalid loopback port')
    global BASE
    BASE = f'http://127.0.0.1:{port}'


def setup_url():
    return BASE.replace('http://', 'ws://', 1) + '/setup'


def attempts_before_run(run_dir):
    """Each trial has its own non-interchangeable budget boundary."""
    match = re.fullmatch(r'dots-live-trial(7|8|9|10|11|12|13|14|15|16|17|18|19|20|21|22|23|24|25|26|27|28|29|30|31|32|33)-[a-z0-9-]+', run_dir.name)
    if (run_dir.parent != RUNS or not match or
            (match[1] == '10' and run_dir.name not in {
                'dots-live-trial10-livevoice-20261112', 'dots-live-trial10-ready-20261112'}) or
            (match[1] == '19' and run_dir.name != 'dots-live-trial19-reception-20261113') or
            (match[1] == '20' and run_dir.name != 'dots-live-trial20-reception-20261114') or
            (match[1] == '21' and run_dir.name != 'dots-live-trial21-reception-20261114') or
            (match[1] == '22' and run_dir.name != 'dots-live-trial22-reception-20261114') or
            (match[1] == '23' and run_dir.name != 'dots-live-trial23-reception-20261114') or
            (match[1] == '24' and run_dir.name != 'dots-live-trial24-reception-20261114') or
            (match[1] == '25' and run_dir.name != 'dots-live-trial25-reception-20261114') or
            (match[1] == '26' and run_dir.name != 'dots-live-trial26-reception-20261114') or
            (match[1] == '27' and run_dir.name != 'dots-live-trial27-reception-20261114') or
            (match[1] == '28' and run_dir.name != 'dots-live-trial28-reception-20261114') or
            (match[1] == '29' and run_dir.name != 'dots-live-trial29-reception-20261114') or
            (match[1] == '30' and run_dir.name != 'dots-live-trial30-reception-20261114') or
            (match[1] == '31' and run_dir.name != 'dots-live-trial31-reception-20261114') or
            (match[1] == '32' and run_dir.name != 'dots-live-trial32-reception-20261114') or
            (match[1] == '33' and run_dir.name != 'dots-live-trial33-reception-20261114')):
        raise ValueError('bounded trial7 through trial33 run directory required')
    # Trial 13 failed before any API admission; keep its result but do not
    # count it as a paid attempt when admitting the distinct next run.
    # Trial 26 also stopped before API admission; preserve its result without
    # inventing a paid attempt when admitting the distinct trial 27. Trial 28
    # also stopped at initial mic verification before any API start.
    if match[1] in ('27', '28', '29', '30', '31', '32', '33'):
        return {'27': 24, '28': 25, '29': 25, '30': 26, '31': 26, '32': 26, '33': 27}[match[1]]
    return int(match[1]) - 2 if int(match[1]) >= 14 else int(match[1]) - 1


def stamp():
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds')


def pactl(kind):
    return json.loads(subprocess.check_output(
        ['pactl', '--format=json', *kind], text=True, timeout=3,
        stderr=subprocess.DEVNULL))


def region_matches(image, reference, rect):
    if image.isNull() or reference.isNull() or image.size() != reference.size():
        return False
    x, y, width, height = rect
    good = 0
    for row in range(y, y + height):
        for col in range(x, x + width):
            a, b = image.pixelColor(col, row), reference.pixelColor(col, row)
            good += max(abs(a.red() - b.red()), abs(a.green() - b.green()),
                        abs(a.blue() - b.blue())) <= 24
    return good / (width * height) >= .97


def phone_visible(image):
    return region_matches(image, QImage(str(IDLE)), (600, 107, 27, 27))


def hangup_visible(image):
    ref = QImage(str(CONNECTED))
    return (region_matches(image, ref, (480, 167, 132, 31)) and
            region_matches(image, ref, (376, 119, 35, 15)))


def monitored_call_ui(image):
    """Classify the established call without requiring every timer OCR to succeed."""
    if phone_visible(image):
        return 'remote-end'
    if hangup_visible(image):
        return 'connected'
    return 'unknown'


def timer_text(image):
    image = image.copy(373, 134, 83, 24).scaled(332, 96)
    image.invertPixels()
    data = QByteArray()
    buffer = QBuffer(data)
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    image.save(buffer, 'PNG')
    buffer.close()
    result = subprocess.run(
        ['tesseract', 'stdin', 'stdout', '--psm', '7', '-c',
         'tessedit_char_whitelist=0123456789:'], input=bytes(data),
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True, timeout=3)
    value = result.stdout.decode().strip()
    return value if re.fullmatch(r'\d{2}:\d{2}', value) else None


def public_status():
    request = urllib.request.Request(BASE + '/status', headers={'Origin': BASE})
    with urllib.request.urlopen(request, timeout=3) as response:
        return json.load(response)


def public_setup_snapshot():
    """Read only the public readiness fields, never retain the session token."""
    with connect(setup_url(), origin=BASE, proxy=None,
                 open_timeout=3, close_timeout=1) as ws:
        ready = json.loads(ws.recv(timeout=3))
    budget = ready['budget']
    return {'phase': ready['phase'], 'key_state': ready['key_state'],
            'external_audio': {'phase': ready['external_audio']['phase']},
            'budget': {k: budget[k] for k in ('attempts', 'pending_attempts', 'allowed', 'reason')}}


def ready_for_trial(ready, expected_attempts):
    budget = ready['budget']
    return (ready['phase'] == 'idle' and ready['external_audio']['phase'] == 'idle' and
            ready['key_state'] == 'saved' and budget['attempts'] == expected_attempts and
            budget['pending_attempts'] == 0 and budget['allowed'] is True and
            budget['reason'] == 'within_plan')


def prepared_trial_matches(snapshot, expected_attempts):
    """Check the retained public preparation, not a subsequently edited request."""
    budget = snapshot.get('budget') or {}
    conditions = budget.get('plan_conditions') or {}
    return (snapshot.get('phase') == 'prepared' and snapshot.get('key_state') == 'saved' and
            snapshot.get('test_backend') is False and snapshot.get('managed_audio') is True and
            (snapshot.get('external_audio') or {}).get('phase') == 'routed' and
            budget.get('attempts') == expected_attempts and budget.get('pending_attempts') == 0 and
            budget.get('allowed') is True and budget.get('reason') == 'within_plan' and
            snapshot.get('live_audio_capture', False) is (expected_attempts == 9) and
            (expected_attempts < 11 or snapshot.get('reception_audit') is True) and
            all(conditions.get(key) == TRIAL_SETTINGS[key] for key in
                ('model', 'voice', 'backend', 'backend_model', 'source', 'managed_audio', 'elapsed', 'usage')))


def trial_succeeded(result):
    runner = result.get('runner') or {}
    elapsed = runner.get('elapsed_seconds')
    captured_elapsed = (result.get('prepare_requested') or {}).get('elapsed', 60)
    return (runner.get('finalization') == 'closed' and
            type(elapsed) in (int, float) and
            (runner.get('conversation_seconds') is not None or elapsed <= captured_elapsed) and
            runner.get('elapsed_limit_exceeded') is False and
            runner.get('reason') in {'elapsed-limit', 'usage-limit', 'interrupted', 'local-end', 'remote-end', 'test-stop', 'reception-complete', 'no-response'} and
            runner.get('channel_end_confirmed') is True and runner.get('owned_pbx_stopped') is True and
            runner.get('budget_recorded') is True and result.get('app_mic_restored', True) is True and
            result.get('audio_restored') is True and not result.get('failure_class') and
            not result.get('early_stop') and
            not any(key.endswith('_unconfirmed') and value for key, value in result.items()))


def reception_outcome(result):
    """Recording/end observations are distinct from actual listening or quality."""
    runner, final = result.get('runner') or {}, result.get('public_final') or {}
    fields = final.get('fields') or {}
    duration = runner.get('conversation_seconds')
    callback_revision = (final.get('field_revisions') or {}).get('callback')
    audit = runner.get('reception_audit')
    refused = (fields.get('callback') == '辞退' and type(callback_revision) is int and
               isinstance(audit, list) and any(
                   isinstance(row, dict) and row.get('field') == 'callback' and
                   row.get('operation') == 'refuse' and row.get('result') == 'applied' and
                   type(row.get('span_count')) is int and row['span_count'] > 0 and
                   type(row.get('revision')) is int and row['revision'] + 1 == callback_revision
                   for row in audit))
    callback = fields.get('callback')
    confirmed_callback = (isinstance(callback, str) and callback.startswith('確認済み: ') and
                          bool(callback[len('確認済み: '):].strip()))
    if (runner.get('reason') == 'reception-complete' and runner.get('channel_end_confirmed') is True and
            final.get('history_save') == 'saved' and type(duration) in (int, float) and 0 <= duration <= 300 and
            all(isinstance(fields.get(field), str) and fields[field].startswith('確認済み: ') and
                fields[field][len('確認済み: '):].strip() for field in ('name', 'purpose')) and
            (confirmed_callback or refused)):
        if refused:
            return 'recorded-and-ended-within-300s; callback-refused-with-audit; listening-and-quality-not-evaluated'
        return 'recorded-and-ended-within-300s; listening-and-quality-not-evaluated'
    return 'reception-not-established'


def transcript_turns(fragments):
    """Public transcript events are short deltas, not complete utterances."""
    turns = []
    for part in sorted(fragments, key=lambda f: f['arrival_sequence']):
        if (not turns or turns[-1]['speaker'] != part['speaker'] or
                part['start_ms'] - turns[-1]['end_ms'] > 1800):
            turns.append({key: part[key] for key in ('speaker', 'start_ms', 'end_ms', 'text')})
        else:
            turns[-1]['text'] += part['text']
            turns[-1]['end_ms'] = part['end_ms']
    return turns


def audio_restored(baseline=None):
    info = pactl(['info'])
    sources, sinks, recordings = pactl(['list', 'sources']), pactl(['list', 'sinks']), pactl(['list', 'source-outputs'])
    defaults = (info['default_source_name'], info['default_sink_name'])
    return ((baseline is None or defaults == baseline) and
            len([s for s in sources if s['name'] == defaults[0]]) == 1 and
            len([s for s in sinks if s['name'] == defaults[1]]) == 1 and
            not any(s['name'].startswith('dm_dots_') for s in sources) and
            not chatgpt_recorders(recordings))


def chatgpt_recorders(rows=None):
    return [r for r in (pactl(['list', 'source-outputs']) if rows is None else rows)
            if (r.get('properties') or {}).get('application.process.binary') == 'ChatGPT']


def stream_key(stream):
    """Identity in the metadata-only diagnostic's representation, not audio."""
    index, serial, pid = (stream.get(k) for k in ('index', 'serial', 'pid'))
    if (type(index) is not int or not isinstance(serial, str) or not serial.isdigit() or
            not isinstance(pid, str) or not pid.isdigit() or stream.get('binary') != 'ChatGPT'):
        raise ValueError('stream identity unavailable')
    return (index, serial, pid)


def diagnostic_candidates(samples):
    """Classify the retained before/call/after metadata without claiming a binding.

    A new stream, a matching process and an uncorked state are clues, not a
    call-specific output identity. Do not read a candidate's audio to decide.
    """
    before = next(s for s in samples if s['label'] == 'before-start')
    during = next(s for s in samples if s['label'] == 'timer-observed')
    after = next(s for s in samples if s['label'] == 'after-hangup')
    process = during.get('target_process')
    captures = during.get('captures') or []
    if (before.get('capture_count') != 0 or during.get('capture_count') != 1 or
            after.get('capture_count') != 0 or after.get('captures') or len(captures) != 1 or
            not isinstance(process, dict) or process.get('binary') != 'ChatGPT' or
            not str(process.get('start', '')).isdigit() or
            captures[0].get('pid') != process.get('pid')):
        raise ValueError('call recording identity unavailable')
    stream_key(captures[0])
    if after.get('target_process') != process:
        raise ValueError('process instance changed')
    prior = {stream_key(s): s for s in before.get('chatgpt_playback_before_pairing', [])}
    current = {stream_key(s): s for s in during.get('same_process_playback', [])}
    later = {stream_key(s): s for s in after.get('same_process_playback', [])}
    if (len(current) != len(during.get('same_process_playback', [])) or
            any(key[2] != process['pid'] for key in current)):
        raise ValueError('ambiguous playback identity')
    return {'process': process, 'capture': captures[0],
            'before': list(prior.values()), 'during': list(current.values()),
            'after': list(later.values()),
            'new_during': [s for key, s in current.items() if key not in prior],
            'still_present_after': [s for key, s in current.items() if key in later],
            'call_output_binding': 'unproven'}


def verify_playback_transition(old_rows, new_rows, selected, *, selecting=False, seen=(),
                               initial_peers=False):
    """Apply the same peer rule while selecting and after selecting a stream.

    At capture association the initial peers can be discovered, and a selected
    stream can also be created later within the correlation window. Other new
    peers after capture, and previously seen streams returning, are unsafe.
    """
    old = {stream_key(s): s for s in old_rows}
    new = {stream_key(s): s for s in new_rows}
    added, removed = new.keys() - old.keys(), old.keys() - new.keys()
    if (len(old) != len(old_rows) or len(new) != len(new_rows) or
            (not selecting and (added or selected not in old or selected not in new)) or
            (selecting and (added.intersection(seen) or
                            (not initial_peers and any(key != selected for key in added)) or
                            (selected in old and selected not in new))) or
            any(key == selected or old[key].get('corked') is not True for key in removed)):
        raise RuntimeError('playback-candidates-changed')
    if (any(old[key].get('corked') is not True or old[key] != new[key]
            for key in old.keys() & new.keys() if key != selected) or
            any(new[key].get('corked') is not True for key in added if key != selected)):
        raise RuntimeError('other-playback-state-changed')
    if selected in old and selected in new and old[selected] != new[selected]:
        if not (selecting and old[selected].get('corked') is True and
                new[selected] == {**old[selected], 'corked': False}):
            raise RuntimeError('selected-playback-state-changed')


def verify_selected_snapshot(reference, current, selected):
    """Check the selected identity and the capture without assuming a route."""
    if (reference['target_process'] != current['target_process'] or
            reference['captures'] != current['captures'] or len(current['captures']) != 1):
        raise RuntimeError('recording-or-process-changed')
    verify_playback_transition(reference['same_process_playback'],
                               current['same_process_playback'], selected)


def verify_selected_stream(reference, current, selected, caller_sink, routed_inputs):
    """Check a previously proven route and isolation, not call binding itself.

    Callers must retain the last verified observation to reject a returning peer.
    """
    verify_selected_snapshot(reference, current, selected)
    new = {stream_key(s): s for s in current['same_process_playback']}
    chosen = new[selected]
    if (chosen.get('sink') != caller_sink or len(routed_inputs) != 1 or
            stream_key(routed_inputs[0]) != selected):
        raise RuntimeError('dedicated-sink-not-isolated')


def stream_metadata(row, device):
    """Use the retained diagnostic's identity/state representation, not audio."""
    props = row.get('properties') or {}
    return {'index': row.get('index'), 'serial': props.get('object.serial'),
            'pid': props.get('application.process.id'),
            'binary': props.get('application.process.binary'),
             device: row.get(device), 'corked': row.get('corked'), 'mute': row.get('mute')}


def process_parent(pid):
    return int(Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()[1])


def setup_server_identity():
    output = subprocess.check_output(['ss', '-H', '-lptn', 'sport', '=', ':' + str(urlsplit(BASE).port)], text=True, timeout=3)
    pids = re.findall(r'pid=(\d+)', output)
    if len(pids) != 1:
        raise RuntimeError('setup-server-identity-unavailable')
    identity = ExternalAudio._process_identity(pids[0])
    if not identity or not identity['binary'].startswith('python'):
        raise RuntimeError('setup-server-identity-unavailable')
    return identity


def return_stream_identity(rows, sink_index, server, identity, parent):
    """Accept only this setup server's adapter child, never another sink input."""
    rows = [r for r in rows if r.get('sink') == sink_index]
    if not rows:
        return None
    if len(rows) != 1:
        raise RuntimeError('foreign-return-input')
    row = stream_metadata(rows[0], 'sink')
    if (type(row['index']) is not int or not isinstance(row['serial'], str) or not row['serial'].isdigit() or
            not isinstance(row['pid'], str) or not row['pid'].isdigit() or row['binary'] != 'pacat'):
        raise RuntimeError('foreign-return-input')
    child = identity(row['pid'])
    adapter_pid = parent(row['pid'])
    adapter = identity(adapter_pid)
    if (not child or child['binary'] != 'pacat' or not adapter or
            not adapter['binary'].startswith('python') or parent(adapter_pid) != int(server['pid'])):
        raise RuntimeError('foreign-return-input')
    return {'index': row['index'], 'serial': row['serial'], 'child': child, 'adapter': adapter}


def audio_watch_reason(stage, error):
    """Retain only locally-defined reason codes, never arbitrary exception text."""
    known = {
        'route': {'audio-identity-or-isolation-changed', 'playback-candidates-changed',
                  'other-playback-state-changed', 'selected-playback-state-changed',
                  'recording-or-process-changed', 'dedicated-sink-not-isolated',
                  'multiple-desktop-captures', 'desktop-process-not-owned',
                  'process-instance-changed', 'dedicated-capture-ended', 'dedicated-capture-unavailable'},
        'return': {'setup-server-identity-unavailable', 'setup-server-changed',
                   'return-sink-changed', 'return-stream-changed', 'foreign-return-input'},
        'recorders': {'dedicated-recorders-not-ready', 'dedicated-monitor-unavailable',
                      'dedicated-recorders-unavailable', 'dedicated-monitor-changed',
                      'dedicated-recorder-exited', 'dedicated-recorder-source-changed'},
    }
    if type(error) is RuntimeError and len(error.args) == 1 and isinstance(error.args[0], str):
        code = error.args[0]
        if code in known.get(stage, set()):
            return code
    return 'observation-unavailable'


def descendant_of_window(process, args):
    """Inspect only executable, parent and start time, never argv/environment."""
    pid = int(process['pid'])
    for _ in range(16):
        identity = ExternalAudio._process_identity(pid)
        if not identity or identity['binary'] != 'ChatGPT':
            return False
        if pid == args.pid:
            return identity['start'] == str(args.start_ticks)
        stat = Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()
        parent = int(stat[1])
        if parent <= 1 or parent == pid:
            return False
        pid = parent
    return False


def select_changed_stream(before, samples, mic_index):
    """Find a persistent call-correlated active stream, not an isolated clue.

    The baseline includes *all* ChatGPT playback before the process that owns
    the dedicated capture is known. The timeline must include a connected UI,
    a new dedicated capture, and one stable playback creation or activation
    near that capture. Newly observed but persistently corked peers may later
    disappear; active, changing or returning peers make the association unsafe.
    A newly created pre-capture peer may be retired only after it is observed
    corked from the first capture onward and completely gone at connected UI.
    This is a temporal association, not an OS-provided call tag or hearing proof.
    """
    if before['captures'] or not samples or not any(s.get('timer') for s in samples):
        raise RuntimeError('call-or-baseline-unavailable')
    capture_sample = next((s for s in samples if s['captures']), None)
    if capture_sample is None or len(capture_sample['captures']) != 1:
        raise RuntimeError('dedicated-capture-unavailable')
    process = capture_sample['target_process']
    capture = capture_sample['captures'][0]
    if (not process or process.get('binary') != 'ChatGPT' or
            not str(process.get('start', '')).isdigit() or capture.get('pid') != process.get('pid') or
            capture.get('source') != mic_index or capture.get('corked') is not False or
            capture.get('mute') is not False):
        raise RuntimeError('dedicated-capture-unavailable')
    stream_key(capture)
    pid = process['pid']
    old_process = before.get('processes', {}).get(pid)
    if old_process is not None and old_process != process:
        raise RuntimeError('process-instance-changed')
    baseline_rows = [s for s in before['chatgpt_playback_before_pairing'] if s['pid'] == pid]
    baseline = {stream_key(s): s for s in baseline_rows}
    if len(baseline) != len(baseline_rows):
        raise RuntimeError('ambiguous-playback-identity')
    def playback_rows(sample):
        return (sample['same_process_playback'] if sample.get('target_process') else
                [s for s in sample['chatgpt_playback_before_pairing'] if s['pid'] == pid])
    # Preserve all original samples. Only the selection view can exclude a
    # fully retired startup peer; nothing is routed or recorded from that peer.
    observed_rows = [playback_rows(sample) for sample in samples]
    retired_startup = set()
    final_keys = {stream_key(row) for row in observed_rows[-1]}
    for row in capture_sample['same_process_playback']:
        key = stream_key(row)
        if (key in baseline or key in final_keys or key[2] != pid or
                row.get('corked') is not True or row.get('mute') is not False or
                not samples[-1].get('timer')):
            continue
        presence = [(i, item) for i, rows in enumerate(observed_rows)
                    for item in rows if stream_key(item) == key]
        positions = [i for i, _ in presence]
        if positions != list(range(positions[0], positions[-1] + 1)):
            continue  # A disappeared identity must never return.
        if (not any(samples[i]['clock'] < capture_sample['clock'] and item.get('corked') is False
                    for i, item in presence) or
                any(type(item.get('corked')) is not bool or item != {**row, 'corked': item['corked']} or
                    (samples[i]['clock'] >= capture_sample['clock'] and item['corked'] is not True)
                    for i, item in presence)):
            continue
        retired_startup.add(key)
    activations = {}
    last_rows = baseline
    capture_clock = capture_sample['clock']
    previous_clock = before['clock']
    histories = {key: [row] for key, row in baseline.items()}
    timeline = []
    for sample, raw_rows in zip(samples, observed_rows):
        if sample['clock'] <= previous_clock:
            raise RuntimeError('playback-state-not-stable')
        previous_clock = sample['clock']
        if sample['clock'] >= capture_clock:
            if sample['target_process'] != process or sample['captures'] != [capture]:
                raise RuntimeError('recording-or-process-changed')
        elif sample['captures']:
            raise RuntimeError('recording-or-process-changed')
        rows = [row for row in raw_rows if stream_key(row) not in retired_startup]
        current = {stream_key(s): s for s in rows}
        if len(current) != len(rows) or any(key[2] != pid for key in current):
            raise RuntimeError('playback-candidates-changed')
        for key, row in current.items():
            if (type(row.get('sink')) is not int or type(row.get('corked')) is not bool or
                    type(row.get('mute')) is not bool):
                raise RuntimeError('playback-state-not-stable')
            previous = last_rows.get(key)
            if previous is None:
                if row['corked'] is False:
                    activations.setdefault(key, []).append(sample['clock'])
            elif row != previous:
                if row != {**previous, 'corked': False} or previous.get('corked') is not True:
                    raise RuntimeError('playback-state-not-stable')
                activations.setdefault(key, []).append(sample['clock'])
            histories.setdefault(key, []).append(row)
        timeline.append((last_rows, current, sample['clock'] <= capture_clock))
        last_rows = current

    active = [key for key, row in last_rows.items() if row.get('corked') is False]
    if len(active) != 1:
        raise RuntimeError('call-output-ambiguous')
    selected = active[0]
    # Every peer must have been inert and unchanged whenever observed. Even a
    # brief earlier activation is competing evidence, not an ignorable stream.
    if any(any(row.get('corked') is not True or row != history[0] for row in history)
           for key, history in histories.items() if key != selected):
        raise RuntimeError('call-output-ambiguous')
    seen = set(baseline)
    for previous, current, initial_peers in timeline:
        verify_playback_transition(list(previous.values()), list(current.values()), selected,
                                   selecting=True, seen=seen, initial_peers=initial_peers)
        seen.update(current)
    selected_activations = activations.get(selected, [])
    if len(selected_activations) != 1:
        raise RuntimeError('call-output-ambiguous')
    activation_clock = selected_activations[0]
    row = last_rows.get(selected)
    if (row is None or row.get('corked') is not False or row.get('mute') is not False or
            abs(activation_clock - capture_clock) > 2 or
            samples[-1]['clock'] - max(capture_clock, activation_clock) < .7 or
            not any(s.get('timer') and s['clock'] >= max(capture_clock, activation_clock)
                    for s in samples)):
        raise RuntimeError('call-output-not-stable-or-correlated')
    return selected, {'basis': 'unique-creation' if selected not in baseline else 'unique-activation',
                      'capture_clock': capture_clock, 'change_clock': activation_clock,
                      'stable_through': samples[-1]['clock'], 'timer': True,
                       'inert_peer_count': len(last_rows) - 1,
                       'retired_startup_peer_count': len(retired_startup)}


class Meter:
    """Only an identified dedicated monitor; never a physical/default source.

    Activity timestamps are chunk read times, not capture times or speech ends.
    The parec/PipeWire buffering may defer these observations by about 2 seconds.
    """
    # Cover the full conversation, independent startup/close allowances, and
    # bounded pre-start preparation/terminal collection without unbounded RAM.
    MAX_SECONDS = (api_budget.CONVERSATION_SECONDS + api_budget.STARTUP_GRACE_SECONDS +
                   api_budget.CLOSE_GRACE_SECONDS + 120)

    def __init__(self, source, path):
        if not re.fullmatch(r'dm_dots_[0-9a-f]{32}_(caller|return)\.monitor', source):
            raise ValueError('dedicated source required')
        self.path, self.data = path, bytearray()
        self.first = self.last = None
        self.peak = 0
        self.lock = threading.Lock()
        self.process = subprocess.Popen(
            ['parec', '--raw', '--format=s16le', '--rate=8000', '--channels=1',
             '--device=' + source], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        try:
            self.thread = threading.Thread(target=self.read, daemon=True)
            self.thread.start()
        except BaseException:
            # The constructor has not returned, so Trial cannot own this child yet.
            try:
                self._stop_process()
            finally:
                self.process.stdout.close()
            raise

    def read(self):
        while True:
            chunk = self.process.stdout.read(320)
            if not chunk:
                break
            chunk = chunk[:len(chunk) // 2 * 2]
            samples = array.array('h', chunk)
            if sys.byteorder != 'little':
                samples.byteswap()
            peak = max(map(abs, samples), default=0)
            with self.lock:
                if len(self.data) + len(chunk) > self.MAX_SECONDS * 16000:
                    break
                self.data.extend(chunk)
                self.peak = max(self.peak, peak)
                if peak >= 500:
                    now = time.monotonic()
                    if self.first is None:
                        self.first = now
                    self.last = now

    def snapshot(self):
        with self.lock:
            return {'first': self.first, 'last': self.last, 'peak': self.peak,
                    'bytes': len(self.data)}

    def _stop_process(self):
        if self.process.poll() is None:
            try:
                self.process.terminate()
            except ProcessLookupError:
                pass
            try:
                self.process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                try:
                    self.process.kill()
                except ProcessLookupError:
                    pass
                self.process.wait(timeout=2)

    def close(self):
        self._stop_process()
        self.thread.join(timeout=2)
        if self.thread.is_alive():
            raise RuntimeError('owned meter did not stop')
        self.process.stdout.close()
        with wave.open(str(self.path), 'wb') as output:
            output.setnchannels(1)
            output.setsampwidth(2)
            output.setframerate(8000)
            output.writeframes(bytes(self.data))
        os.chmod(self.path, 0o600)


class InactivityWatch:
    """Experimental audio-activity guard; not a speech or conversation detector."""
    def __init__(self, started):
        self.last_by_side = {'caller': None, 'return': None}
        self.last_activity = started
        self.warned = False

    def observe(self, now, caller_last, return_last, phase, state):
        # Do not issue a new warning/stop to a closing or finished runner.
        if phase in {'finished', 'idle', 'stopping'} or state in {'ending', 'ended'}:
            return None
        for side, value in (('caller', caller_last), ('return', return_last)):
            previous = self.last_by_side[side]
            if value is not None and (previous is None or value > previous):
                self.last_by_side[side] = value
                if value > self.last_activity:
                    self.last_activity = value
                    self.warned = False
        silence = now - self.last_activity
        if silence >= 12 and not self.warned:
            self.warned = True
            return 'warning'
        return None


def restored_initial_mic_preflight(result, run_dir):
    """Recognize only the recorded, untouched initial microphone-page refusal."""
    if not isinstance(result, dict) or run_dir not in (
            RUNS / 'dots-live-trial21-reception-20261114',
            RUNS / 'dots-live-trial33-reception-20261114'):
        return False
    events = result.get('events')
    return (type(result.get('api_start_calls')) is int and result['api_start_calls'] == 0 and
            not any(key in result for key in ('runner', 'preflight', 'setup_final', 'prepare_requested',
                'api_started_at', 'app_mic_original', 'app_mic_selection', 'expected_app_mic', 'stream_samples')) and
            result.get('failure_stage') == 'initial' and result.get('failure_class') == 'RuntimeError' and
            result.get('blocked_reason') == 'original-app-microphone-not-confirmed' and
            result.get('quality') == 'not-evaluated' and result.get('audio_restored') is True and
            not any(key.endswith('_unconfirmed') and value for key, value in result.items()) and
            isinstance(events, list) and len(events) == 2 and all(isinstance(event, dict) for event in events) and
            events[0].get('kind') == 'image' and
            events[0].get('path') == str(IMAGES / (run_dir.name + '-image-000.png')) and
            events[1].get('kind') == 'operation-failed' and events[1].get('stage') == 'initial')


def trial21_restored_preflight(result, run_dir):
    """Keep the old trial21-only helper's public compatibility contract."""
    return run_dir == RUNS / 'dots-live-trial21-reception-20261114' and restored_initial_mic_preflight(result, run_dir)


class Trial:
    def __init__(self, args):
        self.args = args
        self.expected_attempts = attempts_before_run(args.run_dir)
        if getattr(args, 'continue_restored_preflight', False) and args.run_dir not in (
                RUNS / 'dots-live-trial21-reception-20261114',
                RUNS / 'dots-live-trial33-reception-20261114'):
            raise RuntimeError('continuation is limited to the restored trial21 or trial33 preflight')
        self.output_dir = args.run_dir
        self.image_prefix = args.run_dir.name
        continued = None
        if args.run_dir.exists():
            # One explicit operator reinvocation may repair an ended, restored
            # preflight. Never overwrite its bytes or repeat a paid-start intent.
            previous_path = args.run_dir / 'result.json'
            previous = json.loads(previous_path.read_text())
            if self.expected_attempts >= 9:
                if (not getattr(args, 'continue_restored_preflight', False) or
                        not restored_initial_mic_preflight(previous, args.run_dir) or
                        not audio_restored() or not ready_for_trial(public_setup_snapshot(), self.expected_attempts)):
                    raise RuntimeError('trial already invoked; prior preflight is not eligible for continuation')
            else:
                prior_setup = previous.get('setup_final') or {}
                prior_budget = prior_setup.get('budget') or {}
                if (previous.get('api_start_calls') != 0 or previous.get('audio_restored') is not True or
                        prior_setup.get('phase') != 'idle' or prior_budget.get('attempts') != self.expected_attempts or
                        prior_budget.get('pending_attempts') != 0):
                    raise RuntimeError('prior paid or unconfirmed operation cannot be repeated')
            self.output_dir = args.run_dir / 'continuation-001'
            self.image_prefix += '-continuation-001'
            continued = str(previous_path)
        elif getattr(args, 'continue_restored_preflight', False):
            raise RuntimeError('restored preflight does not exist')
        self.output_dir.mkdir(parents=True, mode=0o700, exist_ok=False)
        self.ws = None
        self.token = None
        self.image_counter = 0
        self.called = False
        self.meters = []
        self.meter_sources = {}
        self.audio_devices = None
        self.target_process = None
        self.selection_reference = None
        self.dots_hangup_attempted = False
        self.app_mic_selection_attempted, self.app_mic_selected = False, None
        self.return_sink = self.return_stream = self.setup_server = None
        self.result = {'started_at': stamp(), 'api_start_calls': 0,
                       'selection_method': 'composite-call-correlation-v1',
                       'events': [], 'quality': 'not-evaluated'}
        if continued:
            self.result['continued_from_restored_preflight'] = continued

    def event(self, kind, **fields):
        self.result['events'].append({'at': stamp(), 'kind': kind, **fields})

    def action(self, action, settings=None):
        message = {'action': action, 'token': self.token}
        if settings is not None:
            message['settings'] = settings
        self.ws.send(json.dumps(message))
        response = json.loads(self.ws.recv(timeout=8))
        self.event('public-action', action=action, ok=response.get('ok'),
                   phase=response.get('phase'),
                   audio_phase=(response.get('external_audio') or {}).get('phase'))
        if action == 'cancel' and response.get('action') == action and response.get('phase') == 'finished':
            # Closure can win the race after a running snapshot. Preserve the
            # actual refused cancel, but collect its already-finished result.
            return response
        if response.get('action') != action or response.get('ok') is not True:
            raise RuntimeError('public action refused: ' + action)
        return response

    def camera(self):
        a = self.args
        desktop.point(a.window, a.pid, a.start_ticks, 26, 202, a.size, False)
        name = f'{self.image_prefix}-image-{self.image_counter:03d}.png'
        self.image_counter += 1
        subprocess.run([sys.executable, '-B', str(Path(desktop.__file__)),
                        '--window', hex(a.window), '--pid', str(a.pid),
                        '--start-ticks', str(a.start_ticks), '--capture', name],
                       check=True, timeout=22, stdout=subprocess.DEVNULL)
        path = IMAGES / name
        self.event('image', path=str(path))
        return QImage(str(path))

    def click(self, x, y):
        a = self.args
        return desktop.point(a.window, a.pid, a.start_ticks, x, y, a.size, True)

    def monitor_call_ui(self):
        """Only positive remote-end evidence stops an established call via UI.

        A missing screenshot or changed layout does not prove media failure.
        Keep the existing audio-route/runner checks active in those cases.
        """
        try:
            ui_state = monitored_call_ui(self.camera())
        except Exception as error:
            self.event('dots-ui-watch-failed', error_class=type(error).__name__)
            return None
        if ui_state == 'remote-end':
            return 'dots-remote-end'
        if ui_state == 'unknown':
            self.event('dots-ui-watch-unknown')
        return None

    def stop_meters(self):
        pending, errors = [], []
        for meter in self.meters:
            try:
                meter.close()
            except Exception as error:
                pending.append(meter)
                errors.append(error)
        self.meters = pending
        if errors:
            raise errors[0]

    def start_meters(self, devices):
        for name in ('caller', 'return'):
            self.meters.append(Meter(devices[name] + '.monitor', self.output_dir / (name + '.wav')))

    def bind_meter_sources(self, devices):
        sources = pactl(['list', 'sources'])
        for name in ('caller', 'return'):
            rows = [s for s in sources if s.get('name') == devices[name] + '.monitor']
            if len(rows) != 1:
                raise RuntimeError('dedicated-monitor-unavailable')
            self.meter_sources[name] = ExternalAudio._device_identity(rows[0])

    def verify_meters(self):
        """Verify both owned recorder processes are attached to their monitors."""
        if len(self.meters) != 2 or set(self.meter_sources) != {'caller', 'return'}:
            raise RuntimeError('dedicated-recorders-unavailable')
        sources, recordings = pactl(['list', 'sources']), pactl(['list', 'source-outputs'])
        ready = True
        for name, meter in zip(('caller', 'return'), self.meters):
            expected = self.meter_sources[name]
            matches = [s for s in sources if s.get('name') == expected['name']]
            if len(matches) != 1 or ExternalAudio._device_identity(matches[0]) != expected:
                raise RuntimeError('dedicated-monitor-changed')
            if meter.process.poll() is not None:
                raise RuntimeError('dedicated-recorder-exited')
            attached = [r for r in recordings if
                        (r.get('properties') or {}).get('application.process.id') == str(meter.process.pid)]
            if len(attached) > 1 or (attached and attached[0].get('source') != expected['index']):
                raise RuntimeError('dedicated-recorder-source-changed')
            if not attached or meter.snapshot()['bytes'] < 320:
                ready = False
        return ready

    def sample_streams(self, label, timer=None, expected_mic=None):
        captures = [stream_metadata(r, 'source') for r in chatgpt_recorders()]
        outputs = [stream_metadata(r, 'sink') for r in pactl(['list', 'sink-inputs'])
                   if (r.get('properties') or {}).get('application.process.binary') == 'ChatGPT']
        for row in captures + outputs:
            stream_key(row)
        if len(captures) > 1:
            raise RuntimeError('multiple-desktop-captures')
        if captures:
            identity = ExternalAudio._process_identity(captures[0]['pid'])
            if not identity or not descendant_of_window(identity, self.args):
                raise RuntimeError('desktop-process-not-owned')
            if self.target_process is not None and identity != self.target_process:
                raise RuntimeError('process-instance-changed')
            self.target_process = identity
        elif self.target_process and label not in {'after-hangup', 'before-hangup'}:
            raise RuntimeError('dedicated-capture-ended')
        if self.target_process and ExternalAudio._process_identity(self.target_process['pid']) != self.target_process:
            if label != 'after-hangup':
                raise RuntimeError('process-instance-changed')
        if expected_mic is not None:
            expected_index = expected_mic.get('index') if isinstance(expected_mic, dict) else None
            valid_expected = type(expected_index) is int and expected_index >= 0
            checks = {'expected_source': valid_expected}
            if captures:
                checks.update(source=(valid_expected and type(captures[0].get('source')) is int and
                                      captures[0]['source'] == expected_index),
                              uncorked=captures[0].get('corked') is False,
                              unmuted=captures[0].get('mute') is False)
            if not all(checks.values()):
                # Keep the first rejected observation separate from selectable
                # samples. Ownership/multiple-capture checks above still fail
                # first; this contains existing metadata, never audio or keys.
                self.result.setdefault('capture_rejection', {
                    'at': stamp(), 'clock': time.monotonic(), 'label': label, 'timer': timer,
                    'expected_source': expected_index, 'expected_source_type': type(expected_index).__name__,
                    'capture_count': len(captures), 'captures': [dict(row, source_type=type(row.get('source')).__name__,
                        corked_type=type(row.get('corked')).__name__, mute_type=type(row.get('mute')).__name__)
                        for row in captures],
                    'target_process': dict(self.target_process) if self.target_process else None,
                    'checks': checks})
                raise RuntimeError('dedicated-capture-unavailable')
        process = self.target_process
        paired = [s for s in outputs if process and s['pid'] == process['pid']]
        sample = {'at': stamp(), 'clock': time.monotonic(), 'label': label,
                  'timer': timer, 'capture_count': len(captures), 'captures': captures,
                  'target_process': process, 'same_process_playback_count': len(paired) if process else None,
                  'same_process_playback': paired,
                  'chatgpt_playback_before_pairing': outputs if not process else []}
        if not process:
            sample['processes'] = {s['pid']: ExternalAudio._process_identity(s['pid']) for s in outputs}
            if any(value is None for value in sample['processes'].values()):
                raise RuntimeError('baseline-process-unavailable')
        self.result.setdefault('stream_samples', []).append(sample)
        return sample

    def verify_devices(self, devices, mic, caller):
        sources, sinks = pactl(['list', 'sources']), pactl(['list', 'sinks'])
        found_mic = [s for s in sources if s['name'] == devices['mic']]
        found_caller = [s for s in sinks if s['name'] == devices['caller']]
        if (len(found_mic) != 1 or ExternalAudio._device_identity(found_mic[0]) != mic or
                (getattr(self, 'expected_attempts', 0) >= 9 and found_mic[0].get('mute') is not False) or
                len(found_caller) != 1 or ExternalAudio._device_identity(found_caller[0]) != caller):
            raise RuntimeError('audio-identity-or-isolation-changed')

    def verify_route(self, reference, selected, devices, mic, caller, label='watch'):
        self.verify_devices(devices, mic, caller)
        current = self.sample_streams(label)
        routed = [stream_metadata(r, 'sink') for r in pactl(['list', 'sink-inputs'])
                  if r.get('sink') == caller['index']]
        verify_selected_stream(reference, current, selected, caller['index'], routed)
        # Commit only a fully verified observation. Every caller shares this
        # reference from route setup through the API watch loop; using the
        # original baseline again would permit a disappeared peer to return.
        reference['same_process_playback'] = [dict(row) for row in current['same_process_playback']]
        reference['same_process_playback_count'] = len(reference['same_process_playback'])
        return current

    def verify_return(self, allow_adapter):
        if setup_server_identity() != self.setup_server:
            raise RuntimeError('setup-server-changed')
        rows = [s for s in pactl(['list', 'sinks']) if s.get('name') == self.return_sink['name']]
        if len(rows) != 1 or ExternalAudio._device_identity(rows[0]) != self.return_sink:
            raise RuntimeError('return-sink-changed')
        stream = return_stream_identity(pactl(['list', 'sink-inputs']), self.return_sink['index'],
                                        self.setup_server, ExternalAudio._process_identity, process_parent)
        if (stream and not allow_adapter) or (self.return_stream and stream != self.return_stream):
            raise RuntimeError('return-stream-changed')
        if stream and self.return_stream is None:
            self.return_stream = stream
            self.event('return-stream-confirmed', identity=stream)
            self.result['return_stream_observed'] = True

    def select_call_output(self, before, samples, devices, mic, caller):
        selected, evidence = select_changed_stream(before, samples, mic['index'])
        latest = samples[-1]
        # Recheck immediately around the public selection; scan pairs the
        # dedicated recording, but does not itself prove call correspondence.
        self.verify_devices(devices, mic, caller)
        again = self.sample_streams('before-route')
        try:
            verify_selected_snapshot(latest, again, selected)
        except RuntimeError as error:
            raise RuntimeError('playback-changed-before-route') from error
        if any(r.get('sink') == caller['index'] for r in pactl(['list', 'sink-inputs'])):
            raise RuntimeError('dedicated-sink-not-empty')
        latest = again
        candidates = self.action('audio-scan').get('candidates', [])
        matches = [c for c in candidates if c.get('serial') == selected[1] and c.get('pid') == selected[2]]
        if len(matches) != 1:
            raise RuntimeError('public-candidate-mismatch')
        self.verify_devices(devices, mic, caller)
        again = self.sample_streams('before-route-move')
        try:
            verify_selected_snapshot(latest, again, selected)
        except RuntimeError as error:
            raise RuntimeError('playback-changed-before-route') from error
        if any(r.get('sink') == caller['index'] for r in pactl(['list', 'sink-inputs'])):
            raise RuntimeError('dedicated-sink-not-empty')
        latest = again
        self.action('audio-route', {'serial': selected[1], 'isolated': True})
        reference = dict(latest)
        reference['same_process_playback'] = [dict(row, sink=caller['index']) if stream_key(row) == selected
                                              else dict(row) for row in latest['same_process_playback']]
        self.verify_route(reference, selected, devices, mic, caller, 'after-route')
        self.action('audio-confirm', {'manual_steps': True})
        self.verify_route(reference, selected, devices, mic, caller, 'after-confirm')
        self.event('stream-selected', index=selected[0], serial=selected[1], pid=selected[2], **evidence)
        return reference, selected

    def stop_early(self, reason, *, hangup=False):
        """Request the media gate before hangup, even if status is unavailable."""
        self.result['early_stop'] = reason
        try:
            self.action('cancel')
        except Exception:
            self.result['cancel_unconfirmed'] = True
            raise
        finally:
            try:
                if hangup:
                    self.hangup_dots()
            finally:
                self.stop_meters()

    def stop_and_hangup(self, reason):
        """Don't defer Dots hangup until the runner's possibly slow cleanup."""
        self.event('early-stop', reason=reason)
        self.stop_early(reason, hangup=True)

    def runner_stopping_hangup(self):
        # The runner may already have gated or released the capture; that is
        # expected during normal closure, not a new live-route failure.
        self.runner_ending = True
        try:
            self.hangup_dots()
        finally:
            self.stop_meters()

    def desktop_capture_quiescent(self):
        """Do not change the app microphone if capture identity is unknown."""
        rows = pactl(['list', 'source-outputs'])
        if not isinstance(rows, list):
            raise RuntimeError('capture inventory unavailable')
        for row in rows:
            if not isinstance(row, dict) or type(row.get('source')) is not int or not isinstance(row.get('properties'), dict):
                raise RuntimeError('capture inventory unavailable')
            props = row['properties']
            if (props.get('application.process.binary') == 'ChatGPT' or
                    (self.target_process and props.get('application.process.id') == self.target_process['pid'])):
                return False
            if not props.get('application.process.binary'):
                devices = self.audio_devices or {}
                sources = pactl(['list', 'sources'])
                monitors = [s for s in sources
                            if s.get('name') == devices.get('return', '') + '.monitor']
                microphones = [s for s in sources if s.get('name') == devices.get('mic')]
                if (len(monitors) != 1 or len(microphones) != 1 or
                        not ExternalAudio._owner_matches(row.get('owner_module'), microphones[0].get('owner_module')) or
                        type(row.get('index')) is not int or row['source'] != monitors[0].get('index') or
                        props.get('media.name') != 'DenwaMate_Dots_microphone input'):
                    raise RuntimeError('capture identity unavailable')
        return True

    def monitor_safety_route(self, reference, selected, devices, mic, caller):
        """Fail closed on a changed or unreadable live route."""
        stage = 'route'
        try:
            self.verify_route(reference, selected, devices, mic, caller)
            if self.expected_attempts >= 9:
                stage = 'return'
                self.verify_return(True)
            stage = 'recorders'
            if not self.verify_meters():
                raise RuntimeError('dedicated-recorders-not-ready')
        except Exception as error:
            # Keep the boundary without persisting exception text, which may
            # contain unrelated process or device information.
            self.event('audio-watch-failed', stage=stage, error_class=type(error).__name__,
                       reason_code=audio_watch_reason(stage, error))
            self.stop_and_hangup('audio-identity-or-isolation-changed')
            return False
        return True

    def wait_owned_sink_quiescent(self, caller, seconds=3):
        """Allow transient streams to end without moving or recording them."""
        if caller is None:
            return False
        deadline = time.monotonic() + seconds
        while True:
            try:
                sinks = [s for s in pactl(['list', 'sinks']) if s.get('name') == caller['name']]
                monitors = [s for s in pactl(['list', 'sources'])
                            if s.get('name') == caller['name'] + '.monitor']
                if (len(sinks) != 1 or ExternalAudio._device_identity(sinks[0]) != caller or
                        len(monitors) != 1 or monitors[0].get('owner_module') != caller['owner_module']):
                    return False
                inputs = pactl(['list', 'sink-inputs'])
                outputs = pactl(['list', 'source-outputs'])
                if (not any(r.get('sink') == caller['index'] for r in inputs) and
                        not any(r.get('source') == monitors[0]['index'] for r in outputs) and
                        not chatgpt_recorders(outputs)):
                    return True
            except (KeyError, ValueError, OSError, subprocess.SubprocessError):
                return False
            if time.monotonic() >= deadline:
                return False
            time.sleep(.15)

    def release_audio_when_safe(self, caller):
        try:
            self.action('audio-release')
        except RuntimeError:
            # A foreign stream can remain briefly after Dots has hung up. The
            # public release must not unload its sink while it is in use.
            if not self.wait_owned_sink_quiescent(caller):
                raise
            self.action('audio-release')

    def cancel_if_active(self, current):
        """Use setup state only; a separate HTTP state cannot veto the gate."""
        if current['phase'] in {'prepared', 'starting', 'running'}:
            return self.action('cancel')
        return current

    def hangup_dots(self):
        """End only the app called here; retain UI failures even if recovered."""
        if not self.called or getattr(self, 'dots_hangup_attempted', False):
            return
        self.dots_hangup_attempted = True
        a = self.args
        try:
            current = self.sample_streams('before-hangup')
            reference = getattr(self, 'selection_reference', None)
            if reference and (current['captures'] != reference['captures'] or
                              current['target_process'] != reference['target_process']):
                if (getattr(self, 'runner_ending', False) and not current['captures'] and
                        current['target_process'] == reference['target_process']):
                    self.event('before-hangup-capture-changed-while-closing')
                else:
                    self.result.setdefault('early_stop', 'audio-identity-or-isolation-changed')
                    self.event('before-hangup-capture-changed')
        except Exception:
            self.result['before_hangup_metadata_unconfirmed'] = True
        try:
            if hangup_visible(self.camera()):
                self.click(546, 183)
                self.event('dots-hangup')
            elif chatgpt_recorders():
                raise RuntimeError('hangup control changed')
        except Exception:
            self.result['ui_hangup_unconfirmed'] = True

        def recording_stopped():
            deadline = time.monotonic() + 2
            while chatgpt_recorders():
                if time.monotonic() >= deadline:
                    return False
                time.sleep(.1)
            return True

        try:
            if recording_stopped():
                return
            # A failed image/click must not leave this known owned call alive.
            # Recheck the process instance before the existing SIGTERM fallback.
            stat = Path(f'/proc/{a.pid}/stat').read_text().rsplit(')', 1)[1].split()
            if (int(stat[19]) != a.start_ticks or
                    os.readlink(f'/proc/{a.pid}/exe') != '/usr/lib/chatgpt/ChatGPT'):
                raise RuntimeError('owned desktop process changed')
            os.kill(a.pid, signal.SIGTERM)
            self.event('owned-dots-sigterm')
            if not recording_stopped():
                raise RuntimeError('owned desktop recording did not stop')
        except Exception:
            self.result['desktop_cleanup_unconfirmed'] = True

    def run(self):
        a = self.args
        import dots_nonbilling_probe as probe
        status = final = caller = None
        stage = 'initial'
        def interrupted(_signum, _frame):
            raise InterruptedError('trial interrupted')
        previous_sigterm = signal.signal(signal.SIGTERM, interrupted)
        try:
            if not audio_restored():
                raise RuntimeError('initial desktop/audio conditions changed')
            baseline_info = pactl(['info'])
            audio_baseline = (baseline_info['default_source_name'], baseline_info['default_sink_name'])
            if self.expected_attempts >= 9:
                try:
                    original_mic_page = probe.require_original_mic_page(self)
                except RuntimeError as error:
                    if str(error) == 'original-app-microphone-not-confirmed':
                        self.result['blocked_reason'] = 'original-app-microphone-not-confirmed'
                    raise
            elif not phone_visible(self.camera()):
                raise RuntimeError('initial desktop/audio conditions changed')
            ws = connect(setup_url(), origin=BASE, proxy=None,
                         open_timeout=3, close_timeout=1)
            try:
                ready = json.loads(ws.recv(timeout=3))
                self.token = ready['token']
                budget = ready.get('budget') or {}
                self.result['preflight'] = {
                    'phase': ready.get('phase'), 'key_state': ready.get('key_state'),
                    'audio_phase': (ready.get('external_audio') or {}).get('phase'),
                    'budget': {key: budget.get(key) for key in
                               ('attempts', 'pending_attempts', 'allowed', 'reason')},
                }
                if not ready_for_trial(ready, self.expected_attempts):
                    self.result['blocked_reason'] = 'public-readiness'
                    raise RuntimeError('saved-key/budget/owner conditions changed')
            except BaseException:
                # The socket is only an observer until readiness is accepted.
                # Never cancel or release another operation from this preflight.
                ws.close()
                raise
            self.ws = ws
            if self.expected_attempts >= 9:
                self.setup_server = setup_server_identity()
            stage = 'audio-prepare'
            prepared = self.action('audio-prepare')
            devices = prepared['external_audio']['devices']
            self.audio_devices = devices
            mic = ExternalAudio._device_identity(next(s for s in pactl(['list', 'sources']) if s['name'] == devices['mic']))
            caller = ExternalAudio._device_identity(next(s for s in pactl(['list', 'sinks']) if s['name'] == devices['caller']))
            self.verify_devices(devices, mic, caller)
            if self.expected_attempts >= 9:
                self.return_sink = ExternalAudio._device_identity(next(s for s in pactl(['list', 'sinks']) if s['name'] == devices['return']))
                self.verify_return(False)
                self.result['expected_app_mic'] = {key: mic[key] for key in ('name', 'index', 'serial', 'owner_module')}
                stage = 'app-microphone-selection'
                probe.await_explicit_mic_selection(self, devices, mic, caller, original_mic_page)
            before = self.sample_streams('before-start')
            if before['captures'] or any(r.get('sink') == caller['index'] for r in pactl(['list', 'sink-inputs'])):
                raise RuntimeError('desktop-or-dedicated-sink-not-idle')
            if not phone_visible(self.camera()):
                raise RuntimeError('call control changed')
            stage = 'dots-call-and-selection'
            # The click may take effect even if its response fails.
            self.called = True
            self.click(613, 120)
            self.event('dots-start')
            deadline = time.monotonic() + 15
            timer = timer_at = None
            next_image = 0
            samples = []
            while time.monotonic() < deadline:
                samples.append(self.sample_streams('call', timer=timer, expected_mic=mic))
                self.verify_devices(devices, mic, caller)
                if timer_at is not None and time.monotonic() - timer_at >= .8:
                    break
                if time.monotonic() >= next_image:
                    image = self.camera()
                    visible_timer = timer_text(image) if hangup_visible(image) else None
                    if visible_timer is not None and timer is None:
                        timer, timer_at = visible_timer, time.monotonic()
                        self.event('dots-timer', value=timer)
                    elif timer is not None and visible_timer is None:
                        raise RuntimeError('dots-call-ui-lost')
                    next_image = time.monotonic() + .4
                time.sleep(.15)
            if timer is None or timer_at is None or time.monotonic() - timer_at < .8:
                raise RuntimeError('Dots call timer not observed')
            reference, selected = self.select_call_output(before, samples, devices, mic, caller)
            self.selection_reference = reference
            self.start_meters(devices)
            self.bind_meter_sources(devices)
            deadline = time.monotonic() + 5
            while True:
                self.verify_route(reference, selected, devices, mic, caller, 'before-prepare')
                if self.verify_meters():
                    self.event('dedicated-recorders-confirmed', monitors=self.meter_sources)
                    break
                if time.monotonic() >= deadline:
                    raise RuntimeError('dedicated-recorders-not-ready')
                time.sleep(.2)
            settings = {**TRIAL_SETTINGS, 'key': '', 'live_consent': True,
                        'backend_consent': True, 'spec_reviewed': True, 'external_audio_consent': True}
            if self.expected_attempts == 9:
                settings['live_audio_capture'] = str(self.output_dir)
            prepared = self.action('prepare', settings)
            if not prepared_trial_matches(prepared, self.expected_attempts):
                raise RuntimeError('captured-preparation-mismatch')
            # Acknowledged request, not independent proof of provider-side behaviour.
            self.result['prepare_requested'] = dict(TRIAL_SETTINGS)
            self.verify_route(reference, selected, devices, mic, caller, 'before-start-api')
            if self.expected_attempts >= 9:
                self.verify_return(False)
            if not self.verify_meters():
                raise RuntimeError('dedicated-recorders-not-ready')
            if not prepared_trial_matches(self.action('status'), self.expected_attempts):
                raise RuntimeError('captured-preparation-changed')
            # This is the only paid-start call. No direct greeting injection.
            stage = 'api-start-and-monitor'
            self.result['api_start_calls'] = 1
            self.result['api_started_at'] = stamp()
            # Include the start acknowledgement wait in the controller clock.
            start = time.monotonic()
            self.action('start')
            inactivity = InactivityWatch(start)
            cancelled = False
            next_image = time.monotonic() + 2
            # Separate bounded startup and final collection from 300 seconds
            # of admitted media; the runner measures the actual call origin.
            collection_deadline = start + 60 + TRIAL_SETTINGS['elapsed'] + 40
            warnings = set()
            while time.monotonic() < collection_deadline:
                setup = self.action('status')
                status = public_status()
                inbound, outbound = [m.snapshot() for m in self.meters]
                elapsed = time.monotonic() - start
                self.event('observation', elapsed=round(elapsed, 3), phase=setup['phase'],
                           state=status.get('state'), ai_packets=status.get('ai_packets'),
                           binding=status.get('binding'), external=status.get('external_caller'),
                           delegation=status.get('delegation_observation'), fields=status.get('fields'),
                           live_input_activity=status.get('live_input_activity'), no_response=status.get('no_response'),
                           transcript=status.get('transcript'), caller_meter=inbound, return_meter=outbound)
                if setup['phase'] == 'finished':
                    self.runner_stopping_hangup()
                    final = setup
                    break
                if setup['phase'] == 'stopping' or status.get('state') in {'ending', 'ended'}:
                    # The runner is already closing; don't mistake its normal
                    # device release for a new routing failure and cancel again.
                    self.runner_stopping_hangup()
                    while time.monotonic() < collection_deadline:
                        setup = self.action('status')
                        if setup['phase'] == 'finished':
                            final = setup
                            status = public_status()
                            break
                        time.sleep(.2)
                    break
                now = time.monotonic()
                activity = inactivity.observe(now, inbound['last'], outbound['last'],
                                              setup['phase'], status.get('state'))
                if activity == 'warning':
                    self.event('audio-inactivity-warning', seconds=round(now - inactivity.last_activity, 3),
                               caller_last=inactivity.last_by_side['caller'],
                               return_last=inactivity.last_by_side['return'])
                reason = None
                counts = (status.get('external_caller') or {}).get('counts') or {}
                fragments = (status.get('transcript') or {}).get('fragments') or []
                turns = transcript_turns(fragments)
                greetings = [f for f in turns if f.get('speaker') == 'assistant'
                             and 'お電話ありがとうございます' in f.get('text', '')]
                spoken = {role: {re.sub(r'\s+', '', f.get('text', '')) for f in turns
                                 if f.get('speaker') == role and len(f.get('text', '')) >= 20}
                          for role in ('caller', 'assistant')}
                if time.monotonic() >= next_image:
                    reason = self.monitor_call_ui()
                    next_image = time.monotonic() + 2
                if reason is None:
                    try:
                        if not self.monitor_safety_route(reference, selected, devices, mic, caller):
                            cancelled = True
                    except Exception:
                        reason = 'audio-identity-or-isolation-changed'
                for warning, active in (
                    ('bounded-audio-queue-pressure', counts.get('input_overflow', 0) or counts.get('output_overflow', 0)),
                    ('accumulated-audio-delay', counts.get('input_stale', 0) + counts.get('output_stale', 0) > 15),
                    ('repeated-assistant-greeting', len(greetings) > 1),
                    ('possible-audio-echo', bool(spoken['caller'] & spoken['assistant']))):
                    if active and warning not in warnings:
                        self.event('quality-warning', reason=warning)
                        warnings.add(warning)
                if reason and not cancelled:
                    self.stop_and_hangup(reason)
                    cancelled = True
                if cancelled:
                    # Meters are already stopped; the next loop only collects closure.
                    while time.monotonic() < collection_deadline:
                        setup = self.action('status')
                        if setup['phase'] == 'finished':
                            final = setup
                            status = public_status()
                            break
                        time.sleep(.2)
                    break
                time.sleep(.3)
            if final is None:
                raise RuntimeError('runner terminal not observed within collection window')
            self.result['runner'] = final['result']
            self.result['public_final'] = status
        except Exception as error:
            # No transport exception text, headers, token or input key is logged.
            self.result['failure_class'] = type(error).__name__
            self.result['failure_stage'] = stage
            self.event('operation-failed', stage=stage)
            if stage == 'dots-call-and-selection' and isinstance(error, (RuntimeError, ValueError)):
                known = {'call-or-baseline-unavailable', 'dedicated-capture-unavailable',
                         'process-instance-changed', 'ambiguous-playback-identity',
                         'recording-or-process-changed', 'playback-candidates-changed',
                         'unsupported-playback-change', 'playback-state-not-stable',
                         'call-output-ambiguous', 'call-output-not-stable-or-correlated',
                         'dedicated-capture-ended', 'multiple-desktop-captures',
                         'desktop-process-not-owned', 'dots-call-ui-lost',
                         'playback-changed-before-route', 'public-candidate-mismatch',
                         'dedicated-sink-not-empty', 'dedicated-sink-not-isolated'}
                if str(error) in known:
                    self.result['blocked_reason'] = str(error)
        finally:
            signal.signal(signal.SIGTERM, signal.SIG_IGN)
            if self.ws is not None:
                try:
                    try:
                        current = self.action('status')
                    except Exception:
                        self.event('setup-status-unavailable', stage='cancellation')
                        current = self.action('cancel')
                    if current['phase'] in {'prepared', 'starting', 'running', 'stopping'}:
                        current = self.cancel_if_active(current)
                        # An unexpected status/route failure must not keep the
                        # Dots call alive while terminal collection waits.
                        self.hangup_dots()
                        deadline = time.monotonic() + 25
                        while time.monotonic() < deadline:
                            current = self.action('status')
                            if current['phase'] in {'idle', 'finished'}:
                                break
                            time.sleep(.2)
                        else:
                            self.result['runner_cleanup_unconfirmed'] = True
                    if current.get('result') and 'runner' not in self.result:
                        self.result['runner'] = current['result']
                        try:
                            self.result['public_final'] = public_status()
                        except Exception:
                            self.result['public_status_unconfirmed'] = True
                except Exception:
                    self.result['cancel_unconfirmed'] = True
            self.hangup_dots()
            try:
                self.stop_meters()
            except Exception:
                self.result['meter_cleanup_unconfirmed'] = True
            if self.expected_attempts >= 9:
                try:
                    # Do not switch the app back to its physical default while
                    # any desktop capture is still alive or cannot be listed.
                    if self.called and not self.desktop_capture_quiescent():
                        raise RuntimeError('desktop recording still active')
                    probe.restore_app_mic(self)
                except Exception:
                    self.result['app_mic_restored'] = False
                    self.result['app_mic_restore_unconfirmed'] = True
            if self.called:
                try:
                    self.sample_streams('after-hangup')
                except Exception:
                    self.result['after_hangup_metadata_unconfirmed'] = True
            if self.ws is not None:
                try:
                    current = self.action('status')
                    if current['external_audio']['phase'] != 'idle':
                        self.release_audio_when_safe(caller)
                    current = self.action('status')
                    self.result['setup_final'] = {k: current[k] for k in
                                                  ('phase', 'result', 'key_state', 'budget', 'external_audio')}
                except Exception:
                    self.result['audio_release_unconfirmed'] = True
                self.ws.close()
            try:
                self.result['audio_restored'] = audio_restored(locals().get('audio_baseline'))
            except Exception:
                self.result['audio_restored'] = False
                self.result['audio_restoration_unconfirmed'] = True
            self.result['ended_at'] = stamp()
            self.result['reception_outcome'] = reception_outcome(self.result)
            path = self.output_dir / 'result.json'
            with path.open('x', encoding='utf-8') as output:
                json.dump(self.result, output, ensure_ascii=False, indent=2)
            os.chmod(path, 0o600)
            signal.signal(signal.SIGTERM, previous_sigterm)
        print(json.dumps({'result': str(self.output_dir / 'result.json'),
                          'api_start_calls': self.result['api_start_calls'],
                          'runner': self.result.get('runner'),
                          'audio_restored': self.result['audio_restored'],
                          'quality': self.result['quality']}, ensure_ascii=False))
        return 0 if trial_succeeded(self.result) else 2


def check_meter_failure_cleanup():
    """Recorder failures must not prevent owned monitor cleanup; no real audio."""
    import io
    from unittest.mock import Mock, patch

    # Keep the entire admitted conversation, including activity after the old
    # 90-second cap and separate startup/close time. Exercise real WAV writing
    # in memory so this regression never opens a device or creates a recording.
    seconds = (api_budget.CONVERSATION_SECONDS + api_budget.STARTUP_GRACE_SECONDS +
               api_budget.CLOSE_GRACE_SECONDS)
    pcm = bytes(90 * 16000) + struct.pack('<h', 1000) * ((seconds - 90) * 8000)
    process = Mock(stdout=io.BytesIO(pcm))
    process.poll.return_value = None
    thread = Mock()
    thread.is_alive.return_value = False
    saved = io.BytesIO()
    writer = wave.open(saved, 'wb')
    with patch.object(subprocess, 'Popen', return_value=process), patch.object(
            threading, 'Thread', return_value=thread), patch.object(
            wave, 'open', return_value=writer), patch.object(os, 'chmod'):
        meter = Meter('dm_dots_' + 'a' * 32 + '_caller.monitor', Path('unused.wav'))
        meter.read()
        assert meter.snapshot()['bytes'] == len(pcm), 'five-minute recording was truncated'
        assert meter.snapshot()['last'] is not None, 'post-90-second activity was lost'
        meter.close()
    saved.seek(0)
    with wave.open(saved, 'rb') as recording:
        assert recording.getnframes() == seconds * 8000
        assert recording.readframes(recording.getnframes()) == pcm

    failures = []
    process = Mock(stdout=io.BytesIO())
    process.poll.return_value = None
    with patch.object(subprocess, 'Popen', return_value=process), patch.object(
            threading.Thread, 'start', side_effect=RuntimeError('fixture thread startup')):
        try:
            Meter('dm_dots_' + 'a' * 32 + '_caller.monitor', Path('unused.wav'))
        except RuntimeError:
            pass
        else:
            raise AssertionError('thread startup failure must propagate')
    if not process.terminate.called or not process.wait.called or not process.stdout.closed:
        failures.append('spawned recorder lost on thread startup failure')

    owner = object.__new__(Trial)
    owner.output_dir, owner.meters = Path('unused'), []
    first = Mock()
    devices = {name: 'dm_dots_' + 'a' * 32 + '_' + name for name in ('caller', 'return')}
    with patch.object(sys.modules[__name__], 'Meter', side_effect=[first, OSError('fixture second spawn')]):
        try:
            owner.start_meters(devices)
        except OSError:
            pass
        else:
            raise AssertionError('second recorder startup failure must propagate')
    owner.stop_meters()
    if first.close.call_count != 1:
        failures.append('first recorder lost on second startup failure')

    first, second = Mock(), Mock()
    first.close.side_effect = OSError('fixture WAV write failure')
    owner.meters = [first, second]
    try:
        owner.stop_meters()
    except Exception:
        pass
    else:
        raise AssertionError('cleanup failure must remain visible')
    if second.close.call_count != 1 or owner.meters != [first]:
        failures.append('WAV failure skips another recorder or loses cleanup retry')

    # Exercise the actual close ordering, not only mocked close callbacks.
    processes = [Mock(stdout=io.BytesIO()), Mock(stdout=io.BytesIO())]
    threads = [Mock(), Mock()]
    for process in processes:
        process.poll.return_value = None
    for thread in threads:
        thread.is_alive.return_value = False
    owner.meters = []
    with patch.object(subprocess, 'Popen', side_effect=processes), patch.object(
            threading, 'Thread', side_effect=threads), patch.object(
            wave, 'open', side_effect=OSError('fixture WAV storage failure')):
        owner.start_meters(devices)
        try:
            owner.stop_meters()
        except OSError:
            pass
        else:
            raise AssertionError('WAV storage failure must remain visible')
    if not all(p.terminate.called and p.wait.called and p.stdout.closed for p in processes):
        failures.append('WAV storage failure leaves a recorder process open')
    assert not failures, '; '.join(failures)


def check_inactivity_regression():
    """Recorded fixed meter clocks and the Scout fixture; no devices or API."""
    from unittest.mock import Mock, patch

    assert not observed_responses_reached({}, 10)
    assert not observed_responses_reached({'delegation_observation': {'availability': 'not_observed', 'counts': None}}, 10)
    assert not observed_responses_reached({'delegation_observation': {'availability': 'observed', 'counts': {'response_created': 9}}}, 10)
    assert observed_responses_reached({'delegation_observation': {'availability': 'observed', 'counts': {'response_created': 10}}}, 10)
    assert observed_responses_reached({'delegation_observation': {'availability': 'observed', 'counts': {'response_completed': 10}}}, 10)

    watch = InactivityWatch(1.0)
    assert watch.observe(5.0, 4.0, 5.0, 'running', 'mock-ai') is None
    assert watch.observe(16.999, 4.0, 5.0, 'running', 'mock-ai') is None
    assert watch.observe(17.0, 4.0, 5.0, 'running', 'mock-ai') == 'warning'
    assert watch.observe(17.1, 4.0, 5.0, 'running', 'mock-ai') is None
    assert watch.observe(22.999, 4.0, 5.0, 'running', 'mock-ai') is None
    assert watch.observe(23.0, 4.0, 5.0, 'running', 'mock-ai') is None

    # Either side independently resets the general clock, even if the other
    # side never started. A new interval can emit its own warning.
    watch = InactivityWatch(0.0)
    assert watch.observe(12.0, None, None, 'starting', None) == 'warning'
    assert watch.observe(18.0, None, None, 'starting', None) is None
    assert watch.observe(18.1, 18.0, None, 'running', None) is None
    assert watch.observe(29.999, 18.0, None, 'running', None) is None
    assert watch.observe(30.0, 18.0, None, 'running', None) == 'warning'
    assert watch.observe(35.0, 18.0, 35.0, 'running', None) is None
    assert watch.observe(52.999, 18.0, 35.0, 'running', None) == 'warning'
    assert watch.observe(53.0, 18.0, 35.0, 'running', None) is None
    assert watch.observe(100.0, 18.0, 35.0, 'finished', 'ended') is None
    assert watch.observe(100.0, 18.0, 35.0, 'running', 'ending') is None

    recorded = json.loads((RUNS / 'dots-live-trial8-20261112' / 'continuation-001' / 'result.json').read_text())
    samples = [event for event in recorded['events'] if event.get('kind') == 'observation']
    first = next(event for event in samples if event['elapsed'] >= 14.706)
    last = samples[-1]
    caller, returned = first['caller_meter']['last'], first['return_meter']['last']
    assert caller is not None and returned >= caller
    assert last['caller_meter']['last'] == caller and last['return_meter']['last'] == returned
    watch = InactivityWatch(caller - 5)
    assert watch.observe(returned, caller, returned, 'running', 'mock-ai') is None
    assert watch.observe(returned + 11.999, caller, returned, 'running', 'mock-ai') is None
    assert watch.observe(returned + 12, caller, returned, 'running', 'mock-ai') == 'warning'
    assert watch.observe(returned + 18, caller, returned, 'running', 'mock-ai') is None

    # The runtime's separate per-call guard starts only on a locally delivered
    # question; quiet PCM, a connection and an instruction are not speech.
    from incoming_trial import NoResponseWatch
    def observation(events=(), speech=0, voice=0):
        return {'timeline': list(events), 'input_speech_epoch': speech,
                'output_sequence': max((e[1] for e in events if e[0] == 'audio'), default=0),
                'output_voice_epoch': voice}
    def delivered(text, events, _):
        return bool(text and any(e[0] == 'audio' and e[3] for e in events))
    q = [('assistant', 1, 'ご用件をお聞かせください'), ('audio', 1, {}, True)]
    quiet = observation(q, voice=1)
    guard = NoResponseWatch(observation())
    assert guard.observe(0, quiet, False, delivered) is None and guard.state == 'waiting'
    assert guard.observe(17.9, quiet, False, delivered) is None
    assert guard.observe(18, quiet, True, delivered) is None  # Required backend processing.
    assert guard.observe(35.9, quiet, False, delivered) is None
    assert guard.observe(36, quiet, False, delivered) == 'prompt'
    guard.requested('prompt', 36, quiet)
    text_only = observation(q + [('assistant', 2, 'もしもし、お聞こえでしょうか')], voice=1)
    assert guard.observe(47.9, text_only, False, delivered) is None
    assert guard.observe(48, text_only, False, delivered) == 'finish'
    assert guard.prompt == 'unconfirmed' and guard.ending == 'not-requested'

    guard = NoResponseWatch(observation())
    guard.observe(0, quiet, False, delivered)
    assert guard.observe(18, quiet, False, delivered) == 'prompt'
    guard.requested('prompt', 18, quiet)
    spoken = observation(q + [('assistant', 2, 'もしもし、お聞こえでしょうか'), ('audio', 2, {}, True)], voice=2)
    assert guard.observe(19, spoken, False, delivered) is None and guard.prompt == 'sent'
    # A speech-like frame without text immediately restores normal reception.
    assert guard.observe(20, observation(spoken['timeline'], speech=1, voice=2), False, delivered) is None
    assert guard.state == 'question' and guard.prompt == 'not-requested'

    guard = NoResponseWatch(observation())
    guard.observe(0, quiet, False, delivered)
    guard.requested('prompt', 18, quiet)
    guard.observe(19, spoken, False, delivered)
    assert guard.observe(36.9, spoken, False, delivered) is None
    assert guard.observe(37, spoken, False, delivered) == 'ending'
    guard.requested('ending', 37, spoken)
    closing = observation(spoken['timeline'] + [('assistant', 3, '応答を確認できないため失礼します'),
                                                  ('audio', 3, {}, True)], voice=3)
    assert guard.observe(38, closing, False, delivered) == 'finish'
    assert guard.snapshot()['ending'] == 'sent'
    # Text with a silent frame cannot arm the watchdog.
    silent = observation([('assistant', 1, 'ご用件は何ですか'), ('audio', 1, {}, False)])
    guard = NoResponseWatch(observation())
    assert guard.observe(60, silent, False, delivered) is None and guard.state == 'question'
    # Trial 16's actual greeting asks for the matter without a question mark.
    actual_greeting = observation([('assistant', 1, 'はい、お電話ありがとうございます。試験用AI受付です。ご用件をお伺いします。どうぞ。'),
                                   ('audio', 1, {}, True)], voice=1)
    guard = NoResponseWatch(observation())
    assert guard.observe(0, actual_greeting, False, delivered) is None and guard.state == 'waiting'
    assert guard.observe(18, actual_greeting, False, delivered) == 'prompt'

    # Stop requests the gate first, without waiting on a separate HTTP status.
    owner = object.__new__(Trial)
    owner.result, owner.stop_meters = {}, Mock()
    owner.action = Mock(return_value={'phase': 'finished'})
    owner.stop_early('no-audio-activity-18s')
    assert owner.stop_meters.call_count == 1
    assert owner.action.call_args_list[0].args == ('cancel',) and owner.action.call_count == 1
    assert owner.result['early_stop'] == 'no-audio-activity-18s'
    owner.action = Mock(return_value={'phase': 'running'})
    with patch.object(sys.modules[__name__], 'public_status', return_value={'state': 'ending'}):
        owner.stop_early('no-audio-activity-18s')
    assert [call.args[0] for call in owner.action.call_args_list] == ['cancel']
    owner.action.reset_mock()
    with patch.object(sys.modules[__name__], 'public_status', return_value={'state': 'mock-ai'}):
        owner.stop_early('no-audio-activity-18s')
    assert [call.args[0] for call in owner.action.call_args_list] == ['cancel']


def check_status_failure_cancellation():
    """A failed optional HTTP observation must not veto a working WS cancel."""
    import io
    from contextlib import ExitStack
    from types import SimpleNamespace
    from unittest.mock import MagicMock, Mock, patch

    for failure in (OSError('fixture HTTP failure'), TimeoutError('fixture HTTP timeout'),
                    json.JSONDecodeError('fixture JSON failure', '', 0)):
        owner = object.__new__(Trial)
        owner.result, owner.stop_meters = {'events': []}, Mock()
        owner.action = Mock(return_value={'phase': 'running'})
        with patch.object(sys.modules[__name__], 'public_status', side_effect=failure) as status:
            owner.stop_early('no-audio-activity-18s')
        assert [call.args[0] for call in owner.action.call_args_list] == ['cancel'], (
            'HTTP failure prevented cancellation over the available setup socket')
        assert not status.called

    # Refused or unreadable initial readiness is observation only. It must not
    # cancel an already-running operation or release someone else's audio.
    for response in ({'token': 'fixture-only', 'phase': 'running', 'key_state': 'saved',
                      'external_audio': {'phase': 'idle'},
                      'budget': {'attempts': 7, 'pending_attempts': 0,
                                 'allowed': True, 'reason': 'within_plan'}},
                     TimeoutError('fixture readiness timeout')):
        observer = object.__new__(Trial)
        observer.args, observer.called, observer.ws = SimpleNamespace(), False, None
        observer.expected_attempts = 7
        observer.result = {'events': [], 'api_start_calls': 0, 'quality': 'not-evaluated'}
        observer.output_dir, observer.camera = MagicMock(), Mock()
        observer.output_dir.__truediv__.return_value.open.return_value = io.StringIO()
        observer.stop_meters, observer.hangup_dots, observer.action = Mock(), Mock(), Mock()
        socket = Mock()
        if isinstance(response, Exception):
            socket.recv.side_effect = response
        else:
            socket.recv.return_value = json.dumps(response)
        with ExitStack() as stack:
            stack.enter_context(patch.object(sys.modules[__name__], 'audio_restored', return_value=True))
            stack.enter_context(patch.object(sys.modules[__name__], 'phone_visible', return_value=True))
            stack.enter_context(patch.object(sys.modules[__name__], 'connect', return_value=socket))
            stack.enter_context(patch.object(os, 'chmod'))
            stack.enter_context(patch('sys.stdout', new=io.StringIO()))
            assert observer.run() == 2
        assert not observer.action.called and socket.close.call_count == 1
        assert observer.result['api_start_calls'] == 0 and observer.result['audio_restored'] is True

    # Keep the actionable, non-secret initial UI mismatch while leaving other
    # exception messages out of the result and never starting the public API.
    import dots_nonbilling_probe as probe
    for message, expected in (('original-app-microphone-not-confirmed', True),
                              ('other-private-fixture-error', False)):
        observer = object.__new__(Trial)
        observer.args, observer.called, observer.ws = SimpleNamespace(), False, None
        observer.expected_attempts = 12
        observer.result = {'events': [], 'api_start_calls': 0, 'quality': 'not-evaluated'}
        observer.output_dir = MagicMock()
        observer.output_dir.__truediv__.return_value.open.return_value = io.StringIO()
        observer.stop_meters, observer.hangup_dots, observer.action = Mock(), Mock(), Mock()
        with ExitStack() as stack:
            stack.enter_context(patch.object(sys.modules[__name__], 'audio_restored', return_value=True))
            stack.enter_context(patch.object(sys.modules[__name__], 'pactl', return_value={
                'default_source_name': 'source', 'default_sink_name': 'sink'}))
            stack.enter_context(patch.object(probe, 'require_original_mic_page', side_effect=RuntimeError(message)))
            stack.enter_context(patch.object(probe, 'restore_app_mic'))
            stack.enter_context(patch.object(sys.modules[__name__], 'connect'))
            stack.enter_context(patch.object(os, 'chmod'))
            stack.enter_context(patch('sys.stdout', new=io.StringIO()))
            assert observer.run() == 2
        assert (observer.result.get('blocked_reason') == 'original-app-microphone-not-confirmed') is expected
        assert observer.result['failure_stage'] == 'initial' and observer.result['api_start_calls'] == 0
        assert not observer.action.called and observer.result['audio_restored'] is True

    owner.action.reset_mock()
    with patch.object(sys.modules[__name__], 'public_status') as status:
        for phase in ('idle', 'finished', 'stopping'):
            assert owner.cancel_if_active({'phase': phase}) == {'phase': phase}
        assert not owner.action.called and not status.called
        owner.cancel_if_active({'phase': 'prepared'})
        assert owner.action.call_args.args == ('cancel',) and not status.called

    # Exercise the real finally block, including waiting for the WS result and
    # collecting restored audio, without any call, device, socket or file IO.
    owner = object.__new__(Trial)
    owner.args, owner.called, owner.ws = SimpleNamespace(), False, Mock()
    owner.expected_attempts = 7
    owner.result = {'events': [], 'api_start_calls': 1, 'quality': 'not-evaluated'}
    owner.stop_meters = Mock()
    owner.output_dir = MagicMock()
    owner.output_dir.__truediv__.return_value.open.return_value = io.StringIO()
    phases = iter(({'phase': 'running'}, {'phase': 'stopping'},
                   {'phase': 'finished', 'result': {'finalization': 'closed'}},
                   {'phase': 'finished', 'external_audio': {'phase': 'idle'}},
                   {'phase': 'finished', 'result': {'finalization': 'closed'},
                    'key_state': 'saved', 'budget': {}, 'external_audio': {'phase': 'idle'}}))
    owner.action = Mock(side_effect=lambda *_: next(phases))
    with ExitStack() as stack:
        stack.enter_context(patch.object(sys.modules[__name__], 'audio_restored',
                                        side_effect=[OSError('fixture execution failure'), True]))
        stack.enter_context(patch.object(sys.modules[__name__], 'public_status',
                                        side_effect=TimeoutError('fixture HTTP timeout')))
        stack.enter_context(patch.object(time, 'sleep'))
        stack.enter_context(patch.object(os, 'chmod'))
        stack.enter_context(patch('sys.stdout', new=io.StringIO()))
        assert owner.run() == 2  # Execution failure is not converted to success.
    assert [call.args[0] for call in owner.action.call_args_list] == [
        'status', 'cancel', 'status', 'status', 'status']
    assert owner.result['runner']['finalization'] == 'closed'
    assert owner.result['audio_restored'] and owner.result['setup_final']['external_audio']['phase'] == 'idle'
    assert owner.result['public_status_unconfirmed'] and not owner.result.get('cancel_unconfirmed')

    # An unexpected failure with a live Dots call must request its hangup
    # before waiting for the runner's terminal result, not after the wait.
    owner = object.__new__(Trial)
    owner.args, owner.called, owner.ws = SimpleNamespace(), True, Mock()
    owner.expected_attempts = 7
    owner.result = {'events': [], 'api_start_calls': 1, 'quality': 'not-evaluated'}
    owner.output_dir = MagicMock()
    owner.output_dir.__truediv__.return_value.open.return_value = io.StringIO()
    owner.sample_streams = Mock(return_value={})
    order = []
    owner.hangup_dots = Mock(side_effect=lambda: order.append('hangup'))
    owner.stop_meters = Mock(side_effect=lambda: order.append('meters-stopped'))
    phases = iter(({'phase': 'running'}, {'phase': 'stopping'},
                   {'phase': 'finished', 'result': {'finalization': 'closed'}},
                   {'phase': 'finished', 'external_audio': {'phase': 'idle'}},
                   {'phase': 'finished', 'result': {'finalization': 'closed'},
                    'key_state': 'saved', 'budget': {}, 'external_audio': {'phase': 'idle'}}))
    def action(name):
        order.append(name)
        return next(phases)
    owner.action = action
    with ExitStack() as stack:
        stack.enter_context(patch.object(sys.modules[__name__], 'audio_restored', side_effect=[OSError(), True]))
        stack.enter_context(patch.object(sys.modules[__name__], 'public_status', side_effect=TimeoutError()))
        stack.enter_context(patch.object(time, 'sleep'))
        stack.enter_context(patch.object(os, 'chmod'))
        stack.enter_context(patch('sys.stdout', new=io.StringIO()))
        assert owner.run() == 2
    assert order[:4] == ['status', 'cancel', 'hangup', 'status'], order


def check_images():
    from types import SimpleNamespace
    from unittest.mock import Mock, patch
    prior_port = urlsplit(BASE).port
    try:
        configure_port(8768)
        assert BASE == 'http://127.0.0.1:8768' and setup_url() == 'ws://127.0.0.1:8768/setup'
        try:
            configure_port(0)
        except ValueError:
            pass
        else:
            raise AssertionError('invalid setup port accepted')
    finally:
        configure_port(prior_port)
    idle, connected = QImage(str(IDLE)), QImage(str(CONNECTED))
    outgoing = QImage(str(IMAGES / 'automatic-call-start.png'))
    assert phone_visible(idle) and not phone_visible(connected)
    assert hangup_visible(connected) and not hangup_visible(idle)
    assert monitored_call_ui(idle) == 'remote-end'
    assert monitored_call_ui(connected) == 'connected'
    assert monitored_call_ui(QImage()) == 'unknown'
    ui_owner = object.__new__(Trial)
    ui_owner.result = {'events': []}
    ui_owner.camera = Mock(side_effect=[connected, idle, QImage(), OSError('unavailable'),
                                       subprocess.TimeoutExpired('spectacle', 20), connected])
    assert ui_owner.monitor_call_ui() is None
    assert ui_owner.monitor_call_ui() == 'dots-remote-end'
    # Missing UI observations do not establish an unusable audio connection
    # and must not shorten the requested 300 seconds. Natural end still does.
    assert ui_owner.monitor_call_ui() is None
    assert ui_owner.result['events'][-1]['kind'] == 'dots-ui-watch-unknown'
    assert ui_owner.monitor_call_ui() is None
    assert ui_owner.result['events'][-1]['kind'] == 'dots-ui-watch-failed'
    assert ui_owner.result['events'][-1]['error_class'] == 'OSError'
    assert ui_owner.monitor_call_ui() is None
    assert ui_owner.result['events'][-1]['error_class'] == 'TimeoutExpired'
    assert ui_owner.monitor_call_ui() is None
    assert timer_text(outgoing) is None
    assert timer_text(QImage(str(IMAGES / 'readiness-after-15s.png'))) == '00:31'
    assert timer_text(connected) == '02:32'
    assert attempts_before_run(RUNS / 'dots-live-trial7-20261112') == 6
    assert attempts_before_run(RUNS / 'dots-live-trial8-20261112') == 7
    assert attempts_before_run(RUNS / 'dots-live-trial9-20261112') == 8
    assert attempts_before_run(RUNS / 'dots-live-trial10-livevoice-20261112') == 9
    assert attempts_before_run(RUNS / 'dots-live-trial10-ready-20261112') == 9
    assert attempts_before_run(RUNS / 'dots-live-trial11-normal-20261113') == 10
    assert attempts_before_run(RUNS / 'dots-live-trial12-five-minutes-20261113') == 11
    assert attempts_before_run(RUNS / 'dots-live-trial13-five-minutes-20261113') == 12
    assert attempts_before_run(RUNS / 'dots-live-trial14-reception-20261113') == 12
    assert attempts_before_run(RUNS / 'dots-live-trial15-reception-20261113') == 13
    assert attempts_before_run(RUNS / 'dots-live-trial16-reception-20261113') == 14
    assert attempts_before_run(RUNS / 'dots-live-trial17-reception-20261113') == 15
    assert attempts_before_run(RUNS / 'dots-live-trial18-reception-20261113') == 16
    assert attempts_before_run(RUNS / 'dots-live-trial19-reception-20261113') == 17
    assert attempts_before_run(RUNS / 'dots-live-trial20-reception-20261114') == 18
    assert attempts_before_run(RUNS / 'dots-live-trial21-reception-20261114') == 19
    assert attempts_before_run(RUNS / 'dots-live-trial22-reception-20261114') == 20
    assert attempts_before_run(RUNS / 'dots-live-trial23-reception-20261114') == 21
    assert attempts_before_run(RUNS / 'dots-live-trial24-reception-20261114') == 22
    assert attempts_before_run(RUNS / 'dots-live-trial25-reception-20261114') == 23
    assert attempts_before_run(RUNS / 'dots-live-trial26-reception-20261114') == 24
    assert attempts_before_run(RUNS / 'dots-live-trial27-reception-20261114') == 24
    assert attempts_before_run(RUNS / 'dots-live-trial28-reception-20261114') == 25
    assert attempts_before_run(RUNS / 'dots-live-trial29-reception-20261114') == 25
    assert attempts_before_run(RUNS / 'dots-live-trial30-reception-20261114') == 26
    assert attempts_before_run(RUNS / 'dots-live-trial31-reception-20261114') == 26
    assert attempts_before_run(RUNS / 'dots-live-trial32-reception-20261114') == 26
    assert attempts_before_run(RUNS / 'dots-live-trial33-reception-20261114') == 27
    preflight = {'api_start_calls': 0, 'failure_stage': 'initial', 'failure_class': 'RuntimeError',
                 'blocked_reason': 'original-app-microphone-not-confirmed', 'quality': 'not-evaluated',
                 'audio_restored': True, 'events': [
                     {'kind': 'image', 'path': str(IMAGES / 'dots-live-trial21-reception-20261114-image-000.png')},
                     {'kind': 'operation-failed', 'stage': 'initial'}]}
    trial21 = RUNS / 'dots-live-trial21-reception-20261114'
    assert trial21_restored_preflight(preflight, trial21)
    assert not trial21_restored_preflight({**preflight, 'api_start_calls': 1}, trial21)
    assert not trial21_restored_preflight({**preflight, 'audio_restored': False}, trial21)
    assert not trial21_restored_preflight({**preflight, 'events': preflight['events'] + [{'kind': 'dots-start'}]}, trial21)
    assert not trial21_restored_preflight(preflight, RUNS / 'dots-live-trial20-reception-20261114')
    trial33 = RUNS / 'dots-live-trial33-reception-20261114'
    pristine33 = {**preflight, 'events': [
        {'kind': 'image', 'path': str(IMAGES / (trial33.name + '-image-000.png'))},
        {'kind': 'operation-failed', 'stage': 'initial'}]}
    assert restored_initial_mic_preflight(pristine33, trial33)
    assert not trial21_restored_preflight(pristine33, trial33)
    assert not restored_initial_mic_preflight(preflight, trial33)
    for changed in ({'api_start_calls': 1}, {'api_start_calls': True}, {'runner': None},
                    {'audio_restored': False}, {'app_mic_restore_unconfirmed': True},
                    {'prepare_requested': {}}, {'preflight': {}}, {'setup_final': {}},
                    {'stream_samples': []}, {'api_started_at': '2026-11-14T00:00:00Z'}):
        assert not restored_initial_mic_preflight({**pristine33, **changed}, trial33)
    assert not restored_initial_mic_preflight(
        {**pristine33, 'events': pristine33['events'] + [{'kind': 'dots-start'}]}, trial33)
    assert not restored_initial_mic_preflight(pristine33, RUNS / 'dots-live-trial32-reception-20261114')
    # Exercise the real constructor and exclusive output directory without
    # sockets, devices, UI actions or altering the retained trial33 original.
    import tempfile
    with tempfile.TemporaryDirectory(prefix='continuation-guard-', dir=IMAGES) as temporary:
        fake_runs = Path(temporary)
        run = fake_runs / trial33.name
        run.mkdir()
        original = json.dumps(pristine33).encode()
        (run / 'result.json').write_bytes(original)
        args = SimpleNamespace(run_dir=run, continue_restored_preflight=True)
        current = {'phase': 'idle', 'key_state': 'saved', 'external_audio': {'phase': 'idle'},
                   'budget': {'attempts': 27, 'pending_attempts': 0, 'allowed': True, 'reason': 'within_plan'}}
        with patch.object(sys.modules[__name__], 'RUNS', fake_runs), \
             patch.object(sys.modules[__name__], 'audio_restored', return_value=True), \
             patch.object(sys.modules[__name__], 'public_setup_snapshot', return_value=current):
            for changes in ({'attempts': 26}, {'pending_attempts': 1}, {'allowed': False},
                            {'reason': 'unreflected_unknown'}):
                with patch.object(sys.modules[__name__], 'public_setup_snapshot',
                                  return_value={**current, 'budget': {**current['budget'], **changes}}):
                    try:
                        Trial(args)
                    except RuntimeError:
                        pass
                    else:
                        raise AssertionError('changed admission accepted for continuation')
                assert not (run / 'continuation-001').exists()
            continued = Trial(args)
            assert continued.output_dir == run / 'continuation-001'
            assert continued.result['continued_from_restored_preflight'] == str(run / 'result.json')
            assert continued.image_prefix == trial33.name + '-continuation-001'
            try:
                Trial(args)
            except FileExistsError:
                pass
            else:
                raise AssertionError('a second continuation was accepted')
        assert (run / 'result.json').read_bytes() == original
    ready = {'phase': 'idle', 'key_state': 'saved', 'external_audio': {'phase': 'idle'},
             'budget': {'attempts': 7, 'pending_attempts': 0, 'allowed': True, 'reason': 'within_plan'}}
    assert ready_for_trial(ready, 7) and not ready_for_trial(ready, 6)
    ready['budget']['attempts'] = 6
    assert ready_for_trial(ready, 6) and not ready_for_trial(ready, 7)
    ready['budget'].update(attempts=7, pending_attempts=1)
    assert not ready_for_trial(ready, 7)
    ready['budget'].update(pending_attempts=0, reason='unreflected_unknown')
    assert not ready_for_trial(ready, 7)
    ready['budget'].update(attempts=15, reason='within_plan')
    assert ready_for_trial(ready, 15) and not ready_for_trial(ready, 14)
    ready['budget']['attempts'] = 16
    assert not ready_for_trial(ready, 15)
    ready['budget']['attempts'] = 17
    assert ready_for_trial(ready, 17) and not ready_for_trial(ready, 16)
    ready['budget']['attempts'] = 18
    assert ready_for_trial(ready, 18) and not ready_for_trial(ready, 17)
    ready['budget']['attempts'] = 19
    assert ready_for_trial(ready, 19) and not ready_for_trial(ready, 18)
    ready['budget']['attempts'] = 20
    assert ready_for_trial(ready, 20) and not ready_for_trial(ready, 19)
    ready['budget']['attempts'] = 21
    assert ready_for_trial(ready, 21) and not ready_for_trial(ready, 20)
    ready['budget']['attempts'] = 22
    assert ready_for_trial(ready, 22) and not ready_for_trial(ready, 21)
    ready['budget']['attempts'] = 23
    assert ready_for_trial(ready, 23) and not ready_for_trial(ready, 22)
    ready['budget']['attempts'] = 24
    assert ready_for_trial(ready, 24) and not ready_for_trial(ready, 23)
    ready['budget']['attempts'] = 25
    assert ready_for_trial(ready, 25) and not ready_for_trial(ready, 24)
    ready['budget']['attempts'] = 26
    assert ready_for_trial(ready, 26) and not ready_for_trial(ready, 25)
    ready['budget']['attempts'] = 27
    assert ready_for_trial(ready, 27) and not ready_for_trial(ready, 26)
    for invalid in (RUNS / 'dots-live-trial10-20261112', RUNS / 'dots-live-trial19-20261113',
                    RUNS / 'dots-live-trial20-reception-20261113', RUNS / 'dots-live-trial21-reception-20261113',
                    RUNS / 'dots-live-trial22-reception-20261113', RUNS / 'dots-live-trial23-reception-20261113',
                    RUNS / 'dots-live-trial24-reception-20261113', RUNS / 'dots-live-trial25-reception-20261113',
                    RUNS / 'dots-live-trial26-reception-20261113', RUNS / 'dots-live-trial27-reception-20261113',
                    RUNS / 'dots-live-trial28-reception-20261113', RUNS / 'dots-live-trial29-reception-20261113',
                    RUNS / 'dots-live-trial29-other-20261114',
                    RUNS / 'dots-live-trial30-reception-20261113', RUNS / 'dots-live-trial30-other-20261114',
                    RUNS / 'dots-live-trial31-reception-20261113', RUNS / 'dots-live-trial31-other-20261114',
                    RUNS / 'dots-live-trial32-reception-20261113', RUNS / 'dots-live-trial32-other-20261114',
                    RUNS / 'dots-live-trial33-reception-20261113', RUNS / 'dots-live-trial33-other-20261114',
                    RUNS / 'dots-live-trial34-reception-20261114',
                    RUNS / 'dots-live-trial13-', Path('/tmp/dots-live-trial8-20261112'),
                    Path('/tmp/dots-live-trial13-five-minutes-20261113'),
                    Path('/tmp/dots-live-trial24-reception-20261114'),
                    Path('/tmp/dots-live-trial25-reception-20261114'),
                    Path('/tmp/dots-live-trial26-reception-20261114'),
                    Path('/tmp/dots-live-trial27-reception-20261114'),
                    Path('/tmp/dots-live-trial28-reception-20261114'),
                    Path('/tmp/dots-live-trial29-reception-20261114'),
                    Path('/tmp/dots-live-trial30-reception-20261114'),
                    Path('/tmp/dots-live-trial31-reception-20261114'),
                    Path('/tmp/dots-live-trial32-reception-20261114'),
                    Path('/tmp/dots-live-trial33-reception-20261114')):
        try:
            attempts_before_run(invalid)
        except ValueError:
            pass
        else:
            raise AssertionError('unbounded or unsupported trial directory accepted')
    parts = [{'speaker': 'assistant', 'start_ms': 0, 'end_ms': 200, 'text': 'お電話', 'arrival_sequence': 1},
             {'speaker': 'assistant', 'start_ms': 200, 'end_ms': 400, 'text': 'ありがとうございます', 'arrival_sequence': 2},
             {'speaker': 'caller', 'start_ms': 500, 'end_ms': 700, 'text': '相談です', 'arrival_sequence': 3}]
    assert [turn['text'] for turn in transcript_turns(parts)] == ['お電話ありがとうございます', '相談です']
    class EndedSocket:
        phase = 'finished'
        def send(self, message):
            assert json.loads(message)['action'] == 'cancel'
        def recv(self, timeout):
            return json.dumps({'action': 'cancel', 'ok': False, 'phase': self.phase})
    trial = object.__new__(Trial)
    trial.token, trial.ws, trial.result = 'fixture-only', EndedSocket(), {'events': []}
    assert trial.action('cancel')['phase'] == 'finished'
    assert trial.result['events'][-1]['ok'] is False
    trial.ws.phase = 'running'
    try:
        trial.action('cancel')
    except RuntimeError:
        pass
    else:
        raise AssertionError('an active refused cancellation must not be treated as closure')
    check_meter_failure_cleanup()
    check_inactivity_regression()
    check_status_failure_cancellation()
    check_startup_peer_retirement()
    from dots_nonbilling_probe import check_hangup_failure_cleanup, return_to_dots, HOME_REFERENCE, SIDEBAR_REFERENCE
    check_hangup_failure_cleanup()
    # Reuse the observed interrupted layout and the subsequent settled layout.
    transient = QImage(str(IMAGES / 'dots-live-trial10-livevoice-20261112-image-011.png'))
    settled = QImage(str(IMAGES / 'dots-live-trial10-livevoice-20261112-image-013.png'))
    if not transient.isNull() and not settled.isNull():
        owner = Mock()
        owner.camera.side_effect = [QImage(str(HOME_REFERENCE)), QImage(str(SIDEBAR_REFERENCE)),
                                    transient, transient, settled]
        return_to_dots(owner)
        assert owner.camera.call_count == 5
    print('PASS: 実画像、試行境界、delta結合、無活動警告、終了競合、HTTP失敗時の取消/終了待ち、録音回収と所有Dots終話fallback。操作/APIなし')


def check_startup_peer_retirement():
    """Replay the unpaid trial's real metadata, never relabel its original stop."""
    import copy
    original = json.loads((RUNS / 'dots-live-trial30-reception-20261114' / 'result.json').read_text())
    assert original['api_start_calls'] == 0 and original['blocked_reason'] == 'playback-state-not-stable'
    before = next(s for s in original['stream_samples'] if s['label'] == 'before-start')
    calls = [s for s in original['stream_samples'] if s['label'] == 'call']
    captured = next(s for s in calls if s['captures'])
    mic = captured['captures'][0]['source']
    chosen, proof = select_changed_stream(before, calls, mic)
    assert chosen == stream_key(calls[-1]['same_process_playback'][0])
    assert proof['basis'] == 'unique-creation' and proof['retired_startup_peer_count'] == 2
    assert proof['timer'] is True
    peer = next(row for row in captured['same_process_playback'] if stream_key(row) != chosen)
    at_capture = calls.index(captured)
    def rejected(samples):
        try:
            select_changed_stream(before, samples, mic)
        except RuntimeError as error:
            assert str(error) in {'playback-state-not-stable', 'call-output-ambiguous',
                                  'playback-candidates-changed', 'recording-or-process-changed'}
        else:
            raise AssertionError('unretired, reactivated, returning or changed startup peer accepted')
    remaining = copy.deepcopy(calls)
    remaining[-1]['same_process_playback'].append(dict(peer))
    rejected(remaining)
    reactivated = copy.deepcopy(calls)
    next(row for row in reactivated[at_capture + 1]['same_process_playback']
         if stream_key(row) == stream_key(peer))['corked'] = False
    rejected(reactivated)
    returned = copy.deepcopy(calls)
    last = copy.deepcopy(returned[-1]); last['clock'] += .2
    last['same_process_playback'].append(dict(peer)); returned.append(last)
    gone = copy.deepcopy(calls[-1]); gone['clock'] = last['clock'] + .2; returned.append(gone)
    rejected(returned)
    changed = copy.deepcopy(calls)
    next(row for row in changed[at_capture]['same_process_playback']
         if stream_key(row) == stream_key(peer))['sink'] += 1
    rejected(changed)


def check_stream_selection():
    """Exercise selection, public route and monitoring without real audio/API."""
    import copy
    from types import SimpleNamespace
    from unittest.mock import Mock, patch
    check_startup_peer_retirement()

    server = {'pid': '11', 'binary': 'python3', 'start': '100'}
    identities = {'12': {'pid': '12', 'binary': 'python3', 'start': '101'},
                  '13': {'pid': '13', 'binary': 'pacat', 'start': '102'}}
    parents = {'12': 11, '13': 12}
    row = {'index': 4, 'sink': 7, 'properties': {'object.serial': '44',
           'application.process.id': '13', 'application.process.binary': 'pacat'}}
    assert return_stream_identity([row], 7, server, lambda pid: identities.get(str(pid)),
                                  lambda pid: parents[str(pid)])['serial'] == '44'
    assert return_stream_identity([], 7, server, lambda pid: None, lambda pid: 0) is None
    try:
        return_stream_identity([row, row], 7, server, lambda pid: identities.get(str(pid)),
                               lambda pid: parents[str(pid)])
    except RuntimeError:
        pass
    else:
        raise AssertionError('multiple return inputs must not be accepted')

    # Before output selection and API start, check the actual capture target on
    # every call sample, including a monitor selected at the first observation.
    process = {'pid': '42', 'binary': 'ChatGPT', 'start': '123'}
    raw_capture = {'index': 12, 'source': 7, 'corked': False, 'mute': False,
                   'properties': {'object.serial': '502', 'application.process.id': '42',
                                  'application.process.binary': 'ChatGPT'}}
    for changed in ({}, {'source': 88}, {'source': None}, {'source': True}, {'source': '7'},
                    {'corked': True}, {'corked': None}, {'corked': 0},
                    {'mute': True}, {'mute': None}, {'mute': 0}):
        sample_owner = object.__new__(Trial)
        sample_owner.args = SimpleNamespace(pid=42, start_ticks=123)
        sample_owner.target_process, sample_owner.result = None, {'events': []}
        raw = {**raw_capture, **changed}
        expected = {'index': 1 if changed.get('source') is True else 7}
        with patch.object(sys.modules[__name__], 'chatgpt_recorders', return_value=[raw]), \
             patch.object(sys.modules[__name__], 'pactl', return_value=[]), \
             patch.object(ExternalAudio, '_process_identity', return_value=process), \
             patch.object(sys.modules[__name__], 'descendant_of_window', return_value=True):
            if not changed:
                assert sample_owner.sample_streams('call', expected_mic=expected)['captures'][0]['source'] == 7
                assert 'capture_rejection' not in sample_owner.result
            else:
                try:
                    sample_owner.sample_streams('call', expected_mic=expected)
                except RuntimeError as error:
                    assert str(error) == 'dedicated-capture-unavailable'
                    rejected = sample_owner.result['capture_rejection']
                    assert rejected['label'] == 'call' and rejected['timer'] is None
                    assert rejected['expected_source'] == expected['index']
                    assert rejected['expected_source_type'] == 'int'
                    assert rejected['capture_count'] == 1 and rejected['target_process'] == process
                    observed = rejected['captures'][0]
                    for key in ('source', 'corked', 'mute'):
                        assert observed[key] == raw[key] and observed[key + '_type'] == type(raw[key]).__name__
                    failed = next(iter(changed))
                    predicate = {'source': 'source', 'corked': 'uncorked', 'mute': 'unmuted'}[failed]
                    assert rejected['checks'][predicate] is False
                    assert sample_owner.result.get('stream_samples', []) == []
                    assert sample_owner.result['events'] == []
                else:
                    raise AssertionError('unverified capture was accepted before route selection')

    for rows, identity, owned, retained, reason in (
            ([raw_capture, raw_capture], process, True, None, 'multiple-desktop-captures'),
            ([raw_capture], process, False, None, 'desktop-process-not-owned'),
            ([raw_capture], process, True, {**process, 'start': 'old'}, 'process-instance-changed')):
        sample_owner = object.__new__(Trial)
        sample_owner.args = SimpleNamespace(pid=42, start_ticks=123)
        sample_owner.target_process, sample_owner.result = retained, {'events': []}
        with patch.object(sys.modules[__name__], 'chatgpt_recorders', return_value=rows), \
             patch.object(sys.modules[__name__], 'pactl', return_value=[]), \
             patch.object(ExternalAudio, '_process_identity', return_value=identity), \
             patch.object(sys.modules[__name__], 'descendant_of_window', return_value=owned):
            try:
                sample_owner.sample_streams('call', expected_mic={'index': 7})
            except RuntimeError as error:
                assert str(error) == reason
                assert 'capture_rejection' not in sample_owner.result
                assert sample_owner.result.get('stream_samples', []) == []
            else:
                raise AssertionError('capture diagnostics bypassed an ownership or multiplicity guard')

    path = RUNS / 'dots-output-diagnose-20261112' / 'result.json'
    diagnostic = json.loads(path.read_text())
    observed = diagnostic_candidates(diagnostic['samples'])
    assert len(observed['during']) == 3 and len(observed['new_during']) == 3
    assert len([s for s in observed['during'] if s['corked'] is False]) == 1
    active = next(s for s in observed['during'] if s['corked'] is False)
    assert any(stream_key(s) == stream_key(active) for s in observed['still_present_after'])
    assert observed['call_output_binding'] == 'unproven'

    # Replay the actual interrupted call using the same stream representation.
    # This is a new conditional association, not proof of the sound's content.
    rebound = json.loads((RUNS / 'dots-live-trial9-rebound-20261112' / 'result.json').read_text())
    rebound_before = next(s for s in rebound['stream_samples'] if s['label'] == 'before-start')
    rebound_calls = [s for s in rebound['stream_samples'] if s['label'] == 'call']
    rebound_mic = next(s['captures'][0]['source'] for s in rebound_calls if s['captures'])
    rebound_selected, rebound_evidence = select_changed_stream(rebound_before, rebound_calls, rebound_mic)
    rebound_active = [s for s in rebound_calls[-1]['same_process_playback'] if s['corked'] is False]
    assert len(rebound_active) == 1 and rebound_selected == stream_key(rebound_active[0])
    assert rebound_evidence['inert_peer_count'] == 2 and rebound_evidence['timer']

    # Replay the saved homefix call with its observed source only as a
    # hypothetical expected mic; the original expectation was not recorded.
    home = json.loads((RUNS / 'dots-input-receipt-homefix-20261112' / 'result.json').read_text())
    home_before = next(s for s in home['stream_samples'] if s['label'] == 'before-start')
    home_calls = [s for s in home['stream_samples'] if s['label'] == 'call']
    home_mic = next(s['captures'][0]['source'] for s in home_calls if s['captures'])
    home_selected, home_evidence = select_changed_stream(home_before, home_calls, home_mic)
    assert home_evidence['timer'] and home_evidence['basis'] == 'unique-activation'
    assert home_selected == stream_key(home_calls[-1]['same_process_playback'][0])
    assert len(home_calls[-1]['same_process_playback']) == 1
    full_at = max(i for i, s in enumerate(home_calls) if len(s['same_process_playback']) > 1)
    full_calls, full = home_calls[:full_at + 1], home_calls[full_at]
    peers = [stream_key(row) for row in full['same_process_playback'] if stream_key(row) != home_selected]
    assert len(peers) == 2 and full['timer']

    def rejected_home(calls, reason):
        try:
            select_changed_stream(home_before, calls, home_mic)
        except RuntimeError as error:
            assert str(error) == reason
        else:
            raise AssertionError('unsafe homefix stream history accepted')

    changed = copy.deepcopy(home_calls)
    changed[-1]['same_process_playback'][0]['sink'] += 1
    rejected_home(changed, 'playback-state-not-stable')
    changed = copy.deepcopy(home_calls)
    changed[-1]['captures'][0]['serial'] = '999997'
    rejected_home(changed, 'recording-or-process-changed')
    changed = copy.deepcopy(home_calls)
    changed[-1]['target_process']['start'] = '999997'
    rejected_home(changed, 'recording-or-process-changed')
    changed = copy.deepcopy(full_calls)
    changed[-1]['same_process_playback'][1]['corked'] = False
    rejected_home(changed, 'call-output-ambiguous')
    # A peer which was active earlier cannot be forgotten when it disappears.
    changed = copy.deepcopy(home_calls)
    first_with_peer = next(i for i, s in enumerate(changed) if len(s['same_process_playback']) > 1)
    peer = peers[0]
    next(row for row in changed[first_with_peer]['same_process_playback'] if stream_key(row) == peer)['corked'] = False
    for sample in changed[first_with_peer + 1:]:
        sample['same_process_playback'] = [row for row in sample['same_process_playback'] if stream_key(row) != peer]
    rejected_home(changed, 'call-output-ambiguous')
    returned = copy.deepcopy(full)
    returned['clock'] = home_calls[-1]['clock'] + 1
    rejected_home(home_calls + [returned], 'playback-candidates-changed')
    # A genuinely new inactive peer after capture is not a disappearance.
    changed = copy.deepcopy(home_calls)
    late_peer = {**next(row for row in full['same_process_playback'] if stream_key(row) == peers[0]),
                 'index': 999998, 'serial': '999998'}
    for sample in changed[first_with_peer + 1:]:
        sample['same_process_playback'].append(copy.deepcopy(late_peer))
    rejected_home(changed, 'playback-candidates-changed')

    # Exercise both actual pre-route checkpoints and pass their newest verified
    # reference through the route, including disappearance and reappearance.
    gone_one = copy.deepcopy(full)
    gone_one['same_process_playback'] = [row for row in full['same_process_playback']
                                         if stream_key(row) != peers[0]]
    gone_both = copy.deepcopy(gone_one)
    gone_both['same_process_playback'] = [row for row in gone_one['same_process_playback']
                                          if stream_key(row) != peers[1]]
    route_owner = object.__new__(Trial)
    route_owner.result = {'events': []}
    route_owner.verify_devices = Mock()
    route_owner.verify_route = Mock()
    route_owner.sample_streams = Mock(side_effect=[copy.deepcopy(gone_one), copy.deepcopy(gone_both)])
    route_owner.action = Mock(side_effect=[{'candidates': [{'serial': home_selected[1], 'pid': home_selected[2]}]}, {}, {}])
    with patch.object(sys.modules[__name__], 'pactl', return_value=[]):
        home_reference, actual = route_owner.select_call_output(home_before, full_calls, {},
                                                                {'index': home_mic}, {'index': 999999})
    assert actual == home_selected and len(home_reference['same_process_playback']) == 1
    assert [call.args[0] for call in route_owner.action.call_args_list] == ['audio-scan', 'audio-route', 'audio-confirm']
    changed_selected = copy.deepcopy(full)
    next(row for row in changed_selected['same_process_playback'] if stream_key(row) == home_selected)['sink'] += 1
    for pre, move, expected_calls in (
            ({**copy.deepcopy(full), 'target_process': {**full['target_process'], 'start': '999997'}}, None, []),
            (changed_selected, None, []),
            (copy.deepcopy(gone_one), copy.deepcopy(full), ['audio-scan']),
            (copy.deepcopy(gone_one), {**copy.deepcopy(gone_one), 'captures': []}, ['audio-scan'])):
        route_owner.sample_streams = Mock(side_effect=[pre] if move is None else [pre, move])
        route_owner.action = Mock(return_value={'candidates': [{'serial': home_selected[1], 'pid': home_selected[2]}]})
        with patch.object(sys.modules[__name__], 'pactl', return_value=[]):
            try:
                route_owner.select_call_output(home_before, full_calls, {}, {'index': home_mic}, {'index': 999999})
            except RuntimeError as error:
                assert str(error) == 'playback-changed-before-route'
            else:
                raise AssertionError('unsafe pre-route change reached the route')
        assert [call.args[0] for call in route_owner.action.call_args_list] == expected_calls

    # Reuse the diagnostic representation to exercise the public caller and
    # competing activity; its historical observation remains unproven.
    before = copy.deepcopy(next(s for s in diagnostic['samples'] if s['label'] == 'before-start'))
    before.update(clock=1.0, processes={})
    original = copy.deepcopy(next(s for s in diagnostic['samples'] if s['label'] == 'timer-observed'))
    first = copy.deepcopy(original)
    first.update(clock=2.0, timer=None)
    later = copy.deepcopy(first)
    later.update(clock=3.0, timer='00:01')
    mic_index = first['captures'][0]['source']
    owner = object.__new__(Trial)
    owner.result = {'events': []}
    owner.action = Mock()
    owner.verify_devices = Mock()
    request = dict(TRIAL_SETTINGS)
    captured = {'phase': 'prepared', 'key_state': 'saved', 'test_backend': False,
                'managed_audio': True, 'external_audio': {'phase': 'routed'},
                'budget': {'attempts': 8, 'pending_attempts': 0, 'allowed': True,
                           'reason': 'within_plan', 'plan_conditions': dict(request)}}
    assert prepared_trial_matches(captured, 8)
    request['source'] = 'phone-free'
    assert prepared_trial_matches(captured, 8)  # The captured plan did not change.
    captured['budget']['plan_conditions']['source'] = 'phone-free'
    assert not prepared_trial_matches(captured, 8)
    # The next run uses its retained preparation and does not inherit trial 10's
    # opt-in Live output capture. Mutating a later request cannot change it.
    request = dict(TRIAL_SETTINGS)
    captured['budget'].update(attempts=10, plan_conditions=dict(request))
    assert prepared_trial_matches(captured, 10)
    request['voice'] = 'other'
    assert prepared_trial_matches(captured, 10)
    captured['budget']['plan_conditions']['voice'] = 'other'
    assert not prepared_trial_matches(captured, 10)
    captured['budget']['plan_conditions']['voice'] = TRIAL_SETTINGS['voice']
    captured['live_audio_capture'] = True
    assert not prepared_trial_matches(captured, 10)
    # Trial 17 retains reception auditing but not trial 10's audio capture.
    request = dict(TRIAL_SETTINGS)
    captured['budget'].update(attempts=15, plan_conditions=dict(request))
    captured.update(live_audio_capture=False, reception_audit=True)
    assert prepared_trial_matches(captured, 15)
    request['voice'] = 'other'
    assert prepared_trial_matches(captured, 15)
    captured['budget']['plan_conditions']['voice'] = 'other'
    assert not prepared_trial_matches(captured, 15)
    captured['budget']['plan_conditions']['voice'] = TRIAL_SETTINGS['voice']
    captured['reception_audit'] = False
    assert not prepared_trial_matches(captured, 15)
    captured['reception_audit'] = True
    captured['live_audio_capture'] = True
    assert not prepared_trial_matches(captured, 15)
    # Trial 20 must retain its own audited preparation and not inherit a
    # subsequently changed request or trial 10's opt-in Live audio capture.
    request = dict(TRIAL_SETTINGS)
    captured['budget'].update(attempts=18, plan_conditions=dict(request))
    captured.update(live_audio_capture=False, reception_audit=True)
    assert prepared_trial_matches(captured, 18)
    request['reception_audit'] = False
    request['voice'] = 'other'
    assert prepared_trial_matches(captured, 18)
    captured['reception_audit'] = False
    assert not prepared_trial_matches(captured, 18)
    captured['reception_audit'] = True
    captured['budget']['plan_conditions']['voice'] = 'other'
    assert not prepared_trial_matches(captured, 18)
    captured['budget']['plan_conditions']['voice'] = TRIAL_SETTINGS['voice']
    captured['live_audio_capture'] = True
    assert not prepared_trial_matches(captured, 18)
    # The audited preparation is captured independently of any later request.
    for expected in (20, 21, 22, 23, 24, 25, 26, 27):
        request = dict(TRIAL_SETTINGS)
        captured['budget'].update(attempts=expected, plan_conditions=dict(request))
        captured.update(live_audio_capture=False, reception_audit=True)
        assert prepared_trial_matches(captured, expected)
        request['voice'] = 'other'
        request['reception_audit'] = False
        assert prepared_trial_matches(captured, expected)
        captured['budget']['plan_conditions']['voice'] = 'other'
        assert not prepared_trial_matches(captured, expected)
        captured['budget']['plan_conditions']['voice'] = TRIAL_SETTINGS['voice']
        captured['reception_audit'] = False
        assert not prepared_trial_matches(captured, expected)
        captured['reception_audit'] = True
        captured['live_audio_capture'] = True
        assert not prepared_trial_matches(captured, expected)
    competing = copy.deepcopy(later)
    competing['same_process_playback'][0]['corked'] = False
    try:
        owner.select_call_output(before, [first, competing], {}, {'index': mic_index}, {'index': 999999})
    except RuntimeError as error:
        assert str(error) == 'call-output-ambiguous'
    else:
        raise AssertionError('competing active streams must not be routed')
    assert not owner.action.called

    selected, evidence = select_changed_stream(before, [first, later], mic_index)
    assert selected == stream_key(active) and evidence['inert_peer_count'] == 2
    owner.sample_streams = Mock(return_value=copy.deepcopy(later))
    owner.verify_route = Mock()
    owner.action = Mock(side_effect=[{'candidates': [{'serial': selected[1], 'pid': selected[2]}]}, {}, {}])
    with patch.object(sys.modules[__name__], 'pactl', return_value=[]):
        multi_reference, actual = owner.select_call_output(before, [first, later], {},
                                                            {'index': mic_index}, {'index': 999999})
    assert actual == selected and [call.args[0] for call in owner.action.call_args_list] == [
        'audio-scan', 'audio-route', 'audio-confirm']
    assert len(multi_reference['same_process_playback']) == 3 and owner.verify_route.call_count == 2
    owner.sample_streams = Mock(side_effect=[copy.deepcopy(later), competing])
    owner.action = Mock(return_value={'candidates': [{'serial': selected[1], 'pid': selected[2]}]})
    with patch.object(sys.modules[__name__], 'pactl', return_value=[]):
        try:
            owner.select_call_output(before, [first, later], {}, {'index': mic_index}, {'index': 999999})
        except RuntimeError as error:
            assert str(error) == 'playback-changed-before-route'
        else:
            raise AssertionError('candidate activity after scan must stop before route')
    assert [call.args[0] for call in owner.action.call_args_list] == ['audio-scan']

    no_timer = copy.deepcopy(later)
    no_timer['timer'] = None
    try:
        select_changed_stream(before, [first, no_timer], mic_index)
    except RuntimeError as error:
        assert str(error) == 'call-or-baseline-unavailable'
    else:
        raise AssertionError('uncorked and PID alone must not select a stream')

    # One newly created stream, or a uniquely activated pre-existing stream,
    # temporally linked to the dedicated capture and UI can be selected.
    first['same_process_playback'] = [copy.deepcopy(active)]
    later['same_process_playback'] = [copy.deepcopy(active)]
    selected, evidence = select_changed_stream(before, [first, later], mic_index)
    assert selected == stream_key(active) and evidence['basis'] == 'unique-creation'
    capture_only = copy.deepcopy(first)
    capture_only['same_process_playback'] = []
    created_after_capture = copy.deepcopy(first)
    created_after_capture['clock'] += .1
    assert select_changed_stream(before, [capture_only, created_after_capture, later], mic_index)[1]['basis'] == 'unique-creation'
    existing = copy.deepcopy(before)
    baseline_row = {**active, 'corked': True}
    existing['chatgpt_playback_before_pairing'] = [baseline_row]
    existing['processes'] = {selected[2]: copy.deepcopy(first['target_process'])}
    assert select_changed_stream(existing, [first, later], mic_index)[1]['basis'] == 'unique-activation'
    other = copy.deepcopy(original['same_process_playback'][0])
    existing['chatgpt_playback_before_pairing'].append(other)
    first['same_process_playback'].insert(0, copy.deepcopy(other))
    later['same_process_playback'].insert(0, copy.deepcopy(other))
    assert select_changed_stream(existing, [first, later], mic_index)[1]['basis'] == 'unique-activation'
    changed = copy.deepcopy(later)
    changed['same_process_playback'][0]['corked'] = False
    try:
        select_changed_stream(existing, [first, changed], mic_index)
    except RuntimeError as error:
        assert str(error) == 'call-output-ambiguous'
    else:
        raise AssertionError('two changing playback streams must not be selected')
    first['same_process_playback'].pop(0)
    later['same_process_playback'].pop(0)
    changed = copy.deepcopy(later)
    changed['captures'][0]['serial'] = '999997'
    try:
        select_changed_stream(before, [first, changed], mic_index)
    except RuntimeError as error:
        assert str(error) == 'recording-or-process-changed'
    else:
        raise AssertionError('capture replacement must not be selected')

    # Exercise the actual selector and public calls, not just the predicate.
    owner.sample_streams = Mock(return_value=copy.deepcopy(later))
    owner.verify_route = Mock()
    owner.action = Mock(side_effect=[{'candidates': [{'serial': selected[1], 'pid': selected[2]}]}, {}, {}])
    with patch.object(sys.modules[__name__], 'pactl', return_value=[]):
        reference, actual = owner.select_call_output(before, [first, later], {},
                                                      {'index': mic_index}, {'index': 999999})
    assert actual == selected and [call.args[0] for call in owner.action.call_args_list] == [
        'audio-scan', 'audio-route', 'audio-confirm']
    assert owner.action.call_args_list[1].args[1] == {'serial': selected[1], 'isolated': True}
    assert owner.verify_route.call_count == 2
    routed = [reference['same_process_playback'][0]]
    verify_selected_stream(reference, copy.deepcopy(reference), selected, 999999, routed)
    changed = copy.deepcopy(reference)
    changed['same_process_playback'][0]['corked'] = not changed['same_process_playback'][0]['corked']
    try:
        verify_selected_stream(reference, changed, selected, 999999, routed)
    except RuntimeError as error:
        assert str(error) == 'selected-playback-state-changed'
    else:
        raise AssertionError('selected playback changed without stopping')
    multi = copy.deepcopy(reference)
    multi['same_process_playback'].append(other)
    changed = copy.deepcopy(multi)
    changed['same_process_playback'][-1]['corked'] = False
    try:
        verify_selected_stream(multi, changed, selected, 999999, routed)
    except RuntimeError as error:
        assert str(error) == 'other-playback-state-changed'
    else:
        raise AssertionError('another playback state changed without stopping')
    changed = copy.deepcopy(reference)
    changed['same_process_playback'].append({**changed['same_process_playback'][0], 'index': 999998, 'serial': '999998'})
    try:
        verify_selected_stream(reference, changed, selected, 999999, routed)
    except RuntimeError as error:
        assert str(error) == 'playback-candidates-changed'
    else:
        raise AssertionError('new playback was not rejected')
    changed = copy.deepcopy(reference)
    changed['captures'][0]['serial'] = '999997'
    try:
        verify_selected_stream(reference, changed, selected, 999999, routed)
    except RuntimeError as error:
        assert str(error) == 'recording-or-process-changed'
    else:
        raise AssertionError('recording replacement was not rejected')
    try:
        verify_selected_stream(reference, reference, selected, 999999,
                               routed + [reference['same_process_playback'][0]])
    except RuntimeError as error:
        assert str(error) == 'dedicated-sink-not-isolated'
    else:
        raise AssertionError('another dedicated-sink input was not rejected')

    # Reuse the previous operation's real metadata at the actual route caller.
    # In addition to its two-peer disappearance, exercise successive checks so
    # a later watch cannot silently restore an older reference.
    prior = json.loads((RUNS / 'dots-live-trial9-observed-20261112' / 'result.json').read_text())
    route_reference = copy.deepcopy(next(s for s in prior['stream_samples'] if s['label'] == 'after-route'))
    prior_selected = next(stream_key(s) for s in route_reference['same_process_playback'] if s['corked'] is False)
    gone = copy.deepcopy([s for s in prior['stream_samples'] if s['label'] == 'before-prepare'][-1])
    partial = copy.deepcopy(route_reference)
    partial['same_process_playback'].pop(0)
    caller_index = gone['same_process_playback'][0]['sink']
    chosen = gone['same_process_playback'][0]
    def raw_input(row):
        return {'index': row['index'], 'sink': row['sink'], 'corked': row['corked'], 'mute': row['mute'],
                'properties': {'object.serial': row['serial'], 'application.process.id': row['pid'],
                               'application.process.binary': row['binary']}}
    monitor = object.__new__(Trial)
    monitor.verify_devices = Mock()
    monitor.sample_streams = Mock(return_value=partial)
    raw_chosen = raw_input(chosen)
    extra = raw_input({**chosen, 'index': 999998, 'serial': '999998'})
    with patch.object(sys.modules[__name__], 'pactl', return_value=[raw_chosen, extra]):
        try:
            monitor.verify_route(route_reference, prior_selected, {}, {}, {'index': caller_index}, 'after-route')
        except RuntimeError as error:
            assert str(error) == 'dedicated-sink-not-isolated'
        else:
            raise AssertionError('sink contamination must not advance the route reference')
    assert len(route_reference['same_process_playback']) == 3
    with patch.object(sys.modules[__name__], 'pactl', return_value=[raw_chosen]):
        monitor.sample_streams = Mock(return_value=copy.deepcopy(route_reference))
        monitor.verify_route(route_reference, prior_selected, {}, {}, {'index': caller_index}, 'after-route')
        monitor.sample_streams.return_value = partial
        monitor.verify_route(route_reference, prior_selected, {}, {}, {'index': caller_index}, 'after-confirm')
        assert len(route_reference['same_process_playback']) == 2
        monitor.sample_streams.return_value = gone
        monitor.verify_route(route_reference, prior_selected, {}, {}, {'index': caller_index}, 'before-prepare')
        monitor.verify_route(route_reference, prior_selected, {}, {}, {'index': caller_index}, 'before-start-api')
        assert route_reference['same_process_playback'] == [chosen]
        monitor.sample_streams.return_value = partial
        try:
            monitor.verify_route(route_reference, prior_selected, {}, {}, {'index': caller_index}, 'watch')
        except RuntimeError as error:
            assert str(error) == 'playback-candidates-changed'
        else:
            raise AssertionError('a previously vanished peer must not reappear')
        assert route_reference['same_process_playback'] == [chosen]
    changed = copy.deepcopy(route_reference)
    changed['target_process']['start'] = '999997'
    try:
        verify_selected_stream(route_reference, changed, prior_selected, caller_index, [chosen])
    except RuntimeError as error:
        assert str(error) == 'recording-or-process-changed'
    else:
        raise AssertionError('process replacement was not rejected')
    changed = copy.deepcopy(route_reference)
    changed['same_process_playback'] = []
    try:
        verify_selected_stream(route_reference, changed, prior_selected, caller_index, [chosen])
    except RuntimeError as error:
        assert str(error) == 'playback-candidates-changed'
    else:
        raise AssertionError('selected playback disappearance was not rejected')
    active_peer = copy.deepcopy(partial)
    active_peer['same_process_playback'][0]['corked'] = False
    try:
        verify_selected_stream(active_peer, gone, prior_selected, caller_index, [chosen])
    except RuntimeError as error:
        assert str(error) == 'playback-candidates-changed'
    else:
        raise AssertionError('an active peer disappearance must not be accepted')
    # The live path also requires the actual owned recorder PIDs to have
    # attached to both dedicated monitors and to deliver data before API start.
    owner.meter_sources = {
        'caller': {'index': 41, 'name': 'dm_dots_fixture_caller.monitor', 'serial': '41', 'owner_module': 7},
        'return': {'index': 42, 'name': 'dm_dots_fixture_return.monitor', 'serial': '42', 'owner_module': 8}}
    sources = [{'index': v['index'], 'name': v['name'], 'owner_module': v['owner_module'],
                'properties': {'object.serial': v['serial']}} for v in owner.meter_sources.values()]
    owner.meters = [Mock(), Mock()]
    recordings = []
    for i, meter in enumerate(owner.meters):
        meter.process.pid = 500 + i
        meter.process.poll.return_value = None
        meter.snapshot.return_value = {'bytes': 320}
        recordings.append({'source': 41 + i, 'properties': {'application.process.id': str(500 + i)}})
    with patch.object(sys.modules[__name__], 'pactl', side_effect=lambda args: sources if args[-1] == 'sources' else recordings):
        assert owner.verify_meters()
        recordings[0]['source'] = 42
        try:
            owner.verify_meters()
        except RuntimeError as error:
            assert str(error) == 'dedicated-recorder-source-changed'
        else:
            raise AssertionError('recorder attached to wrong monitor')
    # The real stopped run left an extra transient input on its owned sink.
    # Exercise the public retry only after that same sink becomes empty.
    caller = {'index': 41, 'name': 'dm_dots_fixture_caller', 'serial': '41', 'owner_module': 7}
    sink = {'index': 41, 'name': caller['name'], 'owner_module': 7,
            'properties': {'object.serial': '41'}}
    monitor = {'index': 42, 'name': caller['name'] + '.monitor', 'owner_module': 7}
    sink_inputs = iter([[{'index': 99, 'sink': 41}], []])
    def cleanup_inventory(args):
        return {'sinks': [sink], 'sources': [monitor], 'source-outputs': [],
                'sink-inputs': None}[args[-1]] if args[-1] != 'sink-inputs' else next(sink_inputs)
    owner.action = Mock(side_effect=[RuntimeError('fixture release still in use'), {'phase': 'idle'}])
    with patch.object(sys.modules[__name__], 'pactl', side_effect=cleanup_inventory), patch.object(time, 'sleep'):
        owner.release_audio_when_safe(caller)
    assert [call.args[0] for call in owner.action.call_args_list] == ['audio-release', 'audio-release']
    owner.action = Mock(side_effect=RuntimeError('fixture release still in use'))
    replaced_sink = {**sink, 'properties': {'object.serial': '999'}}
    with patch.object(sys.modules[__name__], 'pactl',
                      side_effect=lambda args: [replaced_sink] if args[-1] == 'sinks' else [monitor]):
        try:
            owner.release_audio_when_safe(caller)
        except RuntimeError:
            pass
        else:
            raise AssertionError('changed owned sink identity must not be released')
    assert owner.action.call_count == 1
    # Exercise the live watch's actual cancellation/hangup path using the same
    # metadata schema as the saved route, never reading or recording audio.
    for change in ('physical-source', 'unknown-source', 'source-disappeared', 'inventory-failed'):
        actions = []
        watch = object.__new__(Trial)
        watch.args = SimpleNamespace(pid=42, start_ticks=123)
        watch.result = {'events': []}
        watch.called, watch.expected_attempts = True, 8
        watch.dots_hangup_attempted = False
        watch.verify_devices = (Mock(side_effect=RuntimeError('fixture virtual source disappeared'))
                                if change == 'source-disappeared' else Mock())
        watch.verify_meters = Mock(return_value=True)
        watch.stop_meters = Mock(side_effect=lambda: actions.append('meters-stopped'))
        watch.camera = Mock(side_effect=lambda: actions.append('camera') or object())
        watch.click = Mock(side_effect=lambda *_: actions.append('hangup'))
        def action(name, settings=None):
            actions.append(name)
            return {'phase': 'running'} if name == 'status' else {'phase': 'stopping'}
        watch.action = action
        current = copy.deepcopy(route_reference)
        if change == 'inventory-failed':
            watch.sample_streams = Mock(side_effect=OSError('synthetic inventory failure'))
        elif change == 'source-disappeared':
            current['captures'] = []
            watch.sample_streams = Mock(return_value=current)
        else:
            current['captures'][0]['source'] = 8 if change == 'physical-source' else None
            watch.sample_streams = Mock(return_value=current)
        with patch.object(sys.modules[__name__], 'pactl', return_value=[raw_chosen]), \
             patch.object(sys.modules[__name__], 'public_status', return_value={'state': 'mock-ai'}), \
             patch.object(sys.modules[__name__], 'hangup_visible', return_value=True), \
             patch.object(sys.modules[__name__], 'chatgpt_recorders', return_value=[]):
            assert not watch.monitor_safety_route(copy.deepcopy(route_reference), prior_selected, {}, {}, {'index': caller_index})
            watch.hangup_dots()  # Final cleanup must not click twice.
        assert watch.result['early_stop'] == 'audio-identity-or-isolation-changed'
        assert any(e['kind'] == 'audio-watch-failed' and e['stage'] == 'route'
                   for e in watch.result['events'])
        assert actions == ['cancel', 'camera', 'hangup', 'meters-stopped'], (change, actions)
        assert watch.dots_hangup_attempted
        if change == 'inventory-failed':
            assert watch.result['before_hangup_metadata_unconfirmed'] is True
        if change == 'source-disappeared':
            # Restoration is a separate operation, after the capture is gone.
            with patch.object(sys.modules[__name__], 'pactl', return_value=[]):
                assert watch.desktop_capture_quiescent()
            actions.append('capture-absent')
            watch.release_audio_when_safe({'index': caller_index})
            assert actions[-2:] == ['capture-absent', 'audio-release']

    for stage in ('return', 'recorders'):
        watch = object.__new__(Trial)
        watch.result, watch.expected_attempts = {'events': []}, 9
        watch.verify_route = Mock()
        watch.verify_return = Mock(side_effect=RuntimeError('return fixture') if stage == 'return' else None)
        watch.verify_meters = Mock(return_value=False)
        watch.stop_and_hangup = Mock()
        assert not watch.monitor_safety_route({}, (), {}, {}, {})
        assert any(e['kind'] == 'audio-watch-failed' and e['stage'] == stage
                   and e['error_class'] == 'RuntimeError' and
                   e['reason_code'] == ('observation-unavailable' if stage == 'return' else 'dedicated-recorders-not-ready')
                   for e in watch.result['events'])
        watch.stop_and_hangup.assert_called_once_with('audio-identity-or-isolation-changed')

    # Preserve a bounded distinction between actual return-watch failures;
    # neither unexpected exception messages nor cross-stage codes are logged.
    for code in ('setup-server-identity-unavailable', 'setup-server-changed',
                 'return-sink-changed', 'return-stream-changed', 'foreign-return-input'):
        watch = object.__new__(Trial)
        watch.result, watch.expected_attempts = {'events': []}, 9
        watch.verify_route = Mock()
        watch.verify_return = Mock(side_effect=RuntimeError(code))
        watch.verify_meters = Mock(return_value=True)
        watch.stop_and_hangup = Mock()
        assert not watch.monitor_safety_route({}, (), {}, {}, {})
        assert watch.result['events'][0]['reason_code'] == code
        watch.stop_and_hangup.assert_called_once_with('audio-identity-or-isolation-changed')
    assert audio_watch_reason('return', RuntimeError('sensitive fixture detail')) == 'observation-unavailable'
    assert audio_watch_reason('route', RuntimeError('return-stream-changed')) == 'observation-unavailable'
    assert audio_watch_reason('return', OSError('sensitive fixture detail')) == 'observation-unavailable'

    # Even normal runner termination must try the call hangup before waiting
    # for any further terminal collection or releasing the owned route.
    order = []
    watch = object.__new__(Trial)
    watch.hangup_dots = Mock(side_effect=lambda: order.append('hangup'))
    watch.stop_meters = Mock(side_effect=lambda: order.append('meters-stopped'))
    watch.runner_stopping_hangup()
    assert order == ['hangup', 'meters-stopped']
    late = object.__new__(Trial)
    late.called, late.dots_hangup_attempted = True, False
    late.args, late.result = SimpleNamespace(pid=42, start_ticks=123), {'events': []}
    late.selection_reference = copy.deepcopy(route_reference)
    before_hangup = copy.deepcopy(route_reference)
    before_hangup['captures'][0]['source'] = 8
    late.sample_streams = Mock(return_value=before_hangup)
    late.camera, late.click, late.stop_meters = Mock(return_value=object()), Mock(), Mock()
    with patch.object(sys.modules[__name__], 'hangup_visible', return_value=True), \
         patch.object(sys.modules[__name__], 'chatgpt_recorders', return_value=[]):
        late.runner_stopping_hangup()
    late.click.assert_called_once_with(546, 183)
    assert late.result['early_stop'] == 'audio-identity-or-isolation-changed'
    assert any(e['kind'] == 'before-hangup-capture-changed' for e in late.result['events'])
    watch.target_process = {'pid': '42'}
    watch.audio_devices = {'return': 'dm_dots_fixture_return'}
    raw_capture = {'index': 12, 'source': 8, 'properties': {
        'object.serial': '502', 'application.process.id': '42', 'application.process.binary': 'ChatGPT'}}
    with patch.object(sys.modules[__name__], 'pactl', return_value=[raw_capture]):
        assert not watch.desktop_capture_quiescent()
    with patch.object(sys.modules[__name__], 'pactl', return_value=[{'index': 13, 'source': 8, 'properties': {}}]):
        try:
            watch.desktop_capture_quiescent()
        except RuntimeError:
            pass
        else:
            raise AssertionError('unknown capture identity must prevent app mic restoration')
    with patch.object(sys.modules[__name__], 'pactl', return_value=[]):
        assert watch.desktop_capture_quiescent()
    watch.audio_devices['mic'] = 'dm_dots_fixture_mic'
    sources = [{'name': 'dm_dots_fixture_return.monitor', 'index': 202},
               {'name': 'dm_dots_fixture_mic', 'owner_module': 3}]
    internal = {'index': 400, 'source': 202, 'owner_module': '3',
                 'properties': {'media.name': 'DenwaMate_Dots_microphone input'}}
    with patch.object(sys.modules[__name__], 'pactl', side_effect=lambda args: sources if args[-1] == 'sources' else [internal]):
        assert watch.desktop_capture_quiescent()
        internal['owner_module'] = 3
        assert watch.desktop_capture_quiescent()
        internal['owner_module'] = '9'
        try:
            watch.desktop_capture_quiescent()
        except RuntimeError:
            pass
        else:
            raise AssertionError('foreign monitor capture must prevent app mic restoration')

    healthy = {'runner': {'reason': 'usage-limit', 'finalization': 'closed', 'elapsed_seconds': 59.0,
                          'elapsed_limit_exceeded': False, 'channel_end_confirmed': True,
                          'owned_pbx_stopped': True, 'budget_recorded': True},
               'audio_restored': True, 'app_mic_restored': True}
    assert trial_succeeded(healthy)
    assert trial_succeeded({**healthy, 'runner': {**healthy['runner'], 'reason': 'reception-complete'}})
    completed = {**healthy, 'runner': {**healthy['runner'], 'reason': 'reception-complete', 'conversation_seconds': 125},
                 'public_final': {'history_save': 'saved', 'fields': {'name': '確認済み: 青木',
                     'purpose': '確認済み: 見積もり', 'callback': '確認済み: 09012345678'}}}
    assert reception_outcome(completed).startswith('recorded-and-ended')
    assert reception_outcome({**completed, 'runner': {**completed['runner'], 'conversation_seconds': 300.1}}) == 'reception-not-established'
    assert reception_outcome({**completed, 'public_final': {**completed['public_final'], 'history_save': 'failed'}}) == 'reception-not-established'
    refusal_audit = {'field': 'callback', 'operation': 'refuse', 'result': 'applied', 'span_count': 1, 'revision': 1}
    refused = {**completed, 'runner': {**completed['runner'], 'reception_audit': [refusal_audit]},
               'public_final': {**completed['public_final'], 'field_revisions': {'callback': 2},
                                'fields': {**completed['public_final']['fields'], 'callback': '辞退'}}}
    assert 'callback-refused-with-audit' in reception_outcome(refused)
    assert reception_outcome({**refused, 'runner': {**refused['runner'], 'reception_audit': []}}) == 'reception-not-established'
    assert reception_outcome({**refused, 'runner': {**refused['runner'], 'reception_audit': [{**refusal_audit, 'result': 'error:evidence'}]}}) == 'reception-not-established'
    assert reception_outcome({**refused, 'public_final': {**refused['public_final'], 'field_revisions': {'callback': 3}}}) == 'reception-not-established'
    assert reception_outcome({**refused, 'public_final': {**refused['public_final'], 'history_save': 'failed'}}) == 'reception-not-established'
    for runner_change in ({'finalization': 'unconfirmed'}, {'elapsed_seconds': 60.097},
                          {'elapsed_seconds': 60.0, 'elapsed_limit_exceeded': True},
                          {'reason': 'cleanup-unconfirmed'}, {'elapsed_limit_exceeded': None}):
        assert not trial_succeeded({**healthy, 'runner': {**healthy['runner'], **runner_change}})
    assert not trial_succeeded({**healthy, 'early_stop': 'audio-identity-or-isolation-changed'})
    # Normal app-selected capture does not own the shared default or physical
    # microphone mute, but its dedicated device identity still matters.
    app_mic = {'name': 'dedicated-mic', 'index': 1, 'owner_module': 2, 'mute': False,
               'properties': {'object.serial': '3', 'device.class': 'filter'}}
    physical = {'name': 'physical', 'index': 4, 'owner_module': 5, 'mute': False,
                'properties': {'object.serial': '6', 'device.class': 'sound'}}
    app_sink = {'name': 'dedicated-caller', 'index': 7, 'owner_module': 8,
                'properties': {'object.serial': '9'}}
    owner = object.__new__(Trial)
    owner.expected_attempts = 11
    devices = {'mic': app_mic['name'], 'caller': app_sink['name']}
    mic_id, sink_id = ExternalAudio._device_identity(app_mic), ExternalAudio._device_identity(app_sink)
    def inventory(args):
        if args == ['list', 'sources']: return [app_mic, physical]
        if args == ['list', 'sinks']: return [app_sink]
        raise AssertionError('normal verification must not require the shared default')
    with patch.object(sys.modules[__name__], 'pactl', side_effect=inventory):
        owner.verify_devices(devices, mic_id, sink_id)
        app_mic['properties']['object.serial'] = '10'
        try:
            owner.verify_devices(devices, mic_id, sink_id)
        except RuntimeError:
            pass
        else:
            raise AssertionError('changed dedicated microphone identity must be rejected')
    for closing in (True, False):
        owner = object.__new__(Trial)
        owner.args, owner.called, owner.dots_hangup_attempted = None, True, False
        owner.result, owner.stop_meters = {'events': []}, Mock()
        owner.selection_reference = {'captures': [{'source': 1}], 'target_process': {'pid': '1'}}
        owner.sample_streams = Mock(return_value={'captures': [], 'target_process': {'pid': '1'}})
        owner.camera = Mock(return_value=QImage(str(IDLE)))
        with patch.object(sys.modules[__name__], 'chatgpt_recorders', return_value=[]):
            if closing:
                owner.runner_stopping_hangup()
                assert 'early_stop' not in owner.result
                assert owner.result['events'][-1]['kind'] == 'before-hangup-capture-changed-while-closing'
            else:
                owner.hangup_dots()
                assert owner.result['early_stop'] == 'audio-identity-or-isolation-changed'
    print('PASS: 実記録の時系列を複合評価、非活動の複数候補を許容し競合を拒否、公開routeと録音/候補/状態/分離を検査。実通話・聴取の証明ではない')


def record_stream_selection_blocked(run_dir):
    """Save a truthful no-operation continuation without repeating the diagnosis."""
    if attempts_before_run(run_dir) != 8:
        raise ValueError('this record is limited to the restored trial9 preflight')
    previous_path = run_dir / 'result.json'
    previous = json.loads(previous_path.read_text())
    prior_setup = previous.get('setup_final') or {}
    if (previous.get('api_start_calls') != 0 or previous.get('audio_restored') is not True or
            not ready_for_trial(prior_setup, 8)):
        raise RuntimeError('previous preflight is not a restored trial9')
    diagnostic_path = RUNS / 'dots-output-diagnose-20261112' / 'result.json'
    diagnostic = json.loads(diagnostic_path.read_text())
    observed = diagnostic_candidates(diagnostic['samples'])
    if (diagnostic.get('api_start_calls') != 0 or diagnostic.get('audio_recorded') is not False or
            diagnostic.get('audio_restored') is not True or observed['call_output_binding'] != 'unproven'):
        raise RuntimeError('diagnostic facts do not support this blocked record')
    setup = public_setup_snapshot()
    restored = audio_restored()
    if not restored or not ready_for_trial(setup, 8):
        raise RuntimeError('current readiness or blocking condition changed')
    result = {'kind': 'preflight-blocked', 'blocked_reason': 'call-output-binding-unproven',
              'recorded_at': stamp(), 'continued_from_restored_preflight': str(previous_path),
              'diagnostic_reference': str(diagnostic_path),
              'candidate_count': len(observed['during']),
              'new_candidate_count': len(observed['new_during']),
              'still_present_after_count': len(observed['still_present_after']),
              'dots_call_attempted': False, 'audio_recorded': False, 'api_start_calls': 0,
              'quality': 'not-evaluated', 'setup_final': setup, 'audio_restored': restored}
    output_dir = run_dir / 'continuation-001'
    output_dir.mkdir(mode=0o700, exist_ok=False)
    path = output_dir / 'result.json'
    with path.open('x', encoding='utf-8') as output:
        json.dump(result, output, ensure_ascii=False, indent=2)
    os.chmod(path, 0o600)
    print(json.dumps({'result': str(path), 'blocked_reason': result['blocked_reason'],
                      'dots_call_attempted': False, 'api_start_calls': 0,
                      'audio_restored': restored}, ensure_ascii=False))


def record_blocked_consultation(run_dir):
    """Record an observed disconnected browser without starting a call or API."""
    expected = attempts_before_run(run_dir)
    if expected != 7:
        raise ValueError('this preflight record is limited to trial8')
    setup = public_setup_snapshot()
    restored = audio_restored()
    if not restored or not ready_for_trial(setup, expected):
        raise RuntimeError('current readiness or restoration is not confirmed')
    result = {'kind': 'preflight-blocked', 'blocked_reason': 'designated-browser-disconnected',
              'recorded_at': stamp(), 'api_start_calls': 0, 'dots_call_attempted': False,
              'voice_change_published': False, 'quality': 'not-evaluated',
              'setup_final': setup, 'audio_restored': restored}
    run_dir.mkdir(mode=0o700, exist_ok=False)
    path = run_dir / 'result.json'
    with path.open('x', encoding='utf-8') as output:
        json.dump(result, output, ensure_ascii=False, indent=2)
    os.chmod(path, 0o600)
    print(json.dumps({'result': str(path), 'blocked_reason': result['blocked_reason'],
                      'api_start_calls': 0, 'dots_call_attempted': False,
                      'audio_restored': restored, 'quality': 'not-evaluated'}, ensure_ascii=False))


def check_result(path):
    result = json.loads(path.read_text())
    run_dir = path.parent.parent if path.parent.name == 'continuation-001' else path.parent
    expected = attempts_before_run(run_dir)
    if path.parent.name == 'continuation-001' and run_dir in (
            RUNS / 'dots-live-trial21-reception-20261114', RUNS / 'dots-live-trial33-reception-20261114'):
        original_path = run_dir / 'result.json'
        assert restored_initial_mic_preflight(json.loads(original_path.read_text()), run_dir)
        assert result.get('continued_from_restored_preflight') == str(original_path)
    if (expected >= 26 and result.get('api_start_calls') == 0 and
            result.get('failure_stage') == 'dots-call-and-selection' and
            (result.get('blocked_reason') == 'playback-state-not-stable' or
             (run_dir == RUNS / 'dots-live-trial31-reception-20261114' and
              result.get('blocked_reason') == 'dedicated-capture-unavailable'))):
        # Validate a collected failed preflight, not successful execution or
        # reception. The original stop stays immutable under the newer selector.
        assert result['failure_class'] == 'RuntimeError' and result['quality'] == 'not-evaluated'
        assert result['reception_outcome'] == 'reception-not-established' and 'runner' not in result
        assert result['app_mic_restored'] is True and result['audio_restored'] is True
        assert not any(key.endswith('_unconfirmed') and value for key, value in result.items())
        events = result['events']
        assert any(event.get('kind') == 'dots-start' for event in events)
        assert any(event.get('kind') == 'dots-hangup' for event in events)
        assert not any(event.get('action') in {'audio-route', 'audio-confirm', 'prepare', 'start'} for event in events)
        assert not (path.parent / 'caller.wav').exists() and not (path.parent / 'return.wav').exists()
        assert ready_for_trial(result['setup_final'], expected)
        assert ready_for_trial(public_setup_snapshot(), expected) and audio_restored() and not chatgpt_recorders()
        if result['blocked_reason'] == 'dedicated-capture-unavailable':
            # Trial 31 predates rejection diagnostics. Later valid capture
            # metadata cannot fill in the missing instant or explain its cause.
            assert 'capture_rejection' not in result
            assert result['preflight']['budget']['attempts'] == expected
            print('CHECKED (試行成功ではない): capture拒否でAPI/route/録音前に停止。拒否瞬間の値は未保存・原因不明のまま、原失敗/未受付と終話/復旧を確認', path)
        else:
            print('CHECKED (試行成功ではない): 再生状態変化でAPI/route/録音前に停止。原失敗・未受付を保持しDots終話と音声/保存キー復旧を確認', path)
        return
    if (run_dir in (RUNS / 'dots-live-trial28-reception-20261114', RUNS / 'dots-live-trial33-reception-20261114') and
            path.parent.name != 'continuation-001' and
            result.get('api_start_calls') == 0 and
            result.get('blocked_reason') == 'original-app-microphone-not-confirmed'):
        # This is the actual one-shot initial preflight, not a live trial or a
        # continuation. Keep its original bytes and check the failed UI evidence.
        from dots_nonbilling_probe import VOICE_REFERENCE, same_region
        assert result.get('failure_class') == 'RuntimeError' and result.get('failure_stage') == 'initial'
        assert result.get('quality') == 'not-evaluated' and result.get('reception_outcome') == 'reception-not-established'
        assert result.get('audio_restored') is True and not any(
            key.endswith('_unconfirmed') and value for key, value in result.items())
        assert 'runner' not in result and 'setup_final' not in result
        events = result['events']
        image_path = IMAGES / (run_dir.name + '-image-000.png')
        assert len(events) == 2 and events[0].get('kind') == 'image' and events[0].get('path') == str(image_path)
        assert events[1].get('kind') == 'operation-failed' and events[1].get('stage') == 'initial'
        image, original = QImage(str(image_path)), QImage(str(VOICE_REFERENCE))
        assert not image.isNull() and not original.isNull()
        assert not (same_region(image, original, (360, 76, 70, 34)) and
                    same_region(image, original, (430, 262, 160, 28)))
        continued = path.parent / 'continuation-001' / 'result.json'
        if run_dir == RUNS / 'dots-live-trial33-reception-20261114' and continued.exists():
            # Preserve and validate the original unsuccessful stop first, then
            # collect the separately stored one-shot continuation's outcome.
            assert restored_initial_mic_preflight(result, run_dir)
            check_result(continued)
            return
        current = public_setup_snapshot()
        assert current['phase'] == 'idle' and current['key_state'] == 'saved'
        assert current['external_audio']['phase'] == 'idle'
        assert current['budget']['attempts'] == expected and current['budget']['pending_attempts'] == 0
        assert audio_restored() and not chatgpt_recorders()
        print('CHECKED (試行成功ではない): 初期mic画面不一致でDots発信・API開始なし。原結果を保持し現在の音声・保存キー状態を確認', path)
        return
    if (run_dir == RUNS / 'dots-live-trial26-reception-20261114' and
            result.get('api_start_calls') == 0 and
            result.get('failure_stage') == 'dots-call-and-selection'):
        # This actual unpaid attempt ended after a refused prepare. Preserve the
        # original unconfirmed release separately from the later public retry.
        from dots_nonbilling_probe import selected_check_visible
        events = result['events']
        assert result['failure_class'] == 'RuntimeError' and result['quality'] == 'not-evaluated'
        assert 'runner' not in result and result['reception_outcome'] == 'reception-not-established'
        assert result['preflight'] == {'phase': 'idle', 'key_state': 'saved', 'audio_phase': 'idle',
                                       'budget': {'attempts': expected, 'pending_attempts': 0,
                                                  'allowed': True, 'reason': 'within_plan'}}
        def event_index(predicate):
            matches = [i for i, event in enumerate(events) if predicate(event)]
            assert len(matches) == 1
            return matches[0]
        started = event_index(lambda e: e.get('kind') == 'dots-start')
        refused = event_index(lambda e: e.get('action') == 'prepare' and e.get('ok') is False)
        hung_up = event_index(lambda e: e.get('kind') == 'dots-hangup')
        restored_mic = event_index(lambda e: e.get('kind') == 'app-mic-restored' and e.get('value') == 'default')
        release_failed = event_index(lambda e: e.get('action') == 'audio-release' and e.get('ok') is False)
        assert started < refused < hung_up < restored_mic < release_failed
        assert not any(e.get('action') == 'start' for e in events)
        assert result['app_mic_restored'] is True and result['audio_release_unconfirmed'] is True
        assert result['audio_restored'] is False  # Original observation, never rewritten.
        assert (path.parent / 'caller.wav').is_file() and (path.parent / 'return.wav').is_file()
        recovery_path = path.parent / 'audio-recovery-public.json'
        recovery = json.loads(recovery_path.read_text())
        receipt = json.loads((path.parent / 'audio-recovery.json').read_text())
        assert receipt['original_result_sha256'] == hashlib.sha256(path.read_bytes()).hexdigest()
        assert receipt['public_release_sha256'] == hashlib.sha256(recovery_path.read_bytes()).hexdigest()
        assert receipt['original_release_unconfirmed_preserved'] is True and receipt['audio_restored_after'] is True
        assert recovery['action'] == 'audio-release' and recovery['ok'] is True
        assert recovery['phase'] == 'idle' and recovery['key_state'] == 'saved'
        assert recovery['external_audio']['phase'] == 'idle'
        assert recovery['budget']['attempts'] == expected and recovery['budget']['pending_attempts'] == 0
        assert ready_for_trial(receipt['setup_after'], expected)
        image = str(IMAGES / (run_dir.name + '-image-028.png'))
        assert receipt['app_mic_default_checked_image'] == image
        assert any(e.get('kind') == 'image' and e.get('path') == image for e in events)
        assert selected_check_visible(QImage(image), 313) and audio_restored()
        print('CHECKED (試行成功ではない): Dots終話・保存キー状態・後続の音声復旧を確認。prepare拒否で実API未開始', path)
        return
    if (run_dir == RUNS / 'dots-live-trial27-reception-20261114' and
            result.get('app_mic_restore_unconfirmed') is True):
        # Preserve the in-operation failure; a separately observed recovery is
        # not evidence that the trial or its original cleanup succeeded.
        from dots_nonbilling_probe import selected_check_visible
        assert result['api_start_calls'] == 1 and result['app_mic_restored'] is False
        assert result['audio_restored'] is True and result['quality'] == 'not-evaluated'
        assert not any(key.endswith('_unconfirmed') and value for key, value in result.items()
                       if key != 'app_mic_restore_unconfirmed')
        runner, final, setup = result['runner'], result['public_final'], result['setup_final']
        assert runner['reason'] == 'media-fault' and runner['finalization'] == 'closed'
        assert runner['connection_attempts'] == 1 and runner['channel_end_confirmed'] is True
        assert runner['owned_pbx_stopped'] is True and runner['budget_recorded'] is True
        assert result['reception_outcome'] == 'reception-not-established'
        assert final['state'] == 'fault' and final['end_reason'] == 'media-fault'
        assert setup['phase'] == 'finished' and setup['key_state'] == 'saved'
        assert setup['external_audio']['phase'] == 'idle'
        assert setup['budget']['attempts'] == expected + 1 and setup['budget']['pending_attempts'] == 0
        assert setup['budget']['allowed'] is False
        events = result['events']
        def only_event(predicate):
            found = [i for i, event in enumerate(events) if predicate(event)]
            assert len(found) == 1
            return found[0]
        prepared = only_event(lambda e: e.get('action') == 'prepare' and e.get('ok') is True)
        started = only_event(lambda e: e.get('action') == 'start' and e.get('ok') is True)
        hung_up = only_event(lambda e: e.get('kind') == 'dots-hangup')
        assert prepared < started < hung_up
        assert any(prepared < i < started and e.get('action') == 'status' and
                   e.get('ok') is True and e.get('phase') == 'prepared' for i, e in enumerate(events))
        plan = json.loads((IMAGES / 'trial27-budget-plan-request-20261114.json').read_text())
        admitted = json.loads((IMAGES / 'trial27-budget-reconcile-public-20261114.json').read_text())
        conditions, captured = plan['conditions'], result['prepare_requested']
        assert admitted['ok'] is True and admitted['budget']['allowed'] is True
        assert admitted['budget']['plan_conditions'] == conditions
        assert captured == {**{key: conditions[key] for key in
                              ('model', 'voice', 'backend', 'backend_model', 'elapsed', 'usage', 'source', 'managed_audio')},
                            'use_saved_key': True, 'reception_audit': True}
        preflight = result['preflight']
        assert ready_for_trial({'phase': preflight['phase'], 'key_state': preflight['key_state'],
                                'external_audio': {'phase': preflight['audio_phase']},
                                'budget': preflight['budget']}, expected)
        history = json.loads((path.parent / 'history-reread.json').read_text())
        archive = json.loads((path.parent / 'transcript-reread.json').read_text())
        ident = final['binding']['call_record_id']
        assert history['call']['call_record_id'] == archive['call_record_id'] == ident
        assert history['call']['end_reason'] == 'media-fault' and history['call']['snapshot'] == 'frozen'
        assert all(history['call']['fields'][name]['state'] == 'missing' for name in ('name', 'purpose', 'callback'))
        assert final['history_save'] == final['transcript_save'] == archive['status'] == 'saved'
        diagnostic = runner['media_diagnostic']
        assert history['call']['media_diagnostic'] == diagnostic
        first = diagnostic['first_error']
        assert first['source'] == 'live-peer' and first['code'] == 'live-receive'
        assert first['live_receive']['branch'] == 'server_error'
        assert first['live_receive']['server_code'] == 'other' and first['live_receive']['client_command'] == 'unknown'
        fragments = archive['fragments']
        by_sequence = {part['arrival_sequence']: part for part in fragments}
        assert len(by_sequence) == len(fragments) == final['transcript']['received_count']
        assert sorted(by_sequence) == list(range(1, len(fragments) + 1))
        assert all(by_sequence.get(part['arrival_sequence']) == part for part in final['transcript']['fragments'])
        assert {part['speaker'] for part in fragments} == {'caller', 'assistant'}
        for name in ('caller.wav', 'return.wav'):
            with wave.open(str(path.parent / name), 'rb') as recording:
                assert recording.getnframes() > 0 and recording.getframerate() == 8000
        receipt = json.loads((path.parent / 'app-mic-recovery.json').read_text())
        image = Path(receipt['image'])
        assert receipt['original_result_sha256'] == hashlib.sha256(path.read_bytes()).hexdigest()
        assert receipt['original_app_mic_restore_unconfirmed_preserved'] is True
        assert receipt['subsequent_app_mic_default_selected_and_checked'] is True
        assert receipt['image_sha256'] == hashlib.sha256(image.read_bytes()).hexdigest()
        assert selected_check_visible(QImage(str(image)), 313)
        assert receipt['audio_restored'] is True and receipt['no_chatgpt_recorders'] is True
        assert receipt['prior_owned_mic_absent'] is True and audio_restored()
        print('CHECKED (試行成功ではない): media-fault・未成立、原マイク復旧未確認と別途の復旧、両側文字・履歴・WAVを確認', path)
        return
    continued = path.parent / 'continuation-001' / 'result.json'
    if result.get('api_start_calls') == 0 and continued.exists():
        assert result['audio_restored'] is True
        if expected in (19, 27):
            assert restored_initial_mic_preflight(result, run_dir)
        else:
            assert result['setup_final']['budget']['attempts'] == expected
        result = json.loads(continued.read_text())
        assert result['continued_from_restored_preflight'] == str(path)
        path = continued
    if result.get('kind') == 'preflight-blocked':
        setup = result['setup_final']
        if expected == 8 and result['blocked_reason'] == 'call-output-binding-unproven':
            diagnostic = json.loads(Path(result['diagnostic_reference']).read_text())
            observed = diagnostic_candidates(diagnostic['samples'])
            assert result['candidate_count'] == len(observed['during'])
            assert result['new_candidate_count'] == len(observed['new_during'])
            assert result['still_present_after_count'] == len(observed['still_present_after'])
            assert observed['call_output_binding'] == 'unproven'
            assert result['api_start_calls'] == 0 and result['dots_call_attempted'] is False
            assert result['audio_recorded'] is False and result['quality'] == 'not-evaluated'
            assert result['continued_from_restored_preflight'] == str(run_dir / 'result.json')
            assert result['audio_restored'] is True and audio_restored()
            assert ready_for_trial(setup, 8) and ready_for_trial(public_setup_snapshot(), 8)
            print('CHECKED (試行成功ではない): 通話出力の対応根拠不足で新通話・録音・API未開始。保存キーと音声復旧を確認', path)
            return
        assert expected == 7 and result['blocked_reason'] == 'designated-browser-disconnected'
        assert result['api_start_calls'] == 0 and result['dots_call_attempted'] is False
        assert result['voice_change_published'] is False and result['quality'] == 'not-evaluated'
        assert result['audio_restored'] is True and audio_restored()
        assert setup['phase'] == 'idle' and setup['key_state'] == 'saved'
        assert setup['external_audio']['phase'] == 'idle'
        assert setup['budget'] == {'attempts': expected, 'pending_attempts': 0,
                                   'allowed': True, 'reason': 'within_plan'}
        assert public_setup_snapshot() == setup
        print('CHECKED: ブラウザ未接続として記録した前準備は通話/API未開始。現在の保存キー・音声復旧状態を確認。ブラウザの現状態と実会話は未確認', path)
        return
    if (expected == 9 and result.get('api_start_calls') == 0 and
            result.get('failure_stage') == 'app-microphone-selection' and result.get('app_mic_restore_unconfirmed')):
        # Keep the failed in-operation restoration distinct from a later,
        # explicitly recorded, actual UI recovery. This is not a trial success.
        from dots_nonbilling_probe import selected_check_visible
        recovery = json.loads((path.parent / 'app-mic-recovery.json').read_text())
        assert recovery['original_result_sha256'] == hashlib.sha256(path.read_bytes()).hexdigest()
        assert recovery['original_app_mic_restore_unconfirmed_preserved'] is True
        assert result['app_mic_restored'] is False and result['quality'] == 'not-evaluated'
        assert result['app_mic_selection']['observed'] == 'dedicated'
        assert not any(e.get('kind') == 'dots-start' or e.get('action') in {'prepare', 'start'} for e in result['events'])
        assert recovery['subsequent_app_mic_default_selected_and_checked'] is True
        assert selected_check_visible(QImage(recovery['image']), 313)
        assert recovery['audio_restored'] is True and audio_restored()
        assert ready_for_trial(result['setup_final'], 9) and ready_for_trial(public_setup_snapshot(), 9)
        print('CHECKED (試行成功ではない): API・通話未開始。原操作のアプリmic復旧未確認は保持、別途実画面で元設定とOS音声を復旧', path)
        return
    if (expected == 8 and result.get('api_start_calls') == 0 and
            result.get('blocked_reason') == 'call-output-ambiguous'):
        # Validate this actual call's metadata and cleanup without elevating a
        # safely stopped operation into a successful conversation.
        assert result['failure_stage'] == 'dots-call-and-selection'
        events, samples = result['events'], result['stream_samples']
        assert any(e['kind'] == 'dots-timer' for e in events)
        assert any(e['kind'] == 'dots-hangup' for e in events)
        assert not any(e['kind'] == 'stream-selected' for e in events)
        forbidden = {'audio-scan', 'audio-route', 'audio-confirm', 'prepare', 'start'}
        assert not any(e.get('action') in forbidden for e in events)
        assert not (path.parent / 'caller.wav').exists() and not (path.parent / 'return.wav').exists()
        before = next(s for s in samples if s['label'] == 'before-start')
        calls = [s for s in samples if s['label'] == 'call']
        capture = next(s['captures'][0] for s in calls if s['captures'])
        if result.get('selection_method') == 'composite-call-correlation-v1':
            try:
                select_changed_stream(before, calls, capture['source'])
            except RuntimeError as error:
                assert str(error) == 'call-output-ambiguous'
            else:
                raise AssertionError('recorded candidates were not ambiguous under the recorded method')
        else:
            # Preserve the earlier method's decision as a historical fact; do
            # not use a newer predicate to rewrite that stopped operation.
            prior = {stream_key(s) for s in before['chatgpt_playback_before_pairing']}
            changed = {stream_key(s) for s in calls[-1]['same_process_playback']} - prior
            assert len(changed) > 1
        after = next(s for s in samples if s['label'] == 'after-hangup')
        assert after['captures'] == [] and after['target_process'] == calls[-1]['target_process']
        assert not any(key.endswith('_unconfirmed') and value for key, value in result.items())
        assert result['audio_restored'] is True and audio_restored()
        assert ready_for_trial(result['setup_final'], expected)
        assert ready_for_trial(public_setup_snapshot(), expected)
        print('CHECKED (試行成功ではない): 複数候補でroute・録音・API前に停止し、UI終話・保存キー・音声復旧を確認', path)
        return
    if (expected == 8 and result.get('api_start_calls') == 0 and
            result.get('selection_method') == 'composite-call-correlation-v1' and
            result.get('audio_release_unconfirmed')):
        # Preserve the immutable failed operation separately from the later
        # public recovery and the current, independently observed state.
        assert result['quality'] == 'not-evaluated' and 'runner' not in result
        assert result['audio_restored'] is False and result['failure_class'] == 'RuntimeError'
        assert result['blocked_reason'] == 'playback-candidates-changed'
        events, samples = result['events'], result['stream_samples']
        assert any(e.get('kind') == 'stream-selected' for e in events)
        assert any(e.get('kind') == 'dots-hangup' for e in events)
        assert any(e.get('action') == 'audio-route' and e.get('ok') is True for e in events)
        assert not any(e.get('action') in {'prepare', 'start'} for e in events)
        assert any(e.get('action') == 'audio-release' and e.get('ok') is False for e in events)
        assert next(s for s in samples if s['label'] == 'after-hangup')['captures'] == []
        prepare_samples = [s for s in samples if s['label'] == 'before-prepare']
        assert len(prepare_samples) >= 2
        assert ({stream_key(s) for s in prepare_samples[-1]['same_process_playback']} !=
                {stream_key(s) for s in prepare_samples[0]['same_process_playback']})
        assert audio_restored() and ready_for_trial(public_setup_snapshot(), expected)
        print('CHECKED (試行成功ではない): 候補変化でAPI前停止・UI終話。原記録では音声解除未確認、その後の現在状態は復旧・保存キー維持', path)
        return
    if expected == 10 and result.get('blocked_reason') == 'public-readiness':
        # A refused budget/preparation is a recorded preflight, not a trial.
        preflight = result['preflight']
        assert result['api_start_calls'] == 0 and 'runner' not in result
        assert result['quality'] == 'not-evaluated' and result['failure_class'] == 'RuntimeError'
        assert preflight['budget']['attempts'] == expected
        observed = {'phase': preflight['phase'], 'key_state': preflight['key_state'],
                    'external_audio': {'phase': preflight['audio_phase']}, 'budget': preflight['budget']}
        assert not ready_for_trial(observed, expected)
        if 'setup_final' in result:
            assert not ready_for_trial(result['setup_final'], expected)
        assert not any(event.get('kind') == 'dots-start' or event.get('action') in
                       {'audio-prepare', 'prepare', 'start'} for event in result['events'])
        assert result['audio_restored'] is True and audio_restored()
        print('CHECKED (試行成功ではない): 公開準備条件で停止し、Dots発信・API開始なし。音声復旧を確認', path)
        return
    if expected in (8, 9, 10) and result.get('api_start_calls') == 0 and result.get('failure_class'):
        # A safely collected failed preflight is a result to inspect, not a
        # successful live trial. Never change the original operation record.
        assert result['quality'] == 'not-evaluated' and 'runner' not in result
        assert any(event.get('kind') == 'operation-failed' for event in result['events'])
        assert not any(key.endswith('_unconfirmed') and value for key, value in result.items())
        assert result['audio_restored'] is True and audio_restored()
        if result.get('app_mic_selection'):
            assert result.get('app_mic_restored') is True
        assert ready_for_trial(result['setup_final'], expected)
        assert ready_for_trial(public_setup_snapshot(), expected)
        print('CHECKED (試行成功ではない): 前準備失敗・実API未開始、保存キー・試行境界と音声復旧を確認。実UI終話操作と実会話は未証明', path)
        return
    assert result['api_start_calls'] == 1 and result['audio_restored'] is True
    runner = result['runner']
    assert runner['finalization'] == 'closed'
    assert runner.get('elapsed_limit_exceeded') is not True
    assert type(runner.get('elapsed_seconds')) in (int, float)
    if runner.get('conversation_seconds') is None:
        assert runner['elapsed_seconds'] <= (result.get('prepare_requested') or LEGACY_TRIAL_SETTINGS)['elapsed']
    assert runner['connection_attempts'] == 1
    assert runner['channel_end_confirmed'] and runner['owned_pbx_stopped'] and runner['budget_recorded']
    assert any(event.get('kind') == 'dots-hangup' for event in result['events'])
    assert not any(key.endswith('_unconfirmed') and value for key, value in result.items())
    if expected in (7, 8):
        assert not result.get('failure_class')
        assert result['prepare_requested'] == LEGACY_TRIAL_SETTINGS
    setup = result['setup_final']
    assert setup['key_state'] == 'saved' and setup['external_audio']['phase'] == 'idle'
    assert setup['budget']['attempts'] == expected + 1 and setup['budget']['pending_attempts'] == 0
    assert setup['budget']['allowed'] is False  # Fresh official cost is needed after this trial.
    assert audio_restored()
    if expected >= 9:
        assert result.get('app_mic_restored') is True
        assert result.get('return_stream_observed') is True
    if expected == 9:
        capture = runner['diagnostic_audio']
        assert capture['saved'] is True
        pcmu = (path.parent / 'live-output.pcmu').read_bytes()
        pcm = (path.parent / 'live-output.s16le').read_bytes()
        assert len(pcmu) == capture['pcmu_bytes'] <= 64000
        assert len(pcm) == capture['pcm_bytes'] == 2 * len(pcmu)
        assert (path.parent / 'return.wav').is_file()
        peak = max((abs(sample) for (sample,) in struct.iter_unpack('<h', pcm)), default=0)
        if peak < 500:
            print('挨拶未達: 保存されたLive出力に有音を観測できず、発声・聴取は未確認')
        else:
            print('Live有音を記録。挨拶の内容・聴取・自然さの証明ではない')
    print('PASS: 実単回start、closed/channel/PBX/費用記録、保存キー維持、終話/復旧。自然会話の判定は別', path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--check-images', action='store_true')
    mode.add_argument('--check-stream-selection', action='store_true')
    mode.add_argument('--check-result', type=Path, help='result.json or its run directory')
    mode.add_argument('--execute', action='store_true')
    mode.add_argument('--record-blocked-consultation', action='store_true')
    mode.add_argument('--record-stream-selection-blocked', action='store_true')
    parser.add_argument('--continue-restored-preflight', action='store_true',
                        help='explicitly continue only the restored, unpaid trial21 or trial33 initial microphone-page preflight')
    parser.add_argument('--window', type=lambda value: int(value, 0))
    parser.add_argument('--pid', type=int)
    parser.add_argument('--start-ticks', type=int)
    parser.add_argument('--size', nargs=2, type=int)
    parser.add_argument('--run-dir', type=Path)
    parser.add_argument('--port', type=int, default=8767, help='loopback setup server port (default: 8767)')
    args = parser.parse_args()
    if args.continue_restored_preflight and not args.execute:
        parser.error('preflight continuation requires --execute')
    try:
        configure_port(args.port)
    except ValueError as error:
        parser.error(str(error))
    if args.check_images:
        check_images()
    elif args.check_stream_selection:
        check_stream_selection()
    elif args.check_result:
        path = args.check_result
        check_result(path / 'result.json' if path.is_dir() else path)
    elif args.record_stream_selection_blocked:
        if args.run_dir is None:
            parser.error('the restored trial9 run directory is required')
        record_stream_selection_blocked(args.run_dir)
    elif args.record_blocked_consultation:
        if args.run_dir is None:
            parser.error('a new bounded trial8 run directory is required')
        record_blocked_consultation(args.run_dir)
    else:
        if not all((args.window, args.pid, args.start_ticks, args.size, args.run_dir)):
            parser.error('current observed target and a bounded trial7 through trial33 run directory required')
        try:
            attempts_before_run(args.run_dir)
        except ValueError as error:
            parser.error(str(error))
        raise SystemExit(Trial(args).run())


if __name__ == '__main__':
    main()
