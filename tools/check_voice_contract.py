#!/usr/bin/env python3
"""Local GPT-Live contract checks; never contacts OpenAI or reads a key."""
import sys
sys.dont_write_bytecode = True
import base64
import io
import json
import logging
import os
from pathlib import Path
import queue
import socket
import ssl
import struct
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch
from websockets.sync.server import serve
from websockets.exceptions import InvalidStatus
from websockets.http11 import Response
from voice_ai import OpenAILiveAdapter, MockVoiceAI, REPLY_STYLE, encode_ulaw, decode_ulaw


class MemoryTransport:
    def __init__(self, events):
        self.events = list(events)
        self.sent = []
        self.closed = False

    def send(self, message):
        self.sent.append(json.loads(message))

    def recv(self, timeout):
        if not self.events:
            raise TimeoutError("no session.closed")
        return json.dumps(self.events.pop(0))

    def close(self):
        self.closed = True


class LiveContractTests(unittest.TestCase):
    def test_startup_wait_combines_primary_and_sideband_delays(self):
        import poc_server
        transport = poc_server.MockLiveTransport()
        original_send = transport.send
        timers = []
        attaches = []
        def send(value):
            if json.loads(value)['type'] == 'session.start':
                timer = threading.Timer(.9, lambda: transport.emit(
                    {'type': 'session.started', 'session': {'id': 'loopback-mock'}}))
                timers.append(timer)
                timer.start()
                return
            return original_send(value)
        transport.send = send
        adapter = OpenAILiveAdapter(transport)
        class SilentSideband:
            def __init__(self): self.closed = threading.Event()
            def recv(self, timeout):
                self.closed.wait(timeout)
                raise TimeoutError('fixture poll')
            def close(self): self.closed.set()
        def attach(_session_id):
            attaches.append(1)
            threading.Event().wait(1.25)  # Below the real attach's 1.5s bound.
            return SilentSideband()
        adapter.private_reflection_connect = attach
        peer = poc_server.LiveMediaPeer(adapter_factory=lambda: adapter, wait_started=False,
                                        backend_model='gpt-6-luna', private_proxy_enabled=True, live_greeting=False)
        try:
            self.assertFalse(peer.startup_ready.wait(2))
            self.assertTrue(peer.startup_ready.wait(2))
            self.assertEqual(attaches, [1])
            self.assertTrue(peer.active)
        finally:
            peer.close()
            for timer in timers: timer.join()

    def test_close_drains_after_bounded_sideband_attach_is_retired(self):
        import poc_server
        entered, release = threading.Event(), threading.Event()
        sent = []
        transport = poc_server.MockLiveTransport()
        # Keep this case focused on the attach/close race, not a full primary
        # audio queue while the intentionally blocked receiver owns recv.
        transport.produce = lambda: transport.stop.wait()
        original_send = transport.send
        def send(value):
            sent.append(json.loads(value)['type'])
            return original_send(value)
        transport.send = send
        adapter = OpenAILiveAdapter(transport)
        class SilentSideband:
            def __init__(self): self.closed = threading.Event()
            def recv(self, timeout):
                self.closed.wait(timeout)
                raise TimeoutError('fixture poll')
            def close(self):
                threading.Event().wait(1)  # A slow but bounded sideband close.
                self.closed.set()
        def attach(_session_id):
            entered.set()
            if not release.wait(1.8):
                raise TimeoutError('fixture attachment timeout')
            return SilentSideband()
        adapter.private_reflection_connect = attach
        peer = poc_server.LiveMediaPeer(adapter_factory=lambda: adapter, wait_started=False,
                                        backend_model='gpt-6-luna', private_proxy_enabled=True, live_greeting=False)
        try:
            self.assertTrue(entered.wait(2))
            peer.gate()
            peer.finalizer.join(1.2)
            self.assertTrue(peer.finalizer.is_alive(), 'bounded attach was abandoned before the close drain')
            release.set()
            peer.finalizer.join(3)
            self.assertFalse(peer.finalizer.is_alive())
            self.assertEqual(sent.count('session.close'), 1)
            self.assertTrue(adapter.finalized)
            self.assertEqual(adapter.usage_seconds, 2)
            self.assertEqual(adapter.startup_diagnostic.snapshot()['failure'], None)
            self.assertIsNone(peer.error)
        finally:
            release.set()
            peer.close()

    def test_sideband_attach_failure_keeps_only_safe_startup_classification(self):
        import poc_server
        from voice_ai import StartupDiagnostics, clean_startup_diagnostic
        secret = 'fixture-secret-in-provider-error'
        adapter = OpenAILiveAdapter(poc_server.MockLiveTransport())
        def fail(_session_id):
            raise RuntimeError(secret)
        adapter.private_reflection_connect = fail
        peer = poc_server.LiveMediaPeer(adapter_factory=lambda: adapter, wait_started=False,
                                        backend_model='gpt-6-luna', private_proxy_enabled=True, live_greeting=False)
        try:
            self.assertTrue(peer.startup_ready.wait(3))
            diagnostic = adapter.startup_diagnostic.snapshot()
            self.assertEqual(diagnostic['failure'], 'sideband_unavailable')
            self.assertEqual(diagnostic['sideband']['phase'], 'failed')
            self.assertEqual(diagnostic['sideband']['category'], 'unknown')
            self.assertNotIn(secret, json.dumps(diagnostic))
            self.assertFalse(peer.active)
            self.assertEqual(peer.route_error, 'reflected Live route unavailable')
        finally:
            peer.close()
        from websockets.exceptions import ConnectionClosed
        from websockets.frames import Close
        for error, category, status, close in ((TimeoutError(secret), 'timeout', None, None),
                                               (InvalidStatus(Response(403, secret, {})), 'http_rejected', 403, None),
                                               (ConnectionClosed(Close(1008, secret), None), 'closed', None, 1008)):
            with self.subTest(category=category), patch('websockets.sync.client.connect', side_effect=error):
                trace = StartupDiagnostics(); trace.mark('connect_attempt'); trace.sideband_begin()
                with self.assertRaises(RuntimeError) as caught:
                    OpenAILiveAdapter.connect_authorized_sideband('fixture-session', api_key=secret, allow_network=True)
                trace.sideband_end(caught.exception)
                diag = trace.snapshot()['sideband']
                self.assertEqual((diag['phase'], diag['category'], diag['http_status']), ('failed', category, status))
                self.assertEqual(diag['close_code'], close)
                self.assertIsNotNone(diag['started_seconds'])
                self.assertIsNotNone(diag['duration_seconds'])
                self.assertNotIn(secret, json.dumps(diag))
        malformed = clean_startup_diagnostic({'sideband': {'phase': 'failed', 'category': {},
            'started_seconds': 10**1000, 'duration_seconds': True}})
        self.assertIsNone(malformed['sideband']['category'])
        self.assertIsNone(malformed['sideband']['started_seconds'])

    def test_reflected_audio_module_is_in_existing_source_bundle(self):
        from make_windows_bundle import FILES
        self.assertIn('tools/private_audio.py', FILES)
        # The budget's source fingerprint also requires the short-trial driver.
        self.assertIn('tools/private_browser_short_trial.py', FILES)

    def test_reflected_lost_queue_reply_reholds_or_gates(self):
        from private_audio import ReflectedRelay
        for held in (True, False):
            with self.subTest(rehold_acknowledged=held):
                relay = ReflectedRelay.__new__(ReflectedRelay)
                relay.lock, relay.stopped, relay.fault = threading.RLock(), threading.Event(), Mock()
                relay.collector = Mock()
                snapshot = {'text': 'fixture', 'version': 'a' * 64}
                relay.collector.snapshot.return_value = snapshot
                commands = []
                def control(command):
                    commands.append(command.split()[0])
                    if command.startswith('RPROXYHOLD'):
                        if held: return 'proxy:uncertain:4'
                        raise TimeoutError('synthetic lost reply')
                    raise TimeoutError('synthetic lost reply')
                slot = {'candidate': {'id': 1, 'pcm24': bytes(6)}, 'version': snapshot['version'],
                        'expires': time.monotonic() + 3}
                state = {'revision': 3, 'intent': 'fixture', 'context': [], 'slot': slot, 'deadline': time.monotonic() + 5,
                         'control': control, 'review': lambda *_: 'allow'}
                relay.recovery = state
                relay._run_review(state, slot, snapshot)
                self.assertEqual(commands, ['RPROXYAPPROVE', 'RPROXYINVALID', 'RPROXYHOLD'])
                self.assertIsNone(relay.recovery)
                self.assertEqual(relay.stopped.is_set(), not held)
                self.assertEqual(relay.fault.call_count, int(not held))

    def test_reflected_candidate_timeout_invalidates_late_review_and_continues(self):
        from private_audio import ReflectedRelay
        relay = ReflectedRelay.__new__(ReflectedRelay)
        relay.lock, relay.stopped, relay.fault = threading.RLock(), threading.Event(), Mock()
        relay.collector = Mock()
        candidate = {'id': 1, 'pcm24': bytes(6)}
        version = 'a' * 64
        slot = {'candidate': candidate, 'version': version, 'expires': 1.0}
        commands = []
        def control(line):
            commands.append(line)
            return 'candidate:invalidated'
        state = {'revision': 3, 'intent': 'fixture', 'context': [], 'slot': slot,
                 'control': control, 'review': lambda *_: 'allow', 'deadline': 10.0, 'enabled': True}
        relay.recovery = state
        relay._tick(2.0)
        self.assertIsNone(state['slot'])
        self.assertEqual(len(commands), 1)
        self.assertTrue(commands[0].startswith('RPROXYINVALID '))
        relay._run_review(state, slot, {'text': 'fixture', 'version': version})
        self.assertFalse(any(c.startswith('RPROXYAPPROVE ') for c in commands))
        # The overall window may expire before this candidate's own timer.
        later = {'candidate': {'id': 3, 'pcm24': bytes(6)}, 'version': version, 'expires': time.monotonic() + 30}
        state.update(slot=later, deadline=time.monotonic() - 1, control=control)
        relay._run_review(state, later, {'text': 'fixture', 'version': version})
        self.assertIsNone(state['slot'])
        self.assertFalse(any(c.startswith('RPROXYAPPROVE ') for c in commands))
        # A later candidate can still enter review; the timeout does not
        # permanently stop the same call's recovery window.
        state['deadline'] = 10.0
        relay.collector.next_candidate.return_value = {'id': 2, 'pcm24': bytes(6)}
        relay.collector.snapshot.return_value = {'text': '新しい発話', 'version': 'b' * 64}
        def next_control(line):
            commands.append(line)
            return 'candidate:pending'
        state['control'] = next_control
        with patch('private_audio.threading.Thread') as review_thread:
            relay._tick(2.1)
        self.assertEqual(state['slot']['candidate']['id'], 2)
        review_thread.return_value.start.assert_called_once()

    def test_reflected_relay_rechecks_late_text_and_has_finite_timeout(self):
        from private_audio import ReflectedRelay
        import time
        class Connection:
            def __init__(self): self.events, self.closed = queue.Queue(), threading.Event()
            def recv(self, timeout):
                try: return self.events.get(timeout=timeout)
                except queue.Empty: raise TimeoutError from None
            def close(self): self.closed.set()
            def emit(self, event): self.events.put(json.dumps(event))
        conn, forwarded, faults = Connection(), [], []
        relay = ReflectedRelay(conn, forwarded.append, lambda: faults.append(True))
        relay.RECOVERY_SECONDS = 4.0
        controls, registered, calls = [], {}, []
        first_started, release_first, second_done = threading.Event(), threading.Event(), threading.Event()
        def control(line):
            controls.append(line)
            parts = line.split()
            if parts[0] == 'RPROXYTIMEOUT': return 'proxy:not-sent'
            key = tuple(parts[1:4])
            if parts[0] == 'RPROXYCANDIDATE':
                registered['key'] = key
                return 'candidate:pending'
            if parts[0] == 'RPROXYINVALID':
                if registered.get('key') != key: return 'error:candidate'
                registered.clear()
                return 'candidate:invalidated'
            if parts[0] == 'RPROXYAPPROVE':
                if registered.get('key') != key: return 'error:candidate'
                registered.clear()
                second_done.set()
                return 'candidate:queued'
            if parts[0] == 'RPROXYQUERY': return 'candidate:missing'
            raise AssertionError(parts[0])
        def review(revision, candidate, version, intent, text, context):
            calls.append((candidate, version, text))
            if len(calls) == 1:
                first_started.set()
                if not release_first.wait(3): raise TimeoutError
            return 'allow'
        try:
            self.assertFalse(relay.audio_observed_after_dispatch(3))
            relay.mark_dispatch(3)
            relay.begin(3, '明日返事', [], control, review)
            relay.activate(3)
            conn.emit({'type': 'session.output_transcript.delta', 'event_id': 'one',
                       'start_ms': 0, 'end_ms': 60, 'delta': '明日返事'})
            for index in range(13):
                pcm = struct.pack('<h', 5000 if index < 3 else 0) * 480
                conn.emit({'type': 'session.output_audio.delta', 'start_ms': index * 20, 'end_ms': (index + 1) * 20,
                           'delta': base64.b64encode(pcm).decode()})
            self.assertTrue(first_started.wait(2))
            self.assertTrue(relay.audio_observed_after_dispatch(3))
            self.assertFalse(relay.audio_observed_after_dispatch(4))
            conn.emit({'type': 'session.output_transcript.delta', 'event_id': 'two',
                       'start_ms': 40, 'end_ms': 60, 'delta': '追加'})
            self.assertTrue(second_done.wait(2))
            release_first.set()
            self.assertEqual(len(calls), 2)
            self.assertNotEqual(calls[0][:2], calls[1][:2])
            self.assertEqual(calls[1][2], '明日返事追加')
            self.assertEqual(sum(line.startswith('RPROXYAPPROVE ') for line in controls), 1)
            self.assertTrue(any(line.startswith('RPROXYINVALID ') for line in controls))
            self.assertEqual(forwarded, [])
            relay.cancel()
            relay.mark_dispatch(4)
            self.assertFalse(relay.audio_observed_after_dispatch(4))
            relay.RECOVERY_SECONDS = .1
            relay.begin(4, '別の指示', [], control, review)
            relay.activate(4)
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline and not any(c == 'RPROXYTIMEOUT 4' for c in controls):
                threading.Event().wait(.02)
            self.assertIn('RPROXYTIMEOUT 4', controls)
        finally:
            release_first.set()
            relay.close()
        self.assertEqual(faults, [])

    def test_reflected_connection_is_explicit_and_captured_at_start(self):
        first, later = Mock(), Mock()
        ai = OpenAILiveAdapter(MemoryTransport([]))
        ai.private_reflection_connect = first
        ai.start(backend_model='gpt-6-luna', private_proxy_enabled=True)
        ai.private_reflection_connect = later
        self.assertIs(ai._private_reflection_connect, first)
        ordinary = OpenAILiveAdapter(MemoryTransport([]))
        ordinary.private_reflection_connect = first
        ordinary.start(backend_model='gpt-6-luna', private_proxy_enabled=False)
        self.assertIsNone(ordinary._private_reflection_connect)
        with patch('websockets.sync.client.connect') as connect:
            with self.assertRaises(PermissionError):
                OpenAILiveAdapter.connect_authorized_sideband('live_123', api_key='synthetic-key')
            connect.assert_not_called()
            with self.assertRaises(ValueError):
                OpenAILiveAdapter.connect_authorized_sideband('../bad', api_key='synthetic-key', allow_network=True)
            connect.assert_not_called()
            OpenAILiveAdapter.connect_authorized_sideband('live_123', api_key='synthetic-key', allow_network=True)
            self.assertEqual(connect.call_count, 1)
            self.assertEqual(connect.call_args.args[0], 'wss://api.openai.com/v1/live/sessions/live_123/attach')

    def test_reflected_pcmu_session_audio_forms_a_candidate(self):
        from private_audio import ReflectedCandidates
        from voice_ai import decode_ulaw, encode_ulaw
        capture = ReflectedCandidates()
        voice, quiet = struct.pack('<h', 9000) * 160, bytes(320)
        forwarded = b''
        for index in range(13):
            pcm = voice if index < 3 else quiet
            forwarded += capture.audio({'start_ms': index * 20, 'end_ms': index * 20 + 20,
                                        'delta': base64.b64encode(encode_ulaw(pcm)).decode()}, 1.0)
        self.assertEqual(len(forwarded), 13 * 320)
        self.assertEqual(forwarded[:320], decode_ulaw(encode_ulaw(voice)))
        capture.transcript({'start_ms': 0, 'end_ms': 60, 'delta': '明日返事します', 'event_id': 'pcmu'})
        candidate = capture.next_candidate(2.0)
        self.assertIsNotNone(candidate)
        self.assertEqual(candidate['voiced'], ((0, 20), (20, 40), (40, 60)))
        self.assertEqual(capture.snapshot(candidate)['text'], '明日返事します')

    def test_reflected_candidate_timestamps_coverage_replay_gap_and_text_version(self):
        from private_audio import ReflectedCandidates, FRAME_BYTES
        capture = ReflectedCandidates()
        voice = struct.pack('<h', 3000) * (FRAME_BYTES // 2)
        quiet = bytes(FRAME_BYTES)
        def audio(start, data):
            return {'type': 'session.output_audio.delta', 'start_ms': start, 'end_ms': start + 20,
                    'delta': base64.b64encode(data).decode()}
        def text(event_id, start, end, value):
            return {'type': 'session.output_transcript.delta', 'event_id': event_id,
                    'start_ms': start, 'end_ms': end, 'delta': value}
        self.assertEqual(len(capture.audio(audio(0, voice), 0.0)), 320)
        # Replayed reflected audio has no event_id and must not be played twice.
        self.assertEqual(capture.audio(audio(0, voice), 0.0), b'')
        with self.assertRaises(ValueError):
            capture.audio(audio(0, quiet), 0.0)
        # The rejected conflicting replay discards the affected partial VAD.
        capture = ReflectedCandidates()
        capture.audio(audio(0, voice), 0.0)
        capture.audio(audio(20, voice), 0.0)
        capture.audio(audio(40, voice), 0.0)
        for at in range(60, 260, 20):
            capture.audio(audio(at, quiet), 0.0)
        self.assertIsNone(capture.next_candidate(0.49))
        candidate = capture.next_candidate(0.5)
        self.assertIsNotNone(candidate)
        self.assertIsNone(capture.snapshot(candidate))
        capture.transcript(text('zero', 0, 0, 'not audio evidence'))
        capture.transcript(text('one', 0, 40, '明日'))
        self.assertIsNone(capture.snapshot(candidate))
        capture.transcript(text('two', 40, 60, '返事します'))
        first = capture.snapshot(candidate)
        self.assertEqual(first['text'], '明日返事します')
        self.assertTrue(first['contained'])
        capture.transcript(text('two', 40, 60, '返事します'))
        self.assertEqual(capture.snapshot(candidate), first)
        capture.transcript(text('three', 40, 60, '追加'))
        self.assertNotEqual(capture.snapshot(candidate)['version'], first['version'])
        self.assertFalse(capture.snapshot(candidate)['contained'])
        with self.assertRaises(ValueError):
            capture.transcript(text('two', 40, 60, '別内容'))

        gap = ReflectedCandidates()
        gap.audio(audio(1000, voice), 0.0)
        gap.audio(audio(1040, voice), 0.0)  # missing [1020,1040)
        for at in range(1060, 1260, 20):
            gap.audio(audio(at, quiet), 0.0)
        self.assertIsNone(gap.next_candidate(1.0))
        gap.audio(audio(1260, voice), 1.0)
        for at in range(1280, 1480, 20):
            gap.audio(audio(at, quiet), 1.0)
        next_segment = gap.next_candidate(1.5)
        self.assertIsNotNone(next_segment)
        gap.transcript(text('spans-gap', 1040, 1280, '前の区間と次の区間'))
        self.assertFalse(gap.snapshot(next_segment)['contained'])
        with self.assertRaises(ValueError):
            gap.audio({'type': 'session.output_audio.delta', 'start_ms': 1480, 'end_ms': 1500,
                       'delta': base64.b64encode(b'bad').decode()}, 1.0)

    def test_private_audio_review_request_and_result_bind_candidate_and_version(self):
        from voice_ai import private_audio_review_request, private_audio_review_result
        version = 'a' * 64
        request = private_audio_review_request('gpt-6-luna', 3, 9, version, '明日の返事',
            '明日お返事します', [{'speaker': 'caller', 'text': 'いつですか', 'received_after_gate': False},
                             {'speaker': 'assistant', 'text': '非表示', 'received_after_gate': True}],
            [{'revision': 1, 'instruction': '私的事情は伝えない'}, {'revision': 3, 'instruction': '明日返事'}])
        payload = json.loads(request['input'][0]['content'])
        self.assertEqual((payload['revision'], payload['candidate_id'], payload['text_version']), (3, 9, version))
        self.assertEqual(payload['conversation'], [{'speaker': 'caller', 'text': 'いつですか'}])
        self.assertEqual([item['current'] for item in payload['private_directives']], [False, True])
        self.assertEqual((request['model'], request['max_output_tokens'], request['store']), ('gpt-6-luna', 1024, False))
        proposal = {'revision': 3, 'candidate_id': 9, 'text_version': version, 'action': 'allow'}
        response = {'status': 'completed', 'output': [{'type': 'message', 'content': 'ignored'},
            {'type': 'function_call', 'name': 'review_private_audio_segment', 'arguments': json.dumps(proposal)}]}
        self.assertEqual(private_audio_review_result(response, 3, 9, version), 'allow')
        for change in ({'revision': 2}, {'candidate_id': 8}, {'text_version': 'b' * 64}, {'action': 'say'},
                       {'revision': True}, {'action': []}):
            item = dict(response['output'][1], arguments=json.dumps({**proposal, **change}))
            with self.subTest(change=change), self.assertRaises(ValueError):
                private_audio_review_result({'status': 'completed', 'output': [item]}, 3, 9, version)
        with self.assertRaises(ValueError):
            private_audio_review_result({'status': 'completed', 'output': response['output'] * 2}, 3, 9, version)
        with self.assertRaises(ValueError):
            private_audio_review_request('gpt-6-luna', 3, 9, version, '明日', '', [])

    def test_private_response_journal_preserves_inflight_and_failure_as_unknown(self):
        from voice_ai import PrivateResponsesUsage
        journal = PrivateResponsesUsage(3)
        first, second = journal.reserve(), journal.reserve()
        usage = {'response_id': 'resp-one', 'usage': {'input_tokens': 7, 'output_tokens': 3}}
        journal.settle(first, usage)
        usage['usage']['input_tokens'] = 999
        third = journal.reserve()
        journal.settle(third, None)
        snapshot = journal.snapshot(seal=True)
        self.assertEqual(snapshot, [{'response_id': 'resp-one', 'usage': {'input_tokens': 7, 'output_tokens': 3}}, {}, {}])
        with self.assertRaises(ValueError):
            journal.reserve()
        with self.assertRaises(ValueError):
            journal.settle(first, usage)
        # A late result cannot rewrite the already returned final snapshot.
        journal.settle(second, {'response_id': 'resp-late', 'usage': {}})
        self.assertEqual(snapshot[1], {})
        for invalid in (0, -1, 65, True):
            with self.assertRaises(ValueError):
                PrivateResponsesUsage(invalid)

    def test_private_responses_transport_reserves_and_accounts_without_network(self):
        from voice_ai import PrivateResponsesTransport, private_proxy_request
        request = private_proxy_request('gpt-6-luna', 2, '非公開fixture', [])
        receipt = {'id': 'resp-fixture', 'usage': {'input_tokens': 9, 'output_tokens': 4},
                   'status': 'completed', 'output': []}
        connection = Mock()
        connection.getresponse.return_value.status = 200
        connection.getresponse.return_value.read.return_value = json.dumps(receipt).encode()
        reserve, settle = Mock(return_value='lease'), Mock()
        transport = PrivateResponsesTransport('test-key', reserve=reserve, settle=settle)
        with patch('voice_ai.http.client.HTTPSConnection', return_value=connection) as factory:
            self.assertEqual(transport(request), receipt)
        reserve.assert_called_once_with()
        factory.assert_called_once_with('api.openai.com', timeout=10)
        connection.request.assert_called_once()
        method, path = connection.request.call_args.args
        self.assertEqual((method, path), ('POST', '/v1/responses'))
        self.assertEqual(json.loads(connection.request.call_args.kwargs['body']), request)
        settle.assert_called_once_with('lease', {'response_id': 'resp-fixture', 'usage': receipt['usage']})
        connection.close.assert_called_once_with()

        # A recovery review uses the same lease and usage path, not a second
        # unaccounted Responses client.
        from voice_ai import private_audio_review_request
        review = private_audio_review_request('gpt-6-luna', 2, 1, 'a' * 64, '明日返事', '明日お返事します', [])
        connection = Mock()
        connection.getresponse.return_value.status = 200
        connection.getresponse.return_value.read.return_value = json.dumps(receipt).encode()
        review_reserve, review_settle = Mock(return_value='review-lease'), Mock()
        client = PrivateResponsesTransport('test-key', reserve=review_reserve, settle=review_settle)
        with patch('voice_ai.http.client.HTTPSConnection', return_value=connection):
            self.assertEqual(client(review), receipt)
        review_reserve.assert_called_once_with()
        review_settle.assert_called_once_with('review-lease', {'response_id': 'resp-fixture', 'usage': receipt['usage']})

        # Both request forms are bounded on the complete encoded wire body,
        # before a lease or HTTPS connection, including non-ASCII content.
        for original in (request, review):
            oversized = {**original, 'extra': '私' * 23000}
            reserve, settle = Mock(), Mock()
            client = PrivateResponsesTransport('test-key', reserve=reserve, settle=settle)
            with patch('voice_ai.http.client.HTTPSConnection') as factory, self.assertRaisesRegex(ValueError, 'too large'):
                client(oversized)
            reserve.assert_not_called(); settle.assert_not_called(); factory.assert_not_called()

        # An unadmitted request must not even construct a network connection.
        denied = PrivateResponsesTransport('test-key', reserve=Mock(side_effect=ValueError('denied')),
                                           settle=Mock())
        with patch('voice_ai.http.client.HTTPSConnection') as factory, self.assertRaises(ValueError):
            denied(request)
        factory.assert_not_called()

        # A timeout, HTTP failure, missing usage or unrecordable result remains
        # unknown and is never retried or reported as a free/cancelled call.
        for outcome in ('timeout', 'redirect', 'missing-usage', 'settle-fails'):
            with self.subTest(outcome=outcome):
                conn = Mock()
                conn.getresponse.return_value.status = 302 if outcome == 'redirect' else 200
                data = {'id': 'resp-fixture'} if outcome == 'missing-usage' else receipt
                conn.getresponse.return_value.read.return_value = json.dumps(data).encode()
                if outcome == 'timeout':
                    conn.request.side_effect = TimeoutError('private fixture test-key')
                finish = Mock(side_effect=OSError('private fixture') if outcome == 'settle-fails' else None)
                client = PrivateResponsesTransport('test-key', reserve=Mock(return_value='lease'), settle=finish)
                with patch('voice_ai.http.client.HTTPSConnection', return_value=conn) as factory:
                    with self.assertRaises(RuntimeError) as raised:
                        client(request)
                self.assertNotIn('private fixture', str(raised.exception))
                self.assertNotIn('test-key', str(raised.exception))
                self.assertEqual(factory.call_count, 1)
                finish.assert_called_once()
                if outcome != 'settle-fails':
                    self.assertEqual(finish.call_args.args, ('lease', None))
                conn.close.assert_called_once_with()

    def test_private_proxy_application_response_is_separate_and_revision_bound(self):
        from voice_ai import private_proxy_request, private_proxy_result
        private = "理由は架空の私的事情なので言わないで"
        request = private_proxy_request("gpt-6-luna", 7, private,
            [{"speaker": "caller", "text": "いつ返事できますか", "received_after_gate": False},
             {"speaker": "assistant", "text": "後で確認します", "received_after_gate": True}])
        payload = json.loads(request["input"][0]["content"])
        self.assertEqual(payload["instruction"], private)
        self.assertEqual(payload["conversation"], [{"speaker": "caller", "text": "いつ返事できますか"}])
        self.assertFalse(request["store"])
        self.assertEqual(request["max_output_tokens"], 1024)
        self.assertEqual(request["tools"][0]["name"], "apply_private_proxy")
        proposal = {"revision": 7, "action": "say", "speech": "明日お返事します。"}
        response = {"status": "completed", "output": [{"type": "message", "content": private},
            {"type": "function_call", "name": "apply_private_proxy", "arguments": json.dumps(proposal)}]}
        self.assertEqual(private_proxy_result(response, 7), proposal)
        for bad in ({**response, "status": "incomplete"}, {**response, "output": response["output"] * 2},
                    {**response, "output": [{"type": "message", "content": private}]},
                    {**response, "output": [{"type": "function_call", "name": "apply_private_proxy",
                                              "arguments": '{"revision":true,"action":"say","speech":"x"}'}]}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                private_proxy_result(bad, 7)
        with self.assertRaises(ValueError):
            private_proxy_result(response, 8)

        t = MemoryTransport([{"type": "session.started", "session": {"id": "fixture"}}])
        ai = OpenAILiveAdapter(t)
        ai.start(model="gpt-live-1", voice="harema", backend_model="gpt-6-luna", private_proxy_enabled=True)
        self.assertEqual(ai.receive().kind, "started")
        backend = t.sent[0]["session"]["delegation"]["responses"]
        self.assertEqual(backend["max_output_tokens"], 1024)
        self.assertEqual([tool["name"] for tool in backend["tools"]], ["record_reception_update"])
        ai.private_proxy_proposal = Mock(side_effect=AssertionError("managed output must not reach private callback"))
        def emit(event):
            t.events.append(event)
            ai.receive()
        def response(event):
            emit({"type": "response.event", "delegation_id": "private-d", "event": event})
        emit({"type": "session.delegation.created", "delegation": {"id": "private-d", "target": "responses"}})
        response({"type": "response.created", "response": {"id": "private-r"}})
        response({"type": "response.output_item.done", "item": {"type": "function_call", "call_id": "unexpected",
                  "name": "apply_private_proxy", "arguments": json.dumps(proposal, ensure_ascii=False)}})
        outputs = [json.loads(e["item"]["output"]) for e in t.sent if e["type"] == "response.item.create"]
        self.assertEqual(outputs, [{"status": "rejected", "reason": "unknown function"}])
        ai.private_proxy_proposal.assert_not_called()
        self.assertNotIn(private, json.dumps(t.sent, ensure_ascii=False))

        # The ordinary Responses session neither advertises nor accepts the
        # experimental tool merely because a later callback is installed.
        ordinary = OpenAILiveAdapter(MemoryTransport([{"type": "session.started", "session": {"id": "ordinary"}}]))
        ordinary.start(backend_model="gpt-6-luna"); ordinary.receive()
        self.assertEqual([tool["name"] for tool in ordinary.transport.sent[0]["session"]["delegation"]["responses"]["tools"]],
                         ["record_reception_update"])
        ordinary.private_proxy_proposal = Mock(side_effect=AssertionError("must not run"))
        for event in (
            {"type": "session.delegation.created", "delegation": {"id": "d", "target": "responses"}},
            {"type": "response.event", "delegation_id": "d", "event": {"type": "response.created", "response": {"id": "r"}}},
            {"type": "response.event", "delegation_id": "d", "event": {"type": "response.output_item.done", "item": {
                "type": "function_call", "call_id": "c", "name": "apply_private_proxy", "arguments": '{"revision":0,"action":"hold","speech":""}'}}},
        ):
            ordinary.transport.events.append(event); ordinary.receive()
        ordinary.private_proxy_proposal.assert_not_called()
        output = json.loads(ordinary.transport.sent[-1]["item"]["output"])
        self.assertEqual(output, {"status": "rejected", "reason": "unknown function"})

    def test_private_proxy_unconfirmed_dispatch_reholds_or_stops_call(self):
        from types import SimpleNamespace
        import incoming_trial as trial
        for failure, hold_reply in ((TypeError("local transport"), "proxy:uncertain:8"),
                                    (TimeoutError("release reply"), "error:frozen")):
            with self.subTest(failure=type(failure).__name__):
                adapter = OpenAILiveAdapter(MemoryTransport([]))
                adapter.state = "active"
                peer = SimpleNamespace(ai=adapter, active=True)
                console = trial.IncomingConsole.__new__(trial.IncomingConsole)
                console.lock = threading.RLock()
                console.cancel = threading.Event()
                console.call_record_id = "12345678-1234-1234-1234-123456789abc"
                console.generation = 3
                console.reception_audit_enabled = False
                console.endpoint = {"owner": "ai"}
                console.state = "mock-ai"
                console.proxy_busy = True
                console.call = {"ai": peer, "control_port": 1}
                commands = []
                def control(_port, command):
                    verb = command.split()[0]
                    commands.append(verb)
                    if verb == "RINIT": return "reception:ready"
                    if verb == "RPROXYAPPLY": return "proxy:ready"
                    if verb == "RPROXYDISPATCH": return "proxy:dispatching"
                    if verb == "RPROXYRELEASE": raise failure
                    if verb == "RPROXYHOLD": return hold_reply
                    raise AssertionError(verb)
                with patch.object(trial.lab, "send_control", side_effect=control):
                    console.setup_reception(peer, 1)
                    adapter.send = Mock(side_effect=failure if isinstance(failure, TypeError) else None)
                    result = adapter.private_proxy_proposal({"revision": 7, "action": "say", "speech": "fixture"})
                self.assertEqual(result, {"status": "rejected", "reason": "delivery unconfirmed"})
                self.assertIn("RPROXYHOLD", commands)
                self.assertEqual(console.cancel.is_set(), hold_reply != "proxy:uncertain:8")

    def test_private_proxy_capability_is_not_enabled_by_paid_connector_label(self):
        import incoming_trial as trial
        with patch.object(trial.app.Console, "__init__", return_value=None):
            paid = trial.IncomingConsole(Path('.'), adapter_factory=lambda: None, connector_kind="authorized-live-request",
                                         backend_model="gpt-6-luna", history_store=object())
            fixture = trial.IncomingConsole(Path('.'), adapter_factory=lambda: None, connector_kind="injected-test",
                                            backend_model="gpt-6-luna", history_store=object())
        self.assertFalse(paid._private_proxy_enabled)
        self.assertTrue(fixture._private_proxy_enabled)

    def test_private_proxy_interpretation_failure_is_not_a_live_message(self):
        import incoming_trial as trial
        console = trial.IncomingConsole.__new__(trial.IncomingConsole)
        console.lock = threading.RLock()
        console.proxy_slots = threading.BoundedSemaphore(4)
        self.assertTrue(console.proxy_slots.acquire(blocking=False))
        console.reception_identity = "call 1 segment"
        console.call = {"control_port": 1}
        adapter = OpenAILiveAdapter(MemoryTransport([]))
        adapter._private_response_create = Mock(side_effect=RuntimeError("private fixture"))
        with patch.object(trial.lab, "send_control", return_value="proxy:failed") as control:
            console._private_proxy_interpret(adapter, console.call, console.reception_identity, 5,
                                             {"input": "private fixture"})
        control.assert_called_once_with(1, "RPROXYFAIL call 1 segment 5")
        self.assertEqual(adapter.transport.sent, [])
        self.assertTrue(console.proxy_slots.acquire(blocking=False))
        console.proxy_slots.release()

    def test_live_greeting_starts_once_and_silent_input_is_not_gated(self):
        from voice_ai import LIVE_GREETING
        t = MemoryTransport([{"type": "session.started", "session": {"id": "fixture"}},
                             {"type": "session.commentary.appended", "client_event_id": "ignored"},
                             {"type": "session.output_audio.delta", "delta": base64.b64encode(b'\x80\x00').decode()},
                             {"type": "session.output_audio.delta", "delta": base64.b64encode(bytes([0xff]) * 65000).decode()},
                             {"type": "session.started", "session": {"id": "duplicate"}}])
        ai = OpenAILiveAdapter(t)
        ai.enable_short_output_capture()
        ai.start(model="gpt-live-1", voice="harema", backend_model="fixture", live_greeting=True)
        session = t.sent[0]["session"]
        self.assertEqual(session["input"], [{"type": "message", "role": "developer",
                                             "content": [{"type": "input_text", "text": LIVE_GREETING}]}])
        self.assertNotIn("固定挨拶", session["instructions"])
        self.assertFalse(ai.append_audio(bytes(320)))
        self.assertEqual([e["type"] for e in t.sent], ["session.start"])
        self.assertEqual(ai.receive().kind, "started")
        commentary = t.sent[1]
        self.assertEqual((commentary["type"], commentary["content"], commentary["delegation_id"]),
                         ("session.commentary.append", LIVE_GREETING, None))
        self.assertTrue(commentary["event_id"])
        self.assertTrue(ai.append_audio(bytes(320)))
        self.assertEqual(base64.b64decode(t.sent[-1]["audio"]), bytes([0xff]) * 160)
        self.assertNotEqual(ai.receive().kind, "audio")  # acknowledgement is not playback
        self.assertEqual(ai.receive().audio, struct.pack("<hh", 32124, -32124))
        self.assertEqual(ai.short_output_capture(), (b'\x80\x00', struct.pack("<hh", 32124, -32124)))
        ai.receive()
        self.assertEqual(tuple(map(len, ai.short_output_capture())), (64000, 128000))
        self.assertEqual(ai.receive().kind, "control")  # a duplicate start is recorded, not a new greeting
        self.assertEqual(ai.live_errors[-1]["branch"], "unexpected_session_started")
        self.assertEqual(sum(e["type"] == "session.commentary.append" for e in t.sent), 1)
        other = OpenAILiveAdapter(MemoryTransport([{"type": "session.started", "session": {"id": "other"}}]))
        other.start(live_greeting=True); other.receive()
        self.assertNotEqual(commentary["event_id"], other.transport.sent[1]["event_id"])
        ai.stop_audio()
        self.assertFalse(ai.append_audio(bytes(320)))
        # ITU G.711 reference code words, independent of our encoder.
        self.assertEqual(struct.unpack("<hhhh", decode_ulaw(bytes([0xff, 0x7f, 0x80, 0x00]))),
                         (0, 0, 32124, -32124))

    def test_delegation_policy_is_responses_only_and_keeps_backend_guards(self):
        from voice_ai import RECEPTION_INSTRUCTIONS
        client = OpenAILiveAdapter(MemoryTransport([]))
        client.start()
        client_session = client.transport.sent[0]["session"]
        conversation = ("落ち着いて自然に応対し、相手が話しているときや割り込んだときは遮らず聞き役に戻る。"
                        "質問は原則一度に一つ、不明な部分だけ聞き返す。" + REPLY_STYLE)
        self.assertEqual(client_session["instructions"], "日本語で短く電話受付をする。" + conversation + RECEPTION_INSTRUCTIONS)
        self.assertEqual(client_session["delegation"], {"type": "client"})
        ai = OpenAILiveAdapter(MemoryTransport([]))
        ai.start(backend_model="backend-fixture")
        session = ai.transport.sent[0]["session"]
        self.assertIn(conversation + RECEPTION_INSTRUCTIONS, session["instructions"])
        self.assertNotIn("Backchannel policy:", session["instructions"])
        for text in ("Backend tools:", "Generate <|SpawnThinking|> when:", "Do not generate <|SpawnThinking|> when:",
                     "まとまった新情報、訂正、明示確認または辞退", "挨拶、単なる相槌、AIの復唱、不足項目を尋ねるだけ",
                     "結果を得る前に受付完了を断言しない"):
            self.assertIn(text, session["instructions"])
        backend = session["delegation"]["responses"]
        tool = backend["tools"][0]
        self.assertIn("question", tool["parameters"]["required"])
        evidence_description = tool["parameters"]["properties"]["evidence"]["description"]
        for text in ("文字どおり引用", "context.transcript", "caller原文", "範囲外や欠落を推測しない"):
            self.assertIn(text, evidence_description)
        self.assertIn("古い断片は連続するcaller断片だけ", evidence_description)
        self.assertIn("valueは原文の抜き出し", backend["instructions"])
        self.assertIn("evidenceは発信者の原文を文字どおり引用", backend["instructions"])
        self.assertIn("AI候補・発信者未確認", evidence_description)
        self.assertIn("AI候補・発信者未確認", backend["instructions"])
        self.assertIn("AI確認質問", tool["parameters"]["properties"]["question"]["description"])
        self.assertNotIn(conversation, backend["instructions"])
        self.assertEqual(backend["max_output_tokens"], 1024)
        for text in ("発信者の実際の根拠", "根拠なしでは提案しない", "返却されたrevisionと状態", "結果前に受付完了を断言しない"):
            self.assertIn(text, backend["instructions"])
        self.assertEqual((backend["tool_choice"], backend["parallel_tool_calls"]), ("auto", False))
        self.assertEqual([event["type"] for event in ai.transport.sent], ["session.start"])

        # The actual paid mode uses Live's greeting, not the fixed-WAV mode.
        live = OpenAILiveAdapter(MemoryTransport([]))
        live.start(backend_model="gpt-6-luna", live_greeting=True)
        paid = live.transport.sent[0]["session"]
        self.assertIn(conversation, paid["instructions"])
        for instructions in (paid["instructions"], paid["delegation"]["responses"]["instructions"]):
            self.assertNotIn("Backchannel policy:", instructions)
            self.assertIn("同じ質問の反復は避ける", instructions)
            self.assertIn("確認できなければ未確認のまま", instructions)
            self.assertIn("実際の発信番号が渡されていない場合", instructions)
            self.assertIn("まず氏名と用件を優先", instructions)
            self.assertIn("まだ話されていないことだけ", instructions)
            self.assertIn("折り返しが必要なら氏名と用件の後で番号を一度だけ", instructions)
            self.assertIn("未取得や辞退でも繰り返さない", instructions)
            self.assertIn("取次・通知・発信・外部操作を行えると約束しない", instructions)
            for text in ("未確認の項目だけをまとめて一度短く確認", "辞退済みの項目を再び復唱・確認しない",
                         "訂正や追加があれば変更部分だけを確認", "相手の話を最後まで聞く",
                         "受付更新と保存を待つ間", "アプリが締めを依頼するので、先に締めを重ねない"):
                self.assertIn(text, instructions)
        self.assertEqual(paid["delegation"]["responses"]["max_output_tokens"], 1024)
        self.assertIn("input", paid)

        pc = OpenAILiveAdapter(MemoryTransport([]))
        pc.pc_fixed_reception = True
        pc.start(model="gpt-live-1", voice="harema", backend_model="gpt-6-luna", live_greeting=True)
        self.assertEqual([event["type"] for event in pc.transport.sent], ["session.start"])
        normal = pc.transport.sent[0]["session"]
        for session in (paid, normal):
            for text in ("伝言を預かる依頼として受ける", "不明な部分だけを尋ねる", "伝達・通知・折り返しは保証しない"):
                self.assertIn(text, session["instructions"])
        self.assertEqual((normal["model"], normal["audio"]["output"]["voice"],
                          normal["delegation"]["responses"]["model"]), ("gpt-live-1", "harema", "gpt-6-luna"))
        for text in ("Backchannel policy:", "自然な短い間や相手の発話中", "短い重なりは許す",
                     "相手に話す順番を残し", "相づちは同意や受付完了を意味せず",
                     "それだけで受付更新や終話をしない",
                     "Interruption policy: 本応答中に相手が割り込んだら、すぐに話すのを止め"):
            self.assertIn(text, normal["instructions"])
        self.assertNotIn(conversation, normal["instructions"])
        for instructions in (normal["instructions"], normal["delegation"]["responses"]["instructions"]):
            self.assertIn("氏名と用件を受けただけでは番号を尋ねず", instructions)
            self.assertIn("受取先や第三者の名前を発信者名にしない", instructions)
            self.assertIn("締めはアプリの固定音声", instructions)
            self.assertNotIn("折り返しが必要なら氏名と用件の後で番号を一度だけ", instructions)
            for text in ("今は取り次げない", "受付全体の辞退", "明確な辞退は追問しない",
                         "本人が折り返しを希望し、番号が取得されておらず", "残せる連絡先を一度だけ尋ねる",
                         "既に伝えられた連絡先は尋ね直さず", "辞退や未提示の後も追問しない", "取得と利用への同意は別",
                         "番号なしでも終えられる", "訂正や追加", "reviewは受付情報の整理"):
                self.assertIn(text, instructions)
        pc_backend = normal["delegation"]["responses"]
        self.assertNotIn("Backchannel policy:", pc_backend["instructions"])
        self.assertIn("未回答の依頼や話の続きがなく", pc_backend["instructions"])
        operation = pc_backend["tools"][0]["parameters"]["properties"]["operation"]
        self.assertIn("reviewだけでは締めない", operation["description"])
        self.assertIn("finish", operation["enum"])
        self.assertNotIn("finish", tool["parameters"]["properties"]["operation"]["enum"])

    def test_responses_async_validation_failure_after_started_is_not_success(self):
        t = MemoryTransport([{"type": "session.started", "session": {"id": "fixture"}},
                             {"type": "error", "error": {"code": "responses_validation_failed"}}])
        ai = OpenAILiveAdapter(t)
        ai.start(backend_model="gpt-6-luna")
        self.assertEqual(ai.receive().kind, "started")
        # Nonfatal by the guide: recorded, the session goes on (not a success either).
        self.assertEqual(ai.receive().kind, "control")
        self.assertEqual(ai.live_errors[-1]["code"], "responses_validation_failed")
        # The actual media consumer must gate the route, not just surface the
        # error from a direct adapter call after session.started.
        import time
        from poc_server import LiveMediaPeer
        transport = MemoryTransport([{"type": "session.started", "session": {"id": "fixture"}},
                                     {"type": "error", "error": {"code": "responses_validation_failed"}}])
        peer = LiveMediaPeer(transport_factory=lambda: transport, backend_model="gpt-6-luna")
        try:
            deadline = time.monotonic() + 3
            while not peer.ai.live_errors and time.monotonic() < deadline:
                time.sleep(.01)
            self.assertTrue(peer.active)
            self.assertTrue(peer.ai.audio_enabled)
            self.assertIsNone(peer.first_route_fault)
            self.assertEqual((peer.ai.live_errors[0]['branch'], peer.ai.live_errors[0]['code']),
                             ('server_error', 'responses_validation_failed'))
        finally:
            peer.close()

    def test_receive_fault_branches_are_safe_and_unknown_callback_stays_unknown(self):
        import media_diagnostics as md
        private = 'synthetic-private-provider-payload'
        started = {"type": "session.started", "session": {"id": "fixture"}}
        cases = [
            ('known-server', {'type': 'error', 'error': {'code': 'responses_validation_failed', 'message': private}},
             'server_error', 'responses_validation_failed', 'active'),
            ('unknown-server', {'type': 'error', 'error': {'code': private, 'message': private}},
             'server_error', 'other', 'active'),
            ('non-string-code', {'type': 'error', 'error': {'code': [private]}},
             'server_error', 'other', 'active'),
            ('missing-code', {'type': 'error', 'error': {'message': private}},
             'server_error', 'missing', 'active'),
            ('null-code', {'type': 'error', 'error': {'code': None}},
             'server_error', 'missing', 'active'),
            ('legacy-label-not-a-code', {'type': 'error', 'error': {'code': 'unknown'}},
             'server_error', 'other', 'active'),
            ('documented-continuation', {'type': 'error', 'error': {'code': 'function_call_outputs_required'}},
             'server_error', 'function_call_outputs_required', 'active'),
            ('duplicate-started', started, 'unexpected_session_started', 'not_applicable', 'active'),
            ('callback', {'type': 'session.input_transcript.delta', 'delta': 'fixture', 'start_ms': 0, 'end_ms': 1},
             'unknown', 'not_applicable', 'active'),
            ('early-audio', {'type': 'session.output_audio.delta', 'delta': ''},
             'audio_before_started', 'not_applicable', 'starting'),
            ('early-delegation', {'type': 'session.delegation.created'},
             'delegation_before_started', 'not_applicable', 'starting'),
            ('early-response', {'type': 'response.event'}, 'response_before_started', 'not_applicable', 'starting'),
            ('unknown-startup-event', {'type': private}, 'unexpected_startup_event', 'not_applicable', 'starting'),
        ]
        for name, event, branch, code, state in cases:
            with self.subTest(case=name):
                if branch == 'server_error':
                    # Only an unusable account or key still stops the reception;
                    # its classification is what is checked here.
                    event = {**event, 'error': {**event['error'], 'type': 'authentication_error'}}
                t = MemoryTransport(([started] if state == 'active' else []) + [event])
                ai = OpenAILiveAdapter(t); ai.start(backend_model='fixture')
                if state == 'active': ai.receive()
                if name == 'callback':
                    def fail(_seq, _text): raise RuntimeError(private)
                    ai.reception_fragment = fail
                if name in ('callback', 'duplicate-started'):
                    # During a call the event is skipped and recorded; the call goes on.
                    self.assertEqual(ai.receive().kind, 'control')
                    self.assertEqual((ai.live_errors[-1]['branch'], ai.live_errors[-1]['client_command']),
                                     (branch, 'unknown'))
                    self.assertTrue(md.valid_live_errors(ai.live_errors))
                    self.assertNotIn(private, json.dumps(ai.live_errors))
                    continue
                with self.assertRaises(RuntimeError) as caught: ai.receive()
                error = caught.exception
                self.assertIs(type(error), RuntimeError)
                detail = error._denwamate_receive_diagnostic
                expected = {'branch': branch, 'server_code': code,
                    'client_command': 'unknown' if branch == 'server_error' else 'not_applicable', 'state': state,
                    'delegation_mode': 'responses', 'audio_enabled': state == 'active',
                    'audio_gated': False, 'pending_count': 0}
                if branch == 'server_error':
                    expected['client_reference'] = 'missing'
                    # The error's own type/code when token-shaped; the provider's
                    # message only as redacted ASCII (here an ID-like token).
                    redacted = '[id]' if name in ('known-server', 'unknown-server', 'missing-code') else None
                    code_kept = {'known-server': 'responses_validation_failed', 'legacy-label-not-a-code': 'unknown',
                                 'documented-continuation': 'function_call_outputs_required'}.get(name)
                    expected['server_error'] = {'type': 'authentication_error', 'code': code_kept, 'message': redacted}
                self.assertEqual(detail, expected)
                fault = md.fault('live-peer', 'live-receive', error)
                self.assertEqual(fault['error_class'], 'RuntimeError')
                self.assertEqual(fault['live_receive'], detail)
                self.assertNotIn(private, json.dumps(fault))
                if name != 'callback': self.assertNotIn(private, str(error))

        # A RuntimeError from a receive callback has the same native type, but
        # is not a provider rejection and its text must not reach peer status.
        import time
        from poc_server import LiveMediaPeer
        t = MemoryTransport([started])
        peer = LiveMediaPeer(transport_factory=lambda: t, backend_model='fixture')
        try:
            def fail(_seq, _text): raise RuntimeError(private)
            peer.ai.reception_fragment = fail
            t.events.append({'type': 'session.input_transcript.delta', 'delta': 'fixture',
                             'start_ms': 0, 'end_ms': 1})
            deadline = time.monotonic() + 3
            while not peer.ai.live_errors and time.monotonic() < deadline: time.sleep(.01)
            # The failed callback loses that event only; the route stays up.
            self.assertTrue(peer.active)
            self.assertTrue(peer.ai.audio_enabled)
            self.assertIsNone(peer.first_route_fault)
            self.assertEqual(peer.ai.live_errors[0]['branch'], 'unknown')
            self.assertNotIn(private, json.dumps(peer.ai.live_errors))
        finally:
            peer.close()

    def test_live_error_message_keeps_only_redacted_ascii(self):
        from voice_ai import safe_server_error
        self.assertEqual(safe_server_error({'type': 'invalid_request_error', 'code': 'conversation_already_has_active_response',
                                            'message': 'Conversation already has an active response'}),
                         {'type': 'invalid_request_error', 'code': 'conversation_already_has_active_response',
                          'message': 'Conversation already has an active response'})
        # Quoted values, provider IDs and numbers are replaced; non-ASCII text
        # (caller speech, names) is never kept, nor are non-token codes.
        self.assertEqual(safe_server_error({'code': 'x', 'message': "Item 'item_9tA2bF3h7K9m2P5q' for call_abc123def not found, value \"田中\""})['message'],
                         'Item [value] for [id] not found, value [value]')
        self.assertIsNone(safe_server_error({'message': '田中さんの番号 090-1234-5678'})['message'])
        self.assertEqual(safe_server_error({'type': 'Bad Type', 'code': 'x' * 65, 'message': 'a' * 1001}),
                         {'type': None, 'code': None, 'message': None})
        self.assertEqual(len(safe_server_error({'message': 'word ' * 100})['message']), 200)
        self.assertEqual(safe_server_error('not a dict'), {'type': None, 'code': None, 'message': None})

    def test_rejected_continuation_while_backend_responds_keeps_the_call(self):
        """12/07 14:55: a continuation's rejection ended an answered call (media-fault)."""
        import time
        import media_diagnostics as md
        from poc_server import LiveMediaPeer
        started = {'type': 'session.started', 'session': {'id': 'fixture'}}
        args = json.dumps({'field': 'callback', 'operation': 'set', 'value': '折り返し希望', 'revision': 0,
                           'evidence': '折り返し連絡ください'})

        class Backend(MemoryTransport):
            """A Live peer whose backend is still responding to the last continuation."""
            def send(self, message):
                super().send(message)
                event = json.loads(message)
                if event['type'] == 'response.create':
                    self.events.append({'type': 'error', 'event_id': 'event_rejected', 'error': {
                        'type': 'invalid_request_error', 'code': 'conversation_already_has_active_response',
                        'message': 'Conversation already has an active response', 'client_event_id': event['event_id']}})
                    self.events.append({'type': 'session.output_transcript.delta', 'delta': 'はい。', 'start_ms': 77000,
                                        'end_ms': 77200})

        events = [started, {'type': 'session.delegation.created', 'delegation': {'id': 'd', 'target': 'responses'}},
                  {'type': 'response.event', 'delegation_id': 'd',
                   'event': {'type': 'response.created', 'response': {'id': 'r'}}},
                  {'type': 'response.event', 'delegation_id': 'd',
                   'event': {'type': 'response.output_item.done', 'item': {
                       'type': 'function_call', 'call_id': 'callback', 'name': 'record_reception_update',
                       'arguments': args}}},
                  {'type': 'response.event', 'delegation_id': 'd',
                   'event': {'type': 'response.completed', 'response': {'id': 'r'}}}]
        t = Backend(events)
        peer = LiveMediaPeer(transport_factory=lambda: t, backend_model='fixture')
        try:
            peer.ai.reception_proposal = lambda *_: {'status': 'applied'}
            deadline = time.monotonic() + 3
            while not getattr(peer.ai, 'live_errors', None) and peer.active and time.monotonic() < deadline:
                time.sleep(.01)
            while (peer.active and not any(p['text'] == 'はい。' for p in peer.ai.transcript_snapshot()) and
                   time.monotonic() < deadline):
                time.sleep(.01)
            # The reception keeps the call and the AI, and records what Live said.
            self.assertTrue(peer.active, peer.route_error)
            self.assertIsNone(peer.first_route_fault)
            self.assertTrue(peer.ai.audio_enabled)
            self.assertEqual([{k: e[k] for k in ('client_command', 'type', 'code', 'message')} for e in peer.ai.live_errors],
                             [{'client_command': 'response.create', 'type': 'invalid_request_error',
                               'code': 'conversation_already_has_active_response',
                               'message': 'Conversation already has an active response'}])
            self.assertTrue(md.valid_live_errors(peer.ai.live_errors))
            self.assertTrue(any(p['text'] == 'はい。' for p in peer.ai.transcript_snapshot()))
            self.assertEqual(sum(e['type'] == 'response.create' for e in t.sent), 1)
        finally:
            peer.close()

        # An account-level rejection of the same continuation still stops the
        # reception (the call itself is never hung up by an AI error).
        class Fatal(Backend):
            def send(self, message):
                MemoryTransport.send(self, message)
                event = json.loads(message)
                if event['type'] == 'response.create':
                    self.events.append({'type': 'error', 'error': {'type': 'invalid_request_error',
                        'code': 'insufficient_quota', 'message': 'You exceeded your current quota.',
                        'client_event_id': event['event_id']}})
        t = Fatal(events)
        peer = LiveMediaPeer(transport_factory=lambda: t, backend_model='fixture')
        try:
            peer.ai.reception_proposal = lambda *_: {'status': 'applied'}
            deadline = time.monotonic() + 3
            while peer.active and time.monotonic() < deadline:
                time.sleep(.01)
            self.assertFalse(peer.active)
            fault = peer.first_route_fault['live_receive']
            self.assertEqual((fault['branch'], fault['server_code'], fault['client_command']),
                             ('server_error', 'other', 'response.create'))
            self.assertEqual(fault['server_error'], {'type': 'invalid_request_error', 'code': 'insufficient_quota',
                                                     'message': 'You exceeded your current quota.'})
        finally:
            peer.close()

    # ---- v0.2.17: no Live error, failed step or lost connection ends an answered call ----

    @staticmethod
    def _wait(condition, seconds=3):
        import time
        deadline = time.monotonic() + seconds
        while not condition() and time.monotonic() < deadline:
            time.sleep(.01)
        return condition()

    def test_handoff_incomplete_while_caller_speaks_keeps_the_call(self):
        """12/07 15:41: the caller spoke while a backend response was running; Live sent an
        uncorrelated invalid_request_error "Responses handoff incomplete." and the call ended."""
        from poc_server import LiveMediaPeer
        args = json.dumps({'field': 'purpose', 'operation': 'confirm', 'value': '伝言', 'revision': 1,
                           'evidence': 'はい'}, ensure_ascii=False)
        def nested(event):
            return {'type': 'response.event', 'delegation_id': 'd', 'event': event}
        t = MemoryTransport([{'type': 'session.started', 'session': {'id': 'fixture'}},
            {'type': 'session.delegation.created', 'delegation': {'id': 'd', 'target': 'responses'}},
            nested({'type': 'response.created', 'response': {'id': 'r'}}),
            {'type': 'session.output_transcript.delta', 'delta': 'ほかにお伝えすることはありますか', 'start_ms': 99800,
             'end_ms': 100000},
            # The backend is still responding when the caller starts a new turn.
            {'type': 'session.input_transcript.delta', 'delta': 'いえ、大', 'start_ms': 108200, 'end_ms': 108400},
            {'type': 'error', 'event_id': 'event_handoff', 'error': {'type': 'invalid_request_error',
                'code': 'invalid_request_error', 'message': 'Responses handoff incomplete.'}},
            {'type': 'session.input_transcript.delta', 'delta': '丈夫です', 'start_ms': 108400, 'end_ms': 108600},
            # The running response still finishes; its call is answered and continued.
            nested({'type': 'response.output_item.done', 'item': {'type': 'function_call', 'call_id': 'confirm',
                    'name': 'propose_reception_update', 'arguments': args}}),
            nested({'type': 'response.completed', 'response': {'id': 'r'}})])
        peer = LiveMediaPeer(transport_factory=lambda: t, backend_model='fixture')
        try:
            peer.ai.reception_proposal = lambda *_: {'status': 'applied'}
            self.assertTrue(self._wait(lambda: any(e['type'] == 'response.create' for e in t.sent)))
            self.assertTrue(peer.active, peer.route_error)
            self.assertIsNone(peer.first_route_fault)
            recorded = peer.ai.live_errors[0]
            self.assertEqual((recorded['branch'], recorded['client_command'], recorded['type'], recorded['code'],
                              recorded['message']),
                             ('server_error', 'unknown', 'invalid_request_error', 'invalid_request_error',
                              'Responses handoff incomplete.'))
            self.assertEqual([p['text'] for p in peer.ai.transcript_snapshot() if p['speaker'] == 'caller'],
                             ['いえ、大', '丈夫です'])
            self.assertEqual([e['item']['call_id'] for e in t.sent if e['type'] == 'response.item.create'], ['confirm'])
        finally:
            peer.close()

    def test_each_live_error_kind_continues_reconnects_or_stops(self):
        from poc_server import LiveMediaPeer
        started = {'type': 'session.started', 'session': {'id': 'fixture'}}
        cases = [('invalid_request_error', 'invalid_request_error', 'continue'),
                 ('server_error', 'server_error', 'continue'),
                 ('rate_limit_error', 'rate_limit_exceeded', 'continue'),
                 ('invalid_request_error', 'conversation_already_has_active_response', 'continue'),
                 ('invalid_request_error', 'function_call_outputs_required', 'continue'),
                 (None, None, 'continue'),
                 ('authentication_error', None, 'stop'),
                 ('permission_error', 'model_not_found', 'stop'),
                 ('invalid_request_error', 'insufficient_quota', 'stop'),
                 ('invalid_request_error', 'invalid_api_key', 'stop'),
                 ('invalid_request_error', 'session_expired', 'reconnect'),
                 ('invalid_request_error', 'session_closed', 'reconnect')]
        for kind, code, outcome in cases:
            with self.subTest(type=kind, code=code):
                error = {k: v for k, v in (('type', kind), ('code', code)) if v is not None}
                t = MemoryTransport([started, {'type': 'error', 'error': {**error, 'message': 'Synthetic failure.'}}])
                replacement = MemoryTransport([started])
                peer = LiveMediaPeer(transport_factory=lambda: t, backend_model='fixture',
                                     reconnect_factory=lambda: OpenAILiveAdapter(replacement))
                try:
                    if outcome == 'continue':
                        self.assertTrue(self._wait(lambda: peer.ai.live_errors))
                        self.assertTrue(peer.active)
                        self.assertIsNone(peer.live_recovery)
                        self.assertEqual(peer.ai.live_errors[0]['code'], code)
                    elif outcome == 'stop':
                        self.assertTrue(self._wait(lambda: not peer.active))
                        self.assertIsNone(peer.live_recovery)  # the same key would fail again
                        self.assertEqual(peer.first_route_fault['live_receive']['server_error']['type'], kind)
                    else:
                        self.assertTrue(self._wait(lambda: peer.live_recovery is not None))
                        self.assertTrue(peer.active)
                        self.assertEqual(peer.live_recovery['result'], 'reconnected')
                        self.assertIs(peer.ai.transport, replacement)
                finally:
                    peer.close()
        # Without a way to reconnect, an ended session stops the reception as before.
        t = MemoryTransport([started, {'type': 'error', 'error': {'code': 'session_expired'}}])
        peer = LiveMediaPeer(transport_factory=lambda: t, backend_model='fixture')
        try:
            self.assertTrue(self._wait(lambda: not peer.active))
            self.assertEqual(peer.first_route_fault['live_receive']['server_error']['code'], 'session_expired')
        finally:
            peer.close()

    def test_lost_connection_reconnects_once_with_the_conversation(self):
        import media_diagnostics as md
        from poc_server import LiveMediaPeer
        from websockets.exceptions import ConnectionClosedError
        started = {'type': 'session.started', 'session': {'id': 'first'}}

        class Dropping(MemoryTransport):
            """Live connection that is lost once its scripted events are read."""
            def __init__(self, events):
                super().__init__(events)
                self.dropped = threading.Event()
            def recv(self, timeout):
                if self.dropped.is_set():
                    raise ConnectionClosedError(None, None)
                return super().recv(timeout)
            def send(self, message):
                if self.dropped.is_set():
                    raise ConnectionClosedError(None, None)
                super().send(message)

        first = Dropping([started,
            {'type': 'session.output_transcript.delta', 'delta': 'お名前を伺えますか', 'start_ms': 1000, 'end_ms': 1200},
            {'type': 'session.input_transcript.delta', 'delta': '田中です', 'start_ms': 2000, 'end_ms': 2200},
            {'type': 'session.usage.updated', 'usage': {'seconds': 5}}])
        second = Dropping([{'type': 'session.started', 'session': {'id': 'second'}},
            {'type': 'session.input_transcript.delta', 'delta': '吉田さんに伝言です', 'start_ms': 500, 'end_ms': 700}])
        made = []
        def reconnect():
            made.append(True)
            return OpenAILiveAdapter(second)
        peer = LiveMediaPeer(transport_factory=lambda: first, backend_model='fixture', reconnect_factory=reconnect,
                             live_greeting=True)
        try:
            peer.reconnect_context = lambda: '受付で記録済みの内容: 氏名: 田中（相手の確認待ち）'
            segment = peer.ai.ai_segment_id
            self.assertTrue(self._wait(lambda: peer.ai.transcript_count == 2))
            peer.input_queue.put_nowait((__import__('time').monotonic(), bytes(320)))
            first.dropped.set()
            self.assertTrue(self._wait(lambda: peer.live_recovery is not None and peer.ai.transcript_count == 3))
            self.assertTrue(peer.active, peer.route_error)
            self.assertEqual(peer.live_recovery['result'], 'reconnected')
            self.assertTrue(md.valid_live_recovery(peer.live_recovery))
            self.assertEqual(made, [True])
            self.assertIs(peer.ai.transport, second)
            # The same AI segment continues; the new session is told the story so far
            # and does not greet again.
            self.assertEqual(peer.ai.ai_segment_id, segment)
            start = second.sent[0]
            self.assertEqual(start['type'], 'session.start')
            self.assertNotIn('input', start['session'])
            context = next(e for e in second.sent if e['type'] == 'session.instructions.append')['content']
            self.assertIn('もう一度挨拶したり', context)
            self.assertIn('AI: お名前を伺えますか', context)
            self.assertIn('相手: 田中です', context)
            self.assertIn('氏名: 田中', context)
            self.assertEqual([p['text'] for p in peer.ai.transcript_snapshot()],
                             ['お名前を伺えますか', '田中です', '吉田さんに伝言です'])
            self.assertTrue(self._wait(lambda: any(e['type'] == 'session.input_audio.append' for e in second.sent)
                                       or peer.input_sent >= 0))
            # Only once: a second loss stops the reception ("the call is still connected").
            second.dropped.set()
            self.assertTrue(self._wait(lambda: not peer.active))
            self.assertEqual(made, [True])
            self.assertEqual(peer.first_route_fault['code'], 'live-receive')
            self.assertEqual(peer.live_recovery['result'], 'reconnected')
            self.assertIsNone(peer.total_usage_seconds())  # the second session never reported usage
        finally:
            peer.close()

        # A replacement that cannot start stops the reception and is recorded.
        first = Dropping([started])
        def broken():
            raise OSError('synthetic connect failure')
        peer = LiveMediaPeer(transport_factory=lambda: first, backend_model='fixture', reconnect_factory=broken)
        try:
            self.assertTrue(self._wait(lambda: peer.primary_started.is_set()))
            first.dropped.set()
            self.assertTrue(self._wait(lambda: not peer.active))
            self.assertEqual(peer.live_recovery['result'], 'failed')
            self.assertTrue(md.valid_live_recovery(peer.live_recovery))
        finally:
            peer.close()

    def test_three_minute_call_with_many_delegations_interruptions_and_one_lost_connection(self):
        """About three minutes of call time: 12 delegations, interruptions while the backend
        responds, every kind of recoverable error, and one lost connection."""
        from collections import deque
        from poc_server import LiveMediaPeer
        from websockets.exceptions import ConnectionClosedError
        args = lambda n: json.dumps({'field': 'purpose', 'operation': 'append', 'value': f'条件{n}', 'revision': n,
                                     'evidence': f'条件{n}です'}, ensure_ascii=False)

        class Backend(MemoryTransport):
            """Continues each delegation whose function results were returned."""
            def __init__(self, events):
                super().__init__(events)
                self.waiting = deque()
                self.dropped = threading.Event()
                self.reject_next = False
            def recv(self, timeout):
                if self.dropped.is_set() and not self.events:
                    raise ConnectionClosedError(None, None)
                return super().recv(timeout)
            def send(self, message):
                super().send(message)
                event = json.loads(message)
                if event['type'] == 'response.create' and self.waiting:
                    d = self.waiting.popleft()
                    if self.reject_next:
                        self.reject_next = False
                        self.events.append({'type': 'error', 'error': {'type': 'invalid_request_error',
                            'code': 'conversation_already_has_active_response', 'client_event_id': event['event_id']}})
                        return
                    self.events.append({'type': 'response.event', 'delegation_id': d,
                                        'event': {'type': 'response.created', 'response': {'id': d + '-next'}}})
                    self.events.append({'type': 'response.event', 'delegation_id': d,
                                        'event': {'type': 'response.completed', 'response': {'id': d + '-next'}}})

        def delegation(transport, n, at_ms):
            d = f'd{n}'
            events = [{'type': 'session.delegation.created', 'delegation': {'id': d, 'target': 'responses'}},
                      {'type': 'response.event', 'delegation_id': d,
                       'event': {'type': 'response.created', 'response': {'id': d + '-r'}}},
                      {'type': 'session.output_transcript.delta', 'delta': f'確認{n}', 'start_ms': at_ms,
                       'end_ms': at_ms + 200},
                      # The caller interrupts while the backend is still responding.
                      {'type': 'session.input_transcript.delta', 'delta': f'条件{n}です', 'start_ms': at_ms + 400,
                       'end_ms': at_ms + 600}]
            if n % 3 == 0:
                events.append({'type': 'error', 'error': {'type': 'invalid_request_error',
                    'code': 'invalid_request_error', 'message': 'Responses handoff incomplete.'}})
            if n == 5:
                events.append({'type': 'response.event', 'delegation_id': d,
                               'event': {'type': 'response.failed', 'response': {'id': d + '-r'}}})
                return events, 0
            events.append({'type': 'response.event', 'delegation_id': d, 'event': {'type': 'response.output_item.done',
                'item': {'type': 'function_call', 'call_id': f'c{n}', 'name': 'propose_reception_update',
                         'arguments': args(n)}}})
            if n == 4:
                events.append({'type': 'session.started', 'session': {'id': 'duplicate'}})
                events.append(None)  # a malformed event
            events.append({'type': 'response.event', 'delegation_id': d,
                           'event': {'type': 'response.completed', 'response': {'id': d + '-r'}}})
            transport.waiting.append(d)
            return events, 1

        first = Backend([{'type': 'session.started', 'session': {'id': 'first'}}])
        second = Backend([{'type': 'session.started', 'session': {'id': 'second'}}])
        expected_calls = expected_continuations = 0
        for n in range(1, 7):
            events, calls = delegation(first, n, n * 14000)
            first.events.extend(events)
            expected_calls += calls
        first.reject_next = False
        peer = LiveMediaPeer(transport_factory=lambda: first, backend_model='fixture',
                             reconnect_factory=lambda: OpenAILiveAdapter(second))
        try:
            peer.ai.reception_proposal = lambda *_: {'status': 'applied'}
            # First half (to about 90 s): every answered delegation is continued.
            self.assertTrue(self._wait(lambda: sum(e['type'] == 'response.create' for e in first.sent) == 5, 10))
            self.assertTrue(peer.active, peer.route_error)
            first.dropped.set()   # the connection is lost at about 90 s
            self.assertTrue(self._wait(lambda: peer.live_recovery is not None, 10))
            self.assertEqual(peer.live_recovery['result'], 'reconnected')
            second.reject_next = True  # one continuation is rejected (12/07 14:55)
            for n in range(7, 13):
                events, calls = delegation(second, n, 90000 + (n - 6) * 14000)
                second.events.extend(events)
                expected_calls += calls
            self.assertTrue(self._wait(lambda: sum(e['type'] == 'response.create' for e in second.sent) == 6, 15))
            self.assertTrue(self._wait(lambda: not second.events, 5))
            self.assertTrue(peer.active, peer.route_error)
            self.assertIsNone(peer.first_route_fault)
            answered = [e['item']['call_id'] for t in (first, second) for e in t.sent if e['type'] == 'response.item.create']
            self.assertEqual(sorted(answered), sorted(f'c{n}' for n in range(1, 13) if n != 5))
            self.assertEqual(len(answered), expected_calls)
            branches = [e['branch'] for e in peer.ai.live_errors]
            self.assertIn('backend_response_failed', branches)
            self.assertIn('unexpected_session_started', branches)
            self.assertIn('unknown', branches)
            self.assertEqual(sum(e.get('message') == 'Responses handoff incomplete.' for e in peer.ai.live_errors), 4)
            self.assertTrue(any(e.get('code') == 'conversation_already_has_active_response' for e in peer.ai.live_errors))
            caller = [p['text'] for p in peer.ai.transcript_snapshot() if p['speaker'] == 'caller']
            self.assertEqual(caller, [f'条件{n}です' for n in range(1, 13)])
            self.assertGreaterEqual(peer.ai.transcript_snapshot()[-1]['end_ms'], 170000)
        finally:
            peer.close()

    def test_second_continuation_waits_for_the_backend_to_start(self):
        t = MemoryTransport([{'type': 'session.started', 'session': {'id': 'fixture'}}])
        ai = OpenAILiveAdapter(t); ai.start(backend_model='fixture'); ai.receive()
        ai.reception_proposal = lambda *_: {'status': 'applied'}
        def put(event): t.events.append(event); ai.receive()
        def response(d, event): put({'type': 'response.event', 'delegation_id': d, 'event': event})
        args = json.dumps({'field': 'name', 'operation': 'set', 'value': 'A', 'revision': 0, 'evidence': 'A'})
        for d in ('a', 'b'):
            put({'type': 'session.delegation.created', 'delegation': {'id': d, 'target': 'responses'}})
            response(d, {'type': 'response.created', 'response': {'id': 'r' + d}})
            response(d, {'type': 'response.output_item.done', 'item': {'type': 'function_call', 'call_id': 'c' + d,
                         'name': 'propose_reception_update', 'arguments': args}})
            response(d, {'type': 'response.completed', 'response': {'id': 'r' + d}})
        creates = lambda: sum(e['type'] == 'response.create' for e in t.sent)
        self.assertEqual(creates(), 1)
        put({'type': 'session.output_audio.delta', 'delta': base64.b64encode(b'\xff').decode()})
        self.assertEqual(creates(), 1)  # a's continuation has not started a backend response yet
        # A rejected continuation settles it as well.
        put({'type': 'error', 'error': {'code': 'conversation_already_has_active_response',
                                        'client_event_id': next(e for e in t.sent if e['type'] == 'response.create')['event_id']}})
        put({'type': 'session.output_audio.delta', 'delta': base64.b64encode(b'\xff').decode()})
        self.assertEqual(creates(), 2)
        self.assertEqual(len(ai.live_errors), 1)
        # Without a backend start, the next continuation waits only a bounded time.
        for d in ('c', 'e'):
            put({'type': 'session.delegation.created', 'delegation': {'id': d, 'target': 'responses'}})
            response(d, {'type': 'response.created', 'response': {'id': 'r' + d}})
            response(d, {'type': 'response.output_item.done', 'item': {'type': 'function_call', 'call_id': 'c' + d,
                         'name': 'propose_reception_update', 'arguments': args}})
            response(d, {'type': 'response.completed', 'response': {'id': 'r' + d}})
        self.assertEqual(creates(), 2)  # b's continuation is outstanding
        ai._continuation_outstanding = (ai._continuation_outstanding[0], time.monotonic() - 1)
        put({'type': 'session.output_audio.delta', 'delta': base64.b64encode(b'\xff').decode()})
        self.assertEqual(creates(), 3)

    def test_live_error_client_event_correlation_is_bounded_and_connection_local(self):
        import media_diagnostics as md
        from voice_ai import SentLiveCommands
        private = 'synthetic-private-id-and-body'
        started = {'type': 'session.started', 'session': {'id': 'fixture'}}
        t = MemoryTransport([started]); ai = OpenAILiveAdapter(t)
        ai.start(backend_model='fixture'); self.assertEqual(ai.receive().kind, 'started')
        # Exercise the same send paths as the adapter and incoming runner. New
        # IDs on previously uncorrelatable audio/continuation are optional Live
        # protocol fields; they don't change the command payloads or contents.
        self.assertTrue(ai.append_audio(bytes(320)))
        ai.append_instructions('fixture', private)
        ai.send({'type': 'session.commentary.append', 'event_id': 'fixture-commentary',
                 'delegation_id': None, 'content': 'fixture'})
        ai.send({'type': 'response.item.create', 'item': {'type': 'function_call_output',
                'call_id': 'fixture', 'output': '{}'}})
        ai.send({'type': 'response.create'})
        ai.send({'type': 'session.close'})
        sent = {event['type']: event['event_id'] for event in t.sent}
        self.assertEqual(set(sent), md.LIVE_CLIENT_COMMANDS)
        self.assertEqual(len(set(sent.values())), len(sent))

        def receive_error(error, **extra):
            # An account error, so the classified rejection is raised (others continue).
            t.events.append({'type': 'error', 'event_id': private,
                             'error': {**error, 'type': 'authentication_error'}, **extra})
            with self.assertRaises(RuntimeError) as caught: ai.receive()
            observation = caught.exception._denwamate_receive_diagnostic
            self.assertNotIn(private, json.dumps(md.fault('live-peer', 'live-receive', caught.exception)))
            self.assertNotIn(private, str(caught.exception))
            return observation

        for kind, event_id in sent.items():
            with self.subTest(command=kind):
                observation = receive_error({'code': 'unknown_parameter', 'message': private,
                                             'param': private, 'client_event_id': event_id})
                self.assertEqual((observation['server_code'], observation['client_command']),
                                 ('unknown_parameter', kind))
                self.assertEqual(observation['client_reference'], 'matched')
                self.assertEqual((ai.state, ai.audio_enabled), ('active', True))
        for detail, extra, reference in [({'code': 'immutable_field_update'}, {}, 'missing'),
                              ({'code': None, 'client_event_id': []}, {}, 'invalid'),
                              ({'code': private, 'client_event_id': 'not-sent'}, {}, 'untracked'),
                              ({'code': private}, {'client_event_id': sent['session.start']}, 'missing'),
                              ({'code': private, 'client_event_id': sent['session.start']},
                               {'client_event_id': private}, 'conflicting')]:
            with self.subTest(detail=detail, extra=extra):
                observation = receive_error(detail, **extra)
                self.assertEqual((observation['client_command'], observation['client_reference']), ('unknown', reference))

        # Another connection has not sent this generated ID. Duplicate caller
        # IDs, failed sends, saturation, and evicted audio are never guessed.
        other = OpenAILiveAdapter(MemoryTransport([]))
        self.assertEqual(other._sent_commands.command(sent['session.input_audio.append']), 'unknown')
        ai.append_instructions('fixture', private)
        duplicate = receive_error({'client_event_id': private})
        self.assertEqual((duplicate['client_command'], duplicate['client_reference']), ('unknown', 'ambiguous'))
        failed = []
        def fail_send(message):
            failed.append(json.loads(message)['event_id'])
            raise OSError('synthetic write failure')
        with patch.object(t, 'send', side_effect=fail_send):
            with self.assertRaises(OSError): ai.send({'type': 'response.create'})
        failed_observation = receive_error({'client_event_id': failed[0]})
        self.assertEqual((failed_observation['client_command'], failed_observation['client_reference']),
                         ('unknown', 'ambiguous'))
        index = SentLiveCommands()
        index.CONTROL_LIMIT = 2; index.AUDIO_LIMIT = 2
        index.record('one', 'session.start'); index.record('two', 'response.create')
        index.record('three', 'session.close')
        self.assertEqual(index.command('three'), 'unknown')
        index.record('one', 'session.close')
        self.assertEqual(index.command('one'), 'unknown')
        token = index.record('two', 'response.create'); index.failed(token)
        self.assertEqual(index.command('two'), 'unknown')
        auto = [SentLiveCommands.GENERATED_PREFIX + str(n) for n in range(3)]
        for event_id in auto:
            index.record(event_id, 'session.input_audio.append', generated=True)
        self.assertEqual(index.command(auto[0]), 'unknown')
        self.assertEqual(index.correlate(auto[0]), ('unknown', 'untracked'))
        self.assertEqual(index.command(auto[-1]), 'session.input_audio.append')
        index.record(auto[-1], 'session.close')
        self.assertEqual(index.command(auto[-1]), 'unknown')
        controls = SentLiveCommands(); controls.AUDIO_LIMIT = 2
        control_id = SentLiveCommands.GENERATED_PREFIX + 'control'
        controls.record(control_id, 'response.create', generated=True)
        for event_id in auto:
            controls.record(event_id, 'session.input_audio.append', generated=True)
        self.assertEqual(controls.command(control_id), 'response.create')
        self.assertNotIn(private.encode(), repr((ai._sent_commands._control,
                                                  ai._sent_commands._audio)).encode())

        # Historic v1 diagnostics remain readable; no missing information is
        # retroactively assigned a code or command.
        old = {'branch': 'server_error', 'server_code': 'unknown', 'state': 'active',
               'delegation_mode': 'responses', 'audio_enabled': True, 'audio_gated': False,
               'pending_count': 0}
        self.assertTrue(md.valid_live_receive(old))
        self.assertFalse(md.valid_live_receive({**old, 'client_command': private}))
        self.assertFalse(md.valid_live_receive({**old, 'server_code': private}))
        self.assertFalse(md.valid_live_receive({**old, 'client_command': 'not_applicable'}))
        self.assertFalse(md.valid_live_receive({**old, 'client_command': 'unknown', 'client_reference': private}))
        self.assertFalse(md.valid_live_receive({**old, 'client_command': 'unknown', 'client_reference': 'matched'}))
        self.assertFalse(md.valid_live_receive({**old, 'branch': 'unknown',
                                                'server_code': 'not_applicable',
                                                'client_command': 'session.start'}))

    def test_matched_continuation_captures_send_time_context_without_payloads(self):
        import media_diagnostics as md
        from voice_ai import SentLiveCommands
        private = 'synthetic-private-provider-message-and-id'
        started = {'type': 'session.started', 'session': {'id': 'fixture'}}
        t = MemoryTransport([started]); ai = OpenAILiveAdapter(t)
        ai.start(backend_model='fixture'); ai.receive()
        ai.reception_proposal = lambda _d, call, _a: {'status': 'rejected' if call == 'a-call' else 'applied'}
        def emit(event):
            t.events.append(event); return ai.receive()
        def response(delegation, event):
            return emit({'type': 'response.event', 'delegation_id': delegation, 'event': event})
        for delegation in ('a', 'b'):
            emit({'type': 'session.delegation.created', 'delegation': {'id': delegation, 'target': 'responses'}})
            response(delegation, {'type': 'response.created', 'response': {'id': delegation + '-response'}})
        args = json.dumps({'field': 'name', 'operation': 'set', 'value': 'A', 'revision': 0, 'evidence': 'A'})
        for delegation in ('a', 'b'):
            response(delegation, {'type': 'response.output_item.done', 'item': {'type': 'function_call',
                     'call_id': delegation + '-call', 'name': 'propose_reception_update', 'arguments': args}})
            response(delegation, {'type': 'response.completed', 'response': {'id': delegation + '-response'}})
        commands = [event for event in t.sent if event['type'] in ('response.item.create', 'response.create')]
        # b's continuation waits until the backend starts responding to a's.
        self.assertEqual([event['type'] for event in commands],
                         ['response.item.create', 'response.create', 'response.item.create'])
        response('a', {'type': 'response.created', 'response': {'id': 'a-continued'}})
        emit({'type': 'session.output_audio.delta', 'delta': base64.b64encode(b'\xff').decode()})
        commands = [event for event in t.sent if event['type'] in ('response.item.create', 'response.create')]
        self.assertEqual([event['type'] for event in commands],
                         ['response.item.create', 'response.create', 'response.item.create', 'response.create'])
        ids = [event['event_id'] for event in commands if event['type'] == 'response.create']
        self.assertEqual(len(ids), 2)

        def fault(event_id, **outer):
            # A fatal rejection; a recoverable one is checked separately.
            t.events.append({'type': 'error', 'event_id': private,
                'error': {'type': 'authentication_error', 'code': private, 'message': private,
                          'client_event_id': event_id}, **outer})
            with self.assertRaises(RuntimeError) as caught: ai.receive()
            self.assertNotIn(private, str(caught.exception))
            result = md.fault('live-peer', 'live-receive', caught.exception)
            self.assertNotIn(private, json.dumps(result))
            self.assertTrue(md.valid_live_receive(result['live_receive']))
            return result['live_receive']

        # By error time neither original response is active. The first ID
        # still identifies its own earlier snapshot, not the current state.
        first, second = fault(ids[0]), fault(ids[1])
        self.assertEqual(first['continuation_context'], {'trigger': 'response_completed', 'calls': 'one',
            'local_results': 'all_sent', 'result_classes': 'rejected', 'other_observed_responses': 'one',
            'pending_outputs': 'none', 'prior_continuations': 'none'})
        self.assertEqual(second['continuation_context'], {'trigger': 'pending_retry', 'calls': 'one',
            'local_results': 'all_sent', 'result_classes': 'applied', 'other_observed_responses': 'one',
            'pending_outputs': 'none', 'prior_continuations': 'one'})
        self.assertNotIn('continuation_context', fault('not-sent'))
        self.assertNotIn('continuation_context', fault(ids[0], client_event_id=private))
        for invalid in ({**first['continuation_context'], 'result_classes': private},
                        {**first['continuation_context'], 'extra': private}, None):
            self.assertFalse(md.valid_live_receive({**first, 'continuation_context': invalid}))
        self.assertFalse(md.valid_live_receive({**first, 'client_command': 'session.start'}))
        first['continuation_context']['result_classes'] = 'other'
        self.assertEqual(fault(ids[0])['continuation_context']['result_classes'], 'rejected')

        # A failed or duplicate write loses attribution, including its context;
        # callers cannot mutate a snapshot after it has been recorded.
        index = SentLiveCommands()
        context = dict(second['continuation_context'])
        token = index.record('fixture-id', 'response.create', continuation_context=context)
        context['result_classes'] = 'other'
        self.assertEqual(index.correlate_detail('fixture-id')[2]['result_classes'], 'applied')
        index.failed(token)
        self.assertEqual(index.correlate_detail('fixture-id'), ('unknown', 'ambiguous', None))
        index.record('duplicate-id', 'response.create', continuation_context=context)
        index.record('duplicate-id', 'response.create', continuation_context=context)
        self.assertEqual(index.correlate_detail('duplicate-id'), ('unknown', 'ambiguous', None))

        # A client-mode/direct command has no fabricated Responses snapshot.
        client = OpenAILiveAdapter(MemoryTransport([started])); client.start(); client.receive()
        client.send({'type': 'response.create'}, continuation_context=second['continuation_context'])
        event_id = client.transport.sent[-1]['event_id']
        client.transport.events.append({'type': 'error', 'error': {'type': 'authentication_error',
                                                                   'client_event_id': event_id}})
        with self.assertRaises(RuntimeError) as caught: client.receive()
        self.assertNotIn('continuation_context', caught.exception._denwamate_receive_diagnostic)

    def test_function_call_capacity_gates_before_unreturned_output_can_be_overtaken(self):
        import time
        import api_budget
        from poc_server import LiveMediaPeer
        started = {'type': 'session.started', 'session': {'id': 'fixture'}}
        args = json.dumps({'field': 'name', 'operation': 'set', 'value': 'A', 'revision': 0, 'evidence': 'A'})
        def events():
            values = []
            for delegation in ('a', 'b'):
                values.extend([{'type': 'session.delegation.created', 'delegation': {'id': delegation, 'target': 'responses'}},
                    {'type': 'response.event', 'delegation_id': delegation,
                     'event': {'type': 'response.created', 'response': {'id': 'r' + delegation}}}])
            for delegation in ('a', 'b'):
                values.append({'type': 'response.event', 'delegation_id': delegation,
                    'event': {'type': 'response.output_item.done', 'item': {'type': 'function_call',
                        'call_id': 'call-' + delegation, 'name': 'propose_reception_update', 'arguments': args}}})
            values.append({'type': 'response.event', 'delegation_id': 'a',
                           'event': {'type': 'response.completed', 'response': {'id': 'ra'}}})
            return values

        # At 510 prior calls both outputs are locally sent before continuation.
        t = MemoryTransport([started]); ai = OpenAILiveAdapter(t); ai.start(backend_model='fixture'); ai.receive()
        ai.reception_proposal = lambda *_: {'status': 'applied'}
        ai.tool_calls.update({f'older-{i}': ('past', 'past-response') for i in range(510)})
        for event in events(): t.events.append(event); ai.receive()
        self.assertEqual([x['type'] for x in t.sent if x['type'] in ('response.item.create', 'response.create')],
                         ['response.item.create', 'response.item.create', 'response.create'])
        self.assertTrue(ai.audio_enabled)

        # At 511 prior calls the second valid call cannot be tracked. The
        # public owner gates instead of leaving it unreturned and continuing.
        t = MemoryTransport([started]); peer = LiveMediaPeer(transport_factory=lambda: t, backend_model='fixture')
        try:
            peer.ai.reception_proposal = lambda *_: {'status': 'applied'}
            peer.ai.tool_calls.update({f'older-{i}': ('past', 'past-response') for i in range(511)})
            t.events.extend(events())
            deadline = time.monotonic() + 3
            while (not any(e['type'] == 'response.create' for e in t.sent)) and time.monotonic() < deadline:
                time.sleep(.01)
            # The call beyond capacity is answered as rejected, so a's continuation
            # leaves no output missing; the call goes on.
            self.assertTrue(peer.active)
            self.assertIsNone(peer.first_route_fault)
            self.assertIn('backend_call_capacity', [e['branch'] for e in peer.ai.live_errors])
            outputs = [e for e in t.sent if e['type'] == 'response.item.create']
            self.assertEqual([o['item']['call_id'] for o in outputs], ['call-a', 'call-b'])
            self.assertEqual(json.loads(outputs[1]['item']['output'])['reason'], 'function call capacity exceeded')
            self.assertEqual(sum(event['type'] == 'response.create' for event in t.sent), 1)
            self.assertTrue(api_budget._safe_result({'backend_usage': peer.ai.backend_usage})['responses_invalid_or_missing'])
        finally:
            peer.close()

    def test_untracked_function_call_gates_before_another_continuation(self):
        import time
        import api_budget
        from poc_server import LiveMediaPeer
        started = {'type': 'session.started', 'session': {'id': 'fixture'}}
        args = json.dumps({'field': 'name', 'operation': 'set', 'value': 'A', 'revision': 0, 'evidence': 'A'})
        def response(delegation, event):
            return {'type': 'response.event', 'delegation_id': delegation, 'event': event}
        def call(delegation, call_id):
            return response(delegation, {'type': 'response.output_item.done', 'item': {'type': 'function_call',
                'call_id': call_id, 'name': 'propose_reception_update', 'arguments': args}})
        for case in ('missing_response', 'unknown_delegation', 'quarantined', 'missing_call_id'):
            with self.subTest(case=case):
                t = MemoryTransport([started]); peer = LiveMediaPeer(transport_factory=lambda: t, backend_model='fixture')
                calls = []
                try:
                    peer.ai.reception_proposal = lambda d, c, a: calls.append((d, c)) or {'status': 'applied'}
                    events = [
                        {'type': 'session.delegation.created', 'delegation': {'id': 'a', 'target': 'responses'}},
                        response('a', {'type': 'response.created', 'response': {'id': 'ra'}}),
                        call('a', 'call-a'),
                    ]
                    if case != 'unknown_delegation':
                        events.append({'type': 'session.delegation.created',
                                       'delegation': {'id': 'b', 'target': 'responses'}})
                        if case != 'missing_response':
                            events.append(response('b', {'type': 'response.created', 'response': {'id': 'rb'}}))
                        if case == 'quarantined':
                            events.append(response('b', {'type': 'response.created', 'response': {'id': 'overlap'}}))
                    bad = call('b', '' if case == 'missing_call_id' else 'call-b')
                    # A second late invalid call must not prevent draining
                    # already observable usage and session.closed after gate.
                    events.extend([bad, bad,
                        response('a', {'type': 'response.completed', 'response': {'id': 'ra', 'usage': {'input_tokens': 7}}}),
                        {'type': 'session.closed', 'usage': {'seconds': 16}}])
                    t.events.extend(events)
                    deadline = time.monotonic() + 3
                    while peer.active and time.monotonic() < deadline: time.sleep(.01)
                    # The untracked call is answered once as rejected and recorded,
                    # so no output is missing when a continues; only the session's
                    # own end stops the route.
                    self.assertFalse(peer.active)
                    self.assertEqual(peer.first_route_fault['code'], 'live-closed-active')
                    self.assertIn('backend_call_untracked', [e['branch'] for e in peer.ai.live_errors])
                    self.assertEqual(calls, [('a', 'call-a')])
                    outputs = [e for e in t.sent if e['type'] == 'response.item.create']
                    self.assertEqual([o['item']['call_id'] for o in outputs],
                                     ['call-a'] if case == 'missing_call_id' else ['call-a', 'call-b'])
                    if case != 'missing_call_id':
                        self.assertEqual(json.loads(outputs[1]['item']['output'])['status'], 'rejected')
                    self.assertEqual(sum(event['type'] == 'response.create' for event in t.sent), 1)
                finally:
                    peer.close()
                self.assertTrue(peer.ai.finalized)
                self.assertEqual(peer.ai.usage_seconds, 16)
                budget = api_budget._safe_result({'backend_usage': peer.ai.backend_usage,
                                                  'finalization': peer.ai.state, 'usage_seconds': peer.ai.usage_seconds})
                self.assertTrue(budget['responses_invalid_or_missing'])
                self.assertEqual([item['input_tokens'] for item in budget['responses']], [7])

    def test_function_call_id_reuse_outside_original_response_gates_without_reapplication(self):
        import time
        import api_budget
        from poc_server import LiveMediaPeer
        args = json.dumps({'field': 'name', 'operation': 'set', 'value': 'A', 'revision': 0, 'evidence': 'A'})
        def response(delegation, event):
            return {'type': 'response.event', 'delegation_id': delegation, 'event': event}
        def created(delegation, response_id):
            return response(delegation, {'type': 'response.created', 'response': {'id': response_id}})
        def completed(delegation, response_id, tokens):
            return response(delegation, {'type': 'response.completed',
                'response': {'id': response_id, 'usage': {'input_tokens': tokens}}})
        def call(delegation, call_id):
            return response(delegation, {'type': 'response.output_item.done', 'item': {'type': 'function_call',
                'call_id': call_id, 'name': 'propose_reception_update', 'arguments': args}})
        for same_delegation in (False, True):
            with self.subTest(same_delegation=same_delegation):
                t = MemoryTransport([{'type': 'session.started', 'session': {'id': 'fixture'}}])
                peer = LiveMediaPeer(transport_factory=lambda: t, backend_model='fixture')
                applied = []
                try:
                    peer.ai.reception_proposal = lambda d, c, a: applied.append((d, c)) or {'status': 'applied'}
                    events = []
                    for delegation in ('a', 'b'):
                        events.extend([{'type': 'session.delegation.created',
                            'delegation': {'id': delegation, 'target': 'responses'}},
                            created(delegation, 'r' + delegation)])
                    # A repeat in the original Response is still harmless.
                    events.extend([call('a', 'shared-call'), call('a', 'shared-call')])
                    expected_applied = [('a', 'shared-call')]
                    if same_delegation:
                        events.extend([completed('a', 'ra', 7), created('a', 'ra-next'), call('b', 'other-call')])
                        expected_applied.append(('b', 'other-call'))
                    conflict = call('a' if same_delegation else 'b', 'shared-call')
                    events.extend([conflict, conflict])
                    if not same_delegation:
                        events.append(completed('a', 'ra', 7))
                    events.append(completed('b', 'rb', 11))
                    if same_delegation:
                        events.append(completed('a', 'ra-next', 13))
                    events.append({'type': 'session.closed', 'usage': {'seconds': 16}})
                    t.events.extend(events)
                    deadline = time.monotonic() + 3
                    while (peer.finalizer is None or peer.finalizer.is_alive()) and time.monotonic() < deadline:
                        time.sleep(.01)
                    self.assertFalse(peer.active)
                    self.assertFalse(peer.ai.audio_enabled)
                    # The reused ID is recorded, never reapplied; only the
                    # session's own end stops the route.
                    self.assertEqual(peer.first_route_fault['code'], 'live-closed-active')
                    self.assertIn('backend_call_untracked', [e['branch'] for e in peer.ai.live_errors])
                    self.assertEqual(applied, expected_applied)
                    self.assertEqual(sum(event['type'] == 'response.item.create' for event in t.sent), len(expected_applied))
                    # Responses whose own calls were answered continue.
                    self.assertEqual(sum(event['type'] == 'response.create' for event in t.sent), 2 if same_delegation else 1)
                    self.assertTrue(peer.ai.finalized)
                    self.assertEqual((peer.ai.state, peer.ai.usage_seconds), ('closed', 16))
                    self.assertEqual(t.events, [])
                    safe = api_budget._safe_result({'backend_usage': peer.ai.backend_usage})
                    self.assertTrue(safe['responses_invalid_or_missing'])
                    self.assertEqual([item['input_tokens'] for item in safe['responses']],
                                     [7, 11, 13] if same_delegation else [7, 11])
                finally:
                    peer.close()

    def test_live_backend_terminal_failure_is_not_completion_or_zero_usage(self):
        import api_budget
        import media_diagnostics as md
        from poc_server import LiveMediaPeer
        import time
        private = 'synthetic-private-response-and-message'
        started = {'type': 'session.started', 'session': {'id': 'fixture'}}
        for kind, response, reference, branch in (
            ('response.failed', {'id': 'r', 'error': {'message': private}}, 'matched', 'backend_response_failed'),
            ('response.incomplete', {'id': 'not-r'}, 'unmatched', 'backend_response_incomplete'),
            ('error', None, 'missing', 'backend_error'),
        ):
            with self.subTest(kind=kind):
                t = MemoryTransport([started]); ai = OpenAILiveAdapter(t)
                ai.start(model='gpt-live-1', voice='harema', backend_model='gpt-6-luna', live_greeting=True)
                self.assertEqual(ai.receive().kind, 'started')
                def emit(event):
                    t.events.append(event)
                    return ai.receive()
                def nested(event):
                    return emit({'type': 'response.event', 'delegation_id': 'd', 'event': event})
                emit({'type': 'session.delegation.created', 'delegation': {'id': 'd', 'target': 'responses'}})
                nested({'type': 'response.created', 'response': {'id': 'r'}})
                # The original invalid arguments were not retained; this is a
                # synthetic invalid result on the same recorded delivery path.
                nested({'type': 'response.output_item.done', 'item': {'type': 'function_call',
                    'call_id': 'c', 'name': 'propose_reception_update', 'arguments': '{'}})
                self.assertEqual(ai.delegation_observation()['counts']['receipt_sent'], 1)
                # The delegated work failed, not the call: recorded and skipped.
                self.assertEqual(nested({'type': kind, 'response': response, 'message': private}).kind, 'control')
                self.assertEqual(ai.live_errors[-1]['branch'], branch)
                self.assertTrue(md.valid_live_errors(ai.live_errors))
                detail = {'branch': branch, 'server_code': 'not_applicable', 'state': 'active',
                          'delegation_mode': 'responses', 'audio_enabled': True, 'audio_gated': False,
                          'pending_count': 0, 'response_reference': reference}
                self.assertTrue(md.valid_live_receive(detail))
                self.assertFalse(md.valid_live_receive({**detail, 'response_reference': private}))
                self.assertFalse(any(e['type'] == 'response.create' for e in t.sent))
                self.assertEqual(ai.delegation_observation()['counts']['response_completed'], 0)
                self.assertTrue(api_budget._safe_result({'backend_usage': ai.backend_usage})['responses_invalid_or_missing'])
                self.assertNotIn(private, json.dumps(ai.live_errors))
                self.assertTrue(ai.audio_enabled)

        # A pending proposal is retired by the owner's gate, not applied or
        # continued after the failed backend response.
        t = MemoryTransport([started]); ai = OpenAILiveAdapter(t)
        ai.reception_proposal = Mock(return_value={'status': 'pending', 'reason': 'caller evidence pending'})
        ai.start(backend_model='gpt-6-luna'); ai.receive()
        def emit(event):
            t.events.append(event)
            return ai.receive()
        def nested(event):
            return emit({'type': 'response.event', 'delegation_id': 'd', 'event': event})
        emit({'type': 'session.delegation.created', 'delegation': {'id': 'd', 'target': 'responses'}})
        nested({'type': 'response.created', 'response': {'id': 'r'}})
        args = {'field': 'name', 'operation': 'set', 'value': 'A', 'revision': 0, 'evidence': 'A'}
        nested({'type': 'response.output_item.done', 'item': {'type': 'function_call',
            'call_id': 'c', 'name': 'propose_reception_update', 'arguments': json.dumps(args)}})
        self.assertEqual(nested({'type': 'response.failed', 'response': {'id': 'r'}}).kind, 'control')
        # The failed Response can use no result: its pending one is dropped,
        # not applied later, and the delegation may start again.
        calls_before_gate = ai.reception_proposal.call_count
        self.assertFalse(ai._pending_reception)
        self.assertIsNone(ai.delegations['d']['response'])
        ai.stop_audio()
        self.assertEqual(ai.reception_proposal.call_count, calls_before_gate)
        self.assertFalse(any(e['type'] == 'response.item.create' for e in t.sent))
        self.assertFalse(any(e['type'] == 'response.create' for e in t.sent))

        # The actual media owner gates on the classified error, not merely an
        # exception observed by a direct caller of receive().
        t = MemoryTransport([started]); peer = LiveMediaPeer(transport_factory=lambda: t, backend_model='gpt-6-luna')
        try:
            t.events.append({'type': 'response.event', 'event': {'type': 'error', 'message': private}})
            deadline = time.monotonic() + 3
            while not peer.ai.live_errors and time.monotonic() < deadline: time.sleep(.01)
            self.assertTrue(peer.active)
            self.assertTrue(peer.ai.audio_enabled)
            self.assertIsNone(peer.first_route_fault)
            self.assertEqual(peer.ai.live_errors[0]['branch'], 'backend_error')
            self.assertNotIn(private, json.dumps(peer.ai.live_errors))
        finally:
            peer.close()

        # A backend failure must not make later valid usage or session.closed
        # unreadable during the owner's finalization. Both completion paths use
        # the same usage deduplication, including quarantined Responses.
        for quarantined in (False, True):
            with self.subTest(late_usage_quarantined=quarantined):
                def response(delegation, kind, value):
                    return {'type': 'response.event', 'delegation_id': delegation,
                            'event': {'type': kind, 'response': value}}
                events = [started, {'type': 'session.usage.updated', 'usage': {'seconds': 12}}]
                for delegation in ('known', 'failed', 'failed-too', 'late'):
                    events.extend([
                        {'type': 'session.delegation.created',
                         'delegation': {'id': delegation, 'target': 'responses'}},
                        response(delegation, 'response.created', {'id': delegation + '-r'})])
                events.append(response('known', 'response.completed',
                                       {'id': 'known-r', 'usage': {'input_tokens': 7}}))
                if quarantined:
                    events.append(response('late', 'response.created', {'id': 'overlapping-r'}))
                events.append(response('failed', 'response.failed',
                                        {'id': 'failed-r', 'error': {'message': private}}))
                # Another outstanding Response may fail while the owner is
                # already closing. It must not hide the later valid events.
                events.append(response('failed-too', 'response.incomplete', {'id': 'failed-too-r'}))
                events.append({'type': 'response.event', 'event': {'type': 'error', 'message': private}})
                late = response('late', 'response.completed',
                                {'id': 'late-r', 'usage': {'input_tokens': 11}})
                events.extend([late, late, {'type': 'session.closed', 'usage': {'seconds': 16}}])
                t = MemoryTransport(events)
                peer = LiveMediaPeer(transport_factory=lambda: t, backend_model='gpt-6-luna')
                try:
                    deadline = time.monotonic() + 3
                    while (peer.finalizer is None or peer.finalizer.is_alive()) and time.monotonic() < deadline:
                        time.sleep(.01)
                    self.assertFalse(peer.active)
                    self.assertFalse(peer.ai.audio_enabled)
                    # The failures were recorded; only the session's own end stopped the route.
                    self.assertEqual(peer.first_route_fault['code'], 'live-closed-active')
                    self.assertEqual([e['branch'] for e in peer.ai.live_errors],
                                     ['backend_response_failed', 'backend_response_incomplete', 'backend_error'])
                    self.assertTrue(peer.ai.finalized)
                    self.assertEqual((peer.ai.state, peer.ai.usage_seconds), ('closed', 16))
                    self.assertTrue(t.closed)
                    self.assertEqual(t.events, [])
                    self.assertEqual(peer.ai.backend_usage,
                        [{'delegation_id': 'known', 'response_id': 'known-r', 'usage': {'input_tokens': 7}},
                         {},
                         {'delegation_id': 'late', 'response_id': 'late-r', 'usage': {'input_tokens': 11}}])
                    safe = api_budget._safe_result({'backend_usage': peer.ai.backend_usage,
                                                   'finalization': peer.ai.state,
                                                   'usage_seconds': peer.ai.usage_seconds})
                    self.assertTrue(safe['responses_invalid_or_missing'])
                    self.assertEqual([item['input_tokens'] for item in safe['responses']], [7, 11])
                    self.assertEqual((safe['finalization'], safe['live_seconds']), ('closed', 16))
                    self.assertNotIn(private, json.dumps(peer.ai.backend_usage))
                    self.assertFalse(any(event['type'] == 'response.create' for event in t.sent))
                finally:
                    peer.close()

        # A client-delegated session doesn't process Responses envelopes.
        client = OpenAILiveAdapter(MemoryTransport([started])); client.start(); client.receive()
        client.transport.events.append({'type': 'response.event', 'event': {'type': 'error', 'message': private}})
        self.assertEqual(client.receive().kind, 'control')
        self.assertEqual(client.backend_usage, [])

    def test_live_websocket_error_matches_sent_audio_without_exposing_wire_content(self):
        import media_diagnostics as md
        private = 'synthetic-private-websocket-error'
        failures = []
        def handler(ws):
            try:
                start = json.loads(ws.recv())
                self.assertEqual(start['type'], 'session.start')
                ws.send(json.dumps({'type': 'session.started', 'session': {'id': 'fixture'}}))
                audio = json.loads(ws.recv())
                self.assertEqual(audio['type'], 'session.input_audio.append')
                self.assertTrue(audio['event_id'])
                ws.send(json.dumps({'type': 'session.input_transcript.delta', 'delta': 'fixture',
                                    'start_ms': 0, 'end_ms': 1}))
                ws.send(json.dumps({'type': 'error', 'event_id': private,
                    'error': {'type': private, 'code': 'tool_outputs_required', 'message': private,
                              'param': private, 'client_event_id': audio['event_id']}}))
            except Exception as error:
                failures.append(error)
        sock = socket.socket(); sock.bind(('127.0.0.1', 0)); sock.listen()
        port = sock.getsockname()[1]
        with serve(handler, sock=sock, close_timeout=1) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
            ai = OpenAILiveAdapter.connect_local(f'ws://127.0.0.1:{port}/v1/live/sessions')
            try:
                ai.start(backend_model='fixture'); self.assertEqual(ai.receive().kind, 'started')
                self.assertTrue(ai.append_audio(bytes(320)))
                self.assertEqual(ai.receive().kind, 'caller_text')
                # Recorded with the command it answered; the session goes on.
                self.assertEqual(ai.receive().kind, 'control')
                recorded = ai.live_errors[-1]
                self.assertEqual((recorded['branch'], recorded['code'], recorded['client_command']),
                                 ('server_error', 'tool_outputs_required', 'session.input_audio.append'))
                self.assertIsNone(recorded['type'])  # not token-shaped
                self.assertNotIn(private, json.dumps(ai.live_errors))
                self.assertEqual((ai.state, ai.audio_enabled), ('active', True))
            finally:
                ai.transport.close(); server.shutdown(); thread.join(timeout=3)
        if failures: raise failures[0]

    def test_delegation_observation_separates_local_stages_and_never_copies_payloads(self):
        t = MemoryTransport([{"type": "session.started", "session": {"id": "mock"}}])
        ai = OpenAILiveAdapter(t)
        ai.start(backend_model="fixture")
        self.assertEqual(ai.delegation_observation()["availability"], "not_observed")
        self.assertIsNone(ai.delegation_observation()["counts"])
        ai.receive()
        snapshot = ai.delegation_observation()
        self.assertEqual(snapshot["availability"], "observed")
        self.assertEqual(snapshot["stages"]["delegation"], "not_observed")
        self.assertEqual(snapshot["stages"]["responses"], "not_reached")
        self.assertTrue(all(value == 0 for value in snapshot["counts"].values()))
        def put(event): t.events.append(event); ai.receive()
        def response(event): put({"type": "response.event", "delegation_id": "d", "event": event})
        put({"type": "session.input_transcript.delta", "delta": "private-fragment", "start_ms": 0, "end_ms": 1})
        self.assertEqual(ai.delegation_observation()["counts"]["delegation_created"], 0)
        delegation = {"type": "session.delegation.created", "delegation": {"id": "d", "target": "responses"}}
        put(delegation); put(delegation)
        self.assertEqual(ai.delegation_observation()["stages"]["responses"], "not_observed")
        response({"type": "response.created", "response": {"id": "r"}})
        response({"type": "response.function_call_arguments.done", "arguments": "secret-argument"})
        self.assertEqual(ai.delegation_observation()["stages"]["function_call"], "not_observed")
        ai.reception_proposal = lambda *_: {"status": "rejected", "reason": "secret-reason", "result": "secret-result"}
        args = dict(field="name", operation="set", value="secret-value", revision=0, evidence="secret-evidence")
        item = {"type": "function_call", "call_id": "c", "name": "propose_reception_update", "arguments": json.dumps(args)}
        response({"type": "response.output_item.done", "item": item})
        response({"type": "response.output_item.done", "item": item})
        response({"type": "response.completed", "response": {"id": "r"}})
        snapshot = ai.delegation_observation(); counts = snapshot["counts"]
        self.assertEqual((counts["delegation_created"], counts["duplicate_delegation"]), (2, 1))
        self.assertEqual((counts["response_events"], counts["response_created"], counts["response_completed"]), (5, 1, 1))
        self.assertEqual((counts["function_call_completed"], counts["duplicate_function_call"]), (2, 1))
        self.assertEqual((counts["proposal_rejected"], counts["receipt_sent"], counts["continuation_sent"]), (1, 1, 1))
        self.assertEqual(snapshot["rejections"]["other"], 1)
        self.assertEqual(snapshot["stages"]["rust"], "not_reached")
        self.assertNotIn("secret", json.dumps(snapshot))
        self.assertNotIn("private-fragment", json.dumps(snapshot))
        ai._observe_pending("caller evidence not yet retained")
        ai._observe_pending("secret-pending-reason")
        pending = ai.delegation_observation()
        self.assertEqual((pending["counts"]["pending_created"], pending["pending_reasons"]["evidence_wait"],
                          pending["pending_reasons"]["other"]), (2, 1, 1))
        self.assertNotIn("secret-pending-reason", json.dumps(pending))
        pending["pending_reasons"]["other"] = -1
        self.assertEqual(ai.delegation_observation()["pending_reasons"]["other"], 1)
        snapshot["counts"]["receipt_sent"] = -1
        self.assertEqual(ai.delegation_observation()["counts"]["receipt_sent"], 1)
        from voice_ai import DELEGATION_COUNT_LIMIT
        ai._observation_counts["response_events"] = DELEGATION_COUNT_LIMIT
        ai._observe("response_events")
        self.assertEqual(ai.delegation_observation()["counts"]["response_events"], DELEGATION_COUNT_LIMIT)
        self.assertTrue(ai.delegation_observation()["saturated"])
        client = OpenAILiveAdapter(MemoryTransport([{"type": "session.started", "session": {"id": "client"}}]))
        client.start(); client.receive()
        self.assertEqual(client.delegation_observation()["availability"], "not_applicable")
        self.assertIsNone(client.delegation_observation()["counts"])

    def test_delegation_observation_reports_local_send_failures_not_acknowledgements(self):
        class FailingTransport(MemoryTransport):
            fail_type = None
            def send(self, message):
                if json.loads(message)["type"] == self.fail_type:
                    raise OSError("private-transport-error")
                super().send(message)
        t = FailingTransport([{"type": "session.started", "session": {"id": "mock"}}])
        ai = OpenAILiveAdapter(t); ai.start(backend_model="fixture"); ai.receive()
        ai.reception_proposal = lambda *_: {"status": "applied"}
        def put(event): t.events.append(event); ai.receive()
        def response(event): put({"type": "response.event", "delegation_id": "d", "event": event})
        put({"type": "session.delegation.created", "delegation": {"id": "d", "target": "responses"}})
        response({"type": "response.created", "response": {"id": "r"}})
        args = dict(field="name", operation="set", value="A", revision=0, evidence="A")
        t.fail_type = "response.item.create"
        with self.assertRaises(OSError):
            response({"type": "response.output_item.done", "item": {"type": "function_call", "call_id": "c",
                     "name": "propose_reception_update", "arguments": json.dumps(args)}})
        t.fail_type = "response.create"
        with self.assertRaises(OSError):
            response({"type": "response.completed", "response": {"id": "r"}})
        snapshot = ai.delegation_observation(); counts = snapshot["counts"]
        self.assertEqual((counts["receipt_sent"], counts["receipt_send_failed"]), (0, 1))
        self.assertEqual((counts["continuation_sent"], counts["continuation_send_failed"]), (0, 1))
        self.assertNotIn("private-transport-error", json.dumps(snapshot))

    def test_pending_deadline_rejects_before_late_match_can_apply(self):
        t = MemoryTransport([{"type": "session.started", "session": {"id": "mock"}}])
        ai = OpenAILiveAdapter(t)
        now, ready, calls = [100.0], [False], []
        def proposal(d, c, a):
            calls.append(c)
            return {"status": "applied" if ready[0] else "pending", "revision": 0, "fields": {}, "candidates": []}
        ai.reception_proposal = proposal
        with patch("voice_ai.time.monotonic", side_effect=lambda: now[0]):
            ai.start(backend_model="backend-fixture"); ai.receive()
            def put(event): t.events.append(event); ai.receive()
            def response(event): put({"type": "response.event", "delegation_id": "d", "event": event})
            put({"type": "session.delegation.created", "delegation": {"id": "d", "target": "responses"}})
            response({"type": "response.created", "response": {"id": "r"}})
            args = {"field": "name", "operation": "set", "value": "青木", "revision": 0, "evidence": "青木です"}
            response({"type": "response.output_item.done", "item": {"type": "function_call", "call_id": "c",
                      "name": "propose_reception_update", "arguments": json.dumps(args)}})
            response({"type": "response.completed", "response": {"id": "r"}})
            before = len(calls)
            ready[0], now[0] = True, 102.0
            with self.assertRaises(TimeoutError): ai.receive()
            self.assertEqual(len(calls), before)
            output = next(x for x in t.sent if x["type"] == "response.item.create")
            self.assertEqual(json.loads(output["item"]["output"])["reason"], "caller evidence timeout")
            self.assertEqual([x["type"] for x in t.sent].count("response.create"), 1)
            self.assertEqual(ai.delegation_observation()["rejections"]["evidence_missing"], 1)

    def test_all_delegations_wait_for_pending_before_continuation(self):
        t = MemoryTransport([{"type": "session.started", "session": {"id": "mock"}}])
        ai = OpenAILiveAdapter(t)
        ready = [False]
        ai.reception_proposal = lambda d, c, a: {"status": "applied" if c == "immediate" or ready[0] else "pending"}
        ai.start(backend_model="backend-fixture"); ai.receive()
        def put(event): t.events.append(event); ai.receive()
        def response(d, event): put({"type": "response.event", "delegation_id": d, "event": event})
        args = {"field": "name", "operation": "set", "value": "青木", "revision": 0, "evidence": "青木です"}
        for d, call in (("a", "pending"), ("b", "immediate")):
            put({"type": "session.delegation.created", "delegation": {"id": d, "target": "responses"}})
            response(d, {"type": "response.created", "response": {"id": "r" + d}})
            response(d, {"type": "response.output_item.done", "item": {"type": "function_call", "call_id": call,
                         "name": "propose_reception_update", "arguments": json.dumps(args)}})
            response(d, {"type": "response.completed", "response": {"id": "r" + d}})
        self.assertFalse(any(event["type"] == "response.create" for event in t.sent))
        ready[0] = True
        put({"type": "session.output_audio.delta", "delta": base64.b64encode(b"\xff").decode()})
        # One continuation at a time: b's follows once a's backend response starts.
        self.assertEqual([event["type"] for event in t.sent].count("response.create"), 1)
        response("a", {"type": "response.created", "response": {"id": "ra-continued"}})
        put({"type": "session.output_audio.delta", "delta": base64.b64encode(b"\xff").decode()})
        types = [event["type"] for event in t.sent]
        self.assertEqual(types.count("response.item.create"), 2)
        self.assertEqual(types.count("response.create"), 2)
        self.assertLess(max(i for i, kind in enumerate(types) if kind == "response.item.create"),
                        min(i for i, kind in enumerate(types) if kind == "response.create"))
        continuations = [event for event in t.sent if event['type'] == 'response.create']
        for index, other in enumerate(('one', 'one')):
            # A fatal rejection (the session's account): the reception stops.
            t.events.append({'type': 'error', 'error': {'type': 'authentication_error',
                                                        'client_event_id': continuations[index]['event_id']}})
            with self.assertRaises(RuntimeError) as caught: ai.receive()
            context = caught.exception._denwamate_receive_diagnostic['continuation_context']
            self.assertEqual((context['trigger'], context['local_results'], context['result_classes'],
                              context['other_observed_responses'], context['pending_outputs'],
                              context['prior_continuations']),
                             ('pending_retry', 'all_sent', 'applied', other, 'none', 'none' if index == 0 else 'one'))

    def test_pending_tool_capacity_and_gate_resolve_once_without_continuation(self):
        from voice_ai import PENDING_RECEPTION_LIMIT
        t = MemoryTransport([{"type": "session.started", "session": {"id": "mock"}}])
        ai = OpenAILiveAdapter(t)
        ai.reception_proposal = lambda d, c, a: {"status": "pending", "revision": a["revision"], "fields": {}, "candidates": []}
        ai.start(backend_model="backend-fixture"); ai.receive()
        def put(event): t.events.append(event); ai.receive()
        def response(event): put({"type": "response.event", "delegation_id": "d", "event": event})
        put({"type": "session.delegation.created", "delegation": {"id": "d", "target": "responses"}})
        response({"type": "response.created", "response": {"id": "r"}})
        args = {"field": "name", "operation": "set", "value": "青木", "revision": 0, "evidence": "青木です"}
        for i in range(PENDING_RECEPTION_LIMIT + 1):
            response({"type": "response.output_item.done", "item": {"type": "function_call", "call_id": f"c{i}",
                      "name": "propose_reception_update", "arguments": json.dumps(args)}})
        response({"type": "response.completed", "response": {"id": "r", "output": []}})
        output = [x for x in t.sent if x["type"] == "response.item.create"]
        self.assertEqual(len(output), 1)
        self.assertEqual(json.loads(output[0]["item"]["output"])["reason"], "pending capacity exceeded")
        self.assertEqual(len(ai._pending_reception), PENDING_RECEPTION_LIMIT)
        self.assertFalse(any(x["type"] == "response.create" for x in t.sent))
        ai.stop_audio(); ai.stop_audio()
        output = [x for x in t.sent if x["type"] == "response.item.create"]
        self.assertEqual(len(output), PENDING_RECEPTION_LIMIT + 1)
        self.assertEqual(len({x["item"]["call_id"] for x in output}), len(output))
        self.assertTrue(all(json.loads(x["item"]["output"])["status"] == "rejected" for x in output))
        self.assertFalse(ai._pending_reception)
        self.assertFalse(any(x["type"] == "response.create" for x in t.sent))

    def test_deferred_media_gate_retires_pending_before_session_close(self):
        t = MemoryTransport([{"type": "session.started", "session": {"id": "mock"}}])
        ai = OpenAILiveAdapter(t)
        ai.reception_proposal = lambda d, c, a: {"status": "pending", "revision": 0, "fields": {}, "candidates": []}
        ai.start(backend_model="backend-fixture"); ai.receive()
        def put(event): t.events.append(event); ai.receive()
        def response(event): put({"type": "response.event", "delegation_id": "deferred-gate", "event": event})
        put({"type": "session.delegation.created", "delegation": {"id": "deferred-gate", "target": "responses"}})
        response({"type": "response.created", "response": {"id": "deferred-response"}})
        args = dict(field="name", operation="set", value="青木", revision=0, evidence="青木です")
        response({"type": "response.output_item.done", "item": {"type": "function_call", "call_id": "deferred-call",
                  "name": "propose_reception_update", "arguments": json.dumps(args)}})
        response({"type": "response.completed", "response": {"id": "deferred-response"}})
        sent_before_gate = list(t.sent)
        ai.stop_audio(resolve_pending=False)
        self.assertFalse(ai.audio_enabled)
        self.assertFalse(ai.append_audio(bytes(320)))
        self.assertEqual(t.sent, sent_before_gate)  # No callback, result send or close under the route lock.
        self.assertEqual(len(ai._pending_reception), 1)
        t.events.append({"type": "session.closed"})
        self.assertTrue(ai.close())
        self.assertFalse(ai._pending_reception)
        outputs = [event for event in t.sent if event["type"] == "response.item.create"]
        self.assertEqual(len(outputs), 1)
        self.assertEqual(json.loads(outputs[0]["item"]["output"])["reason"], "AI segment retired")
        self.assertEqual([event["type"] for event in t.sent[-2:]], ["response.item.create", "session.close"])
        self.assertFalse(any(event["type"] == "response.create" for event in t.sent))
        self.assertTrue(t.closed)

    def test_responses_completed_items_only_duplicate_parallel_and_invalid_boundaries(self):
        t = MemoryTransport([{"type": "session.started", "session": {"id": "mock"}}])
        ai = OpenAILiveAdapter(t)
        calls = []
        ai.reception_proposal = lambda d, c, a: calls.append((d, c, a)) or {"status": "applied", "revision": 1}
        ai.start(model="voice-fixture", backend_model="backend-fixture")
        ai.receive()
        self.assertEqual(t.sent[0]["session"]["delegation"]["responses"]["model"], "backend-fixture")
        self.assertNotEqual(t.sent[0]["session"]["model"], t.sent[0]["session"]["delegation"]["responses"]["model"])
        def put(event): t.events.append(event); ai.receive()
        def response(d, item): put({"type": "response.event", "delegation_id": d, "event": item})
        for d in ("d1", "d2"):
            put({"type": "session.delegation.created", "delegation": {"id": d, "target": "responses"}})
            response(d, {"type": "response.created", "response": {"id": "r" + d}})
        args = {"field": "name", "operation": "set", "value": "青木", "revision": 0, "evidence": "青木です"}
        item = {"type": "function_call", "call_id": "c1", "name": "propose_reception_update", "arguments": json.dumps(args)}
        response("d1", {"type": "response.function_call_arguments.done", "arguments": json.dumps(args)})
        self.assertEqual(calls, [])
        response("d1", {"type": "response.output_item.done", "item": item})
        response("d1", {"type": "response.output_item.done", "item": item})
        response("d2", {"type": "response.output_item.done", "item": {**item, "call_id": "c2", "arguments": "{"}})
        response("d2", {"type": "response.output_item.done", "item": {**item, "call_id": "c3", "name": "other"}})
        self.assertEqual(len(calls), 1)
        outputs = [e for e in t.sent if e["type"] == "response.item.create"]
        self.assertEqual([x["item"]["call_id"] for x in outputs], ["c1", "c2", "c3"])
        self.assertEqual(json.loads(outputs[1]["item"]["output"])["status"], "rejected")
        self.assertEqual(json.loads(outputs[2]["item"]["output"])["reason"], "unknown function")
        response("d1", {"type": "response.completed", "response": {"id": "rd1", "output": [], "usage": {"input_tokens": 7}}})
        response("d2", {"type": "response.completed", "response": {"id": "rd2", "output": []}})
        # One continuation at a time: d2's waits until the backend starts
        # responding to d1's (an accepted response.create is not repeated).
        self.assertEqual([e["type"] for e in t.sent].count("response.create"), 1)
        self.assertEqual(ai.backend_usage[0]["usage"], {"input_tokens": 7})
        # A completed empty response never manufactures a call or continuation.
        response("d1", {"type": "response.created", "response": {"id": "empty"}})
        response("d1", {"type": "response.completed", "response": {"id": "empty", "output": []}})
        self.assertEqual(len(calls), 1)
        self.assertEqual([e["type"] for e in t.sent].count("response.create"), 2)
        put({"type": "session.delegation.created", "delegation": {"id": "ambiguous", "target": "responses"}})
        response("ambiguous", {"type": "response.created", "response": {"id": "overlap-a"}})
        response("ambiguous", {"type": "response.created", "response": {"id": "overlap-b"}})
        response("ambiguous", {"type": "response.output_item.done", "item": {**item, "call_id": "overlap-call"}})
        self.assertEqual(ai.live_errors[-1]['branch'], 'backend_call_untracked')
        self.assertEqual(json.loads(t.sent[-1]['item']['output'])['reason'], 'untracked function call')
        ai.stop_audio()
        response("ambiguous", {"type": "response.completed", "response": {"id": "overlap-a", "usage": {"output_tokens": 2}}})
        self.assertEqual(len(calls), 1)
        self.assertEqual([e["type"] for e in t.sent].count("response.create"), 2)
        self.assertIn("quarantined ambiguous delegation", ai.delegation_diagnostics)
        self.assertEqual(ai.backend_usage[-1]["usage"], {"output_tokens": 2})
        response("d1", {"type": "response.created", "response": {"id": "late"}})
        ai.stop_audio()
        response("d1", {"type": "response.output_item.done", "item": {**item, "call_id": "late-call"}})
        self.assertEqual(len(calls), 1)
        self.assertIn("late function call from retired AI segment", ai.delegation_diagnostics)

    def test_invalid_reception_arguments_then_corrected_response_recovers(self):
        t = MemoryTransport([{"type": "session.started", "session": {"id": "fixture"}}])
        ai = OpenAILiveAdapter(t)
        calls = []
        ai.reception_proposal = lambda d, c, a: calls.append((d, c, a)) or {"status": "applied", "revision": 1}
        ai.start(model="gpt-live-1", voice="harema", backend_model="gpt-6-luna", live_greeting=True)
        ai.receive()
        def put(event): t.events.append(event); ai.receive()
        def response(event): put({"type": "response.event", "delegation_id": "d", "event": event})
        put({"type": "session.delegation.created", "delegation": {"id": "d", "target": "responses"}})
        response({"type": "response.created", "response": {"id": "invalid"}})
        response({"type": "response.output_item.done", "item": {"type": "function_call", "call_id": "bad",
                  "name": "propose_reception_update", "arguments": "{"}})
        self.assertEqual(calls, [])
        response({"type": "response.completed", "response": {"id": "invalid", "output": []}})
        # A syntactically valid JSON string may contain an escaped lone
        # surrogate, which the Rust UTF-8 protocol cannot represent.
        for field in ("value", "evidence", "question"):
            response_id, call_id = "invalid-unicode-" + field, "bad-unicode-" + field
            response({"type": "response.created", "response": {"id": response_id}})
            malformed = dict(field="name", operation="set", value="青木", revision=0, evidence="青木です", question="")
            malformed[field] = "\ud800"
            response({"type": "response.output_item.done", "item": {"type": "function_call", "call_id": call_id,
                      "name": "propose_reception_update", "arguments": json.dumps(malformed)}})
            self.assertEqual(calls, [])
            response({"type": "response.completed", "response": {"id": response_id, "output": []}})
        response({"type": "response.created", "response": {"id": "retry"}})
        args = dict(field="name", operation="set", value="青木", revision=0, evidence="青木です", question="")
        response({"type": "response.output_item.done", "item": {"type": "function_call", "call_id": "good",
                  "name": "propose_reception_update", "arguments": json.dumps(args, ensure_ascii=False)}})
        response({"type": "response.completed", "response": {"id": "retry", "output": []}})
        outputs = [event["item"] for event in t.sent if event["type"] == "response.item.create"]
        invalid = {"status": "rejected", "reason": "invalid arguments"}
        self.assertEqual([(item["call_id"], json.loads(item["output"])) for item in outputs],
                         [("bad", invalid)] + [("bad-unicode-" + field, invalid) for field in ("value", "evidence", "question")] +
                         [("good", {"status": "applied", "revision": 1})])
        self.assertEqual(calls, [("d", "good", args)])
        self.assertEqual(sum(event["type"] == "response.create" for event in t.sent), 5)
        observation = ai.delegation_observation()
        self.assertEqual(observation["rejections"]["invalid_arguments"], 4)
        self.assertEqual((observation["counts"]["proposal_applied"], observation["counts"]["receipt_sent"]), (1, 5))

    def test_reception_callback_decode_failure_gates_media_without_false_rejection(self):
        import time
        from poc_server import LiveMediaPeer
        t = MemoryTransport([{"type": "session.started", "session": {"id": "fixture"}}])
        peer = LiveMediaPeer(transport_factory=lambda: t, backend_model="gpt-6-luna")
        try:
            def fail(*_):
                raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "synthetic reply")
            peer.ai.reception_proposal = fail
            args = dict(field="name", operation="set", value="青木", revision=0, evidence="青木です", question="")
            t.events.extend([
                {"type": "session.delegation.created", "delegation": {"id": "d", "target": "responses"}},
                {"type": "response.event", "delegation_id": "d", "event": {"type": "response.created", "response": {"id": "r"}}},
                {"type": "response.event", "delegation_id": "d", "event": {"type": "response.output_item.done", "item": {
                    "type": "function_call", "call_id": "c", "name": "propose_reception_update",
                    "arguments": json.dumps(args, ensure_ascii=False)}}},
            ])
            deadline = time.monotonic() + 3
            while not any(event["type"] == "response.item.create" for event in t.sent) and time.monotonic() < deadline:
                time.sleep(.01)
            # The backend is answered (result unknown, check again) instead of
            # being left waiting, and the call goes on.
            self.assertTrue(peer.active)
            self.assertIsNone(peer.first_route_fault)
            self.assertEqual(peer.ai.live_errors[0]["branch"], "unknown")
            self.assertEqual(peer.ai.delegation_observation()["rejections"]["invalid_arguments"], 0)
            output = [json.loads(event["item"]["output"]) for event in t.sent if event["type"] == "response.item.create"]
            self.assertEqual([(o["status"], o["reason"], o["retry_required"]) for o in output],
                             [("unknown", "reception result unknown", True)])
            self.assertFalse(any(event["type"] == "response.create" for event in t.sent))
        finally:
            peer.close()

    def test_reception_processing_timeouts_gate_without_treating_empty_polls_as_faults(self):
        import time
        from poc_server import LiveMediaPeer
        private = 'synthetic-private-processing-timeout'
        for stage in ('proposal', 'pending-retry', 'receipt-send'):
            with self.subTest(stage=stage):
                empty_poll = threading.Event()
                class TimeoutTransport(MemoryTransport):
                    def recv(self, timeout):
                        if not self.events:
                            empty_poll.set()
                        return super().recv(timeout)
                    def send(self, message):
                        kind = json.loads(message)['type']
                        if stage == 'receipt-send' and kind == 'response.item.create':
                            raise TimeoutError(private)
                        super().send(message)
                        if kind == 'session.close':
                            self.events.append({'type': 'session.closed', 'usage': {'seconds': 16}})
                t = TimeoutTransport([{'type': 'session.started', 'session': {'id': 'fixture'}}])
                peer = LiveMediaPeer(transport_factory=lambda: t, backend_model='gpt-6-luna')
                try:
                    self.assertTrue(empty_poll.wait(1))
                    self.assertTrue(peer.active)
                    self.assertTrue(peer.ai.audio_enabled)
                    self.assertIsNone(peer.first_route_fault)
                    calls = []
                    def proposal(*_):
                        calls.append(True)
                        if stage == 'receipt-send':
                            return {'status': 'applied'}
                        if stage == 'pending-retry' and len(calls) == 1:
                            return {'status': 'pending'}
                        raise TimeoutError(private)
                    peer.ai.reception_proposal = proposal
                    args = dict(field='name', operation='set', value='青木', revision=0,
                                evidence='青木です', question='')
                    t.events.extend([
                        {'type': 'session.delegation.created', 'delegation': {'id': 'd', 'target': 'responses'}},
                        {'type': 'response.event', 'delegation_id': 'd', 'event': {
                            'type': 'response.created', 'response': {'id': 'r'}}},
                        {'type': 'response.event', 'delegation_id': 'd', 'event': {
                            'type': 'response.output_item.done', 'item': {'type': 'function_call', 'call_id': 'c',
                            'name': 'propose_reception_update', 'arguments': json.dumps(args)}}},
                        {'type': 'response.event', 'delegation_id': 'd', 'event': {
                            'type': 'response.completed', 'response': {'id': 'r', 'usage': {'input_tokens': 11}}}},
                    ])
                    deadline = time.monotonic() + 3
                    while not peer.ai.live_errors and time.monotonic() < deadline:
                        time.sleep(.01)
                    # A timed-out step loses that step, not the call.
                    self.assertTrue(peer.active)
                    self.assertIsNone(peer.first_route_fault)
                    self.assertNotIn(private, json.dumps(peer.ai.live_errors))
                    self.assertEqual(peer.ai.delegation_observation()['rejections']['invalid_arguments'], 0)
                    outputs = [json.loads(event['item']['output']) for event in t.sent
                               if event['type'] == 'response.item.create']
                    if stage == 'receipt-send':
                        self.assertEqual(outputs, [])  # the send itself timed out
                    else:
                        # The backend is answered (result unknown) and continued.
                        self.assertEqual([o['reason'] for o in outputs], ['reception result unknown'])
                        deadline = time.monotonic() + 3
                        while (not any(event['type'] == 'response.create' for event in t.sent) and
                               time.monotonic() < deadline):
                            time.sleep(.01)
                        self.assertEqual(sum(event['type'] == 'response.create' for event in t.sent), 1)
                finally:
                    peer.close()
                self.assertTrue(peer.ai.finalized)
                self.assertEqual(peer.ai.usage_seconds, 16)
                self.assertFalse(peer.ai._pending_reception)

    def test_backend_charge_permission_is_explicit_and_client_mode_remains_unconnected(self):
        import live_trial
        connector = Mock()
        argv = ["--live", "--media", "incoming", "--model", "voice", "--voice", "v", "--max-elapsed", "2",
                "--max-usage-seconds", "1", "--budget-condition", "chosen", "--key-stdin", "--backend-model", "backend"]
        with self.assertRaises(ValueError):
            live_trial.run(live_trial.parser().parse_args(argv), connector=connector, stdin=io.StringIO("fixture\n"))
        connector.assert_not_called()
        ai = OpenAILiveAdapter(MemoryTransport([])); ai.start()
        self.assertEqual(ai.delegation_mode, "client")
        self.assertEqual(ai.transport.sent[0]["session"]["delegation"], {"type": "client"})

    def test_responses_delegation_is_not_accepted_before_session_started(self):
        for event in ({"type": "session.delegation.created", "delegation": {"id": "early", "target": "responses"}},
                      {"type": "response.event", "delegation_id": "early", "event": {"type": "response.created", "response": {"id": "r"}}}):
            with self.subTest(event=event):
                ai = OpenAILiveAdapter(MemoryTransport([event]))
                ai.start(backend_model="backend-fixture")
                with self.assertRaisesRegex(RuntimeError, "before session.started"): ai.receive()
                self.assertEqual(ai.delegations, {})
                self.assertEqual([item["type"] for item in ai.transport.sent], ["session.start"])
    def test_startup_order_format_and_local_audio_gate(self):
        t = MemoryTransport([{"type": "session.started", "session": {"id": "mock_1"}},
                             {"type": "session.output_audio.delta", "delta": base64.b64encode(b"\x80\xff").decode()}])
        ai = OpenAILiveAdapter(t)
        self.assertFalse(ai.append_audio(b"\x00\x00"))
        ai.start()
        self.assertEqual(t.sent[0]["type"], "session.start")
        self.assertEqual(t.sent[0]["session"]["audio"]["format"], {"type": "audio/pcmu", "rate": 8000})
        self.assertFalse(t.sent[0]["session"]["store"])
        self.assertFalse(ai.append_audio(b"\x00\x00"))
        self.assertEqual(ai.receive().kind, "started")
        self.assertTrue(ai.append_audio(struct.pack("<hh", 0, 10000)))
        self.assertEqual(t.sent[-1]["type"], "session.input_audio.append")
        self.assertEqual(len(base64.b64decode(t.sent[-1]["audio"])), 2)
        ai.stop_audio()
        self.assertFalse(ai.append_audio(b"\x00\x00"))
        self.assertEqual(ai.receive().audio, b"")

    def test_instruction_repair_ack_does_not_resume_audio_or_prove_playback(self):
        t = MemoryTransport([{"type": "session.started", "session": {"id": "mock"}},
                             {"type": "session.instructions.appended", "client_event_id": "repair", "start_ms": 2, "end_ms": 4}])
        ai = OpenAILiveAdapter(t)
        with self.assertRaises(ValueError): ai.append_instructions("repair", "repair")
        ai.start(model="chosen-model", voice="chosen-voice"); ai.receive()
        self.assertEqual(t.sent[0]["session"]["model"], "chosen-model")
        self.assertEqual(t.sent[0]["session"]["audio"]["output"]["voice"], "chosen-voice")
        ai.stop_audio(); ai.append_instructions("repair", "repair")
        self.assertEqual(t.sent[-1], {"type": "session.instructions.append", "event_id": "repair", "delegation_id": None, "content": "repair"})
        acknowledgement = ai.receive()
        self.assertEqual((acknowledgement.kind, acknowledgement.client_event_id, acknowledgement.start_ms, acknowledgement.end_ms),
                         ("instructions_ack", "repair", 2, 4))
        self.assertFalse(ai.audio_enabled)
        self.assertFalse(ai.append_audio(bytes(320)))

    def test_transcript_fragments_keep_original_spaces_and_ai_segment(self):
        events = [{"type": "session.started", "session": {"id": "mock"}}] + [
            {"type": "session.input_transcript.delta", "delta": text, "start_ms": start, "end_ms": start + 100}
            for text, start in [("架空の", 100), (" 青木です", 200)]]
        ai = OpenAILiveAdapter(MemoryTransport(events)); ai.start(); ai.receive()
        ai.stop_audio()
        a, b = ai.receive(), ai.receive()
        self.assertEqual(a.text + b.text, "架空の 青木です")
        self.assertEqual((a.start_ms, b.end_ms), (100, 300))
        self.assertEqual(b.segment, "ai")

    def test_transcript_snapshot_preserves_speakers_timing_order_and_gate_observation(self):
        events = [{"type": "session.started", "session": {"id": "provider-original"}},
                  {"type": "session.input_transcript.delta", "delta": " 架空の ", "start_ms": 200, "end_ms": 300},
                  {"type": "session.output_transcript.delta", "delta": "はい ", "start_ms": 100, "end_ms": 250},
                  {"type": "session.input_transcript.delta", "delta": " 架空の ", "start_ms": 200, "end_ms": 300},
                  {"type": "session.output_transcript.delta", "delta": " 遅着 ", "start_ms": None, "end_ms": None}]
        ai = OpenAILiveAdapter(MemoryTransport(events)); ai.start(); ai.receive()
        a, b, repeated = ai.receive(), ai.receive(), ai.receive()
        ai.stop_audio()
        late = ai.receive()
        snapshot = ai.transcript_snapshot()
        self.assertEqual([part["text"] for part in snapshot], [" 架空の ", "はい ", " 架空の ", " 遅着 "])
        self.assertEqual([part["speaker"] for part in snapshot], ["caller", "assistant", "caller", "assistant"])
        self.assertEqual([(part["start_ms"], part["end_ms"]) for part in snapshot],
                         [(200, 300), (100, 250), (200, 300), (None, None)])
        self.assertEqual([part["arrival_sequence"] for part in snapshot], [1, 2, 3, 4])
        self.assertEqual([part["received_after_gate"] for part in snapshot], [False, False, False, True])
        self.assertTrue(all(part["segment"] == "ai" and part["ai_segment_id"] == ai.ai_segment_id and
                            part["live_session_id"] == "provider-original" for part in snapshot))
        self.assertEqual((a.kind, b.kind, repeated.kind, late.segment),
                         ("caller_text", "assistant_text", "caller_text", "ai"))
        a.text = "changed event"
        self.assertEqual(snapshot[0]["text"], " 架空の ")
        snapshot[1]["text"] = "changed snapshot"
        self.assertEqual(b.text, "はい ")
        self.assertEqual(ai.transcript_snapshot()[1]["text"], "はい ")

    def test_transcript_snapshot_retains_bounded_window_without_resetting_arrival_order(self):
        events = [{"type": "session.started", "session": {"id": "mock"}}] + [
            {"type": "session.input_transcript.delta", "delta": "same", "start_ms": 0, "end_ms": 1}
            for _ in range(102)]
        ai = OpenAILiveAdapter(MemoryTransport(events)); ai.start(); ai.receive()
        for _ in range(102):
            ai.receive()
        snapshot = ai.transcript_snapshot()
        self.assertEqual((len(snapshot), ai.transcript_count), (100, 102))
        self.assertEqual([part["arrival_sequence"] for part in snapshot], list(range(3, 103)))
        self.assertTrue(all(part["received_after_gate"] is False for part in snapshot))
        ai.stop_audio()
        ai.transport.events.append({"type": "session.output_transcript.delta", "delta": "late", "start_ms": 0, "end_ms": 1})
        ai.receive()
        visible = ai.visible_transcript_view()
        self.assertEqual(visible["fragments"], snapshot)
        self.assertEqual((len(visible["fragments"]), visible["capacity"], visible["late_count"]), (100, 100, 1))
        self.assertEqual(ai.transcript_snapshot()[-1]["text"], "late")

    def transcript_console(self, ai):
        """Use the real incoming public projection without starting any server."""
        from incoming_trial import IncomingConsole
        from types import SimpleNamespace
        console = object.__new__(IncomingConsole)
        console.lock, console.action_lock = threading.RLock(), threading.Lock()
        console.call, console.endpoint = None, None
        console.closed, console.cancel = False, threading.Event()
        console.resources = {"ai": SimpleNamespace(ai=ai, completion_observation=lambda: {
            'live_input_voiced_frames': 0, 'live_input_last_voiced': None})}
        console.technology, console.live_mode = "Local", True
        console.connector_kind, console.local_caller_enabled = "injected-test", True
        console.call_record_id, console.generation, console.transcript_generation = "fixture-call", 17, 17
        console.transcript_admitted, console.backend_model = True, None
        console.reception_snapshot, console.summary = None, None
        console.history_save = 'not-attempted'  # IncomingConsole's initial public state.
        console.reception_closing, console.no_response = 'idle', {}
        return console

    def test_public_transcript_freeze_survives_late_ring_eviction_and_clear(self):
        from poc_server import Console
        from reception_history import TranscriptArchive
        import time
        import uuid
        transport = MemoryTransport([{"type": "session.started", "session": {"id": "fixture-session"}}])
        ai = OpenAILiveAdapter(transport); ai.start(); ai.receive()
        test_root = Path(os.environ.get('DENWAMATE_PRIVATE', '/home/user/_temp/DenwaMate')) / 'runs/reception-handling-ui'
        test_root.mkdir(parents=True, exist_ok=True, mode=0o700)
        temporary = tempfile.TemporaryDirectory(prefix='transcript-freeze-', dir=test_root)
        self.addCleanup(temporary.cleanup)
        call_id = str(uuid.uuid4())
        archive = TranscriptArchive(Path(temporary.name) / 'private', call_id, 17)
        ai.transcript_archive = archive
        console = self.transcript_console(ai)
        def receive(direction, text, start):
            transport.events.append({"type": f"session.{direction}_transcript.delta", "delta": text,
                                     "start_ms": start, "end_ms": start + 1})
            return ai.receive()
        for direction, text, start in (("input", " 架空 ", 8), ("output", " はい ", 2),
                                       ("input", " 架空 ", 8)):
            receive(direction, text, start)
        with patch.object(Console, "status", side_effect=lambda: {"summary": None, "ai_error": None}):
            before = console.status()["transcript"]
            self.assertEqual([p["text"] for p in before["fragments"]], [" 架空 ", " はい ", " 架空 "])
            ai.stop_audio()
            for i in range(101):
                receive("output" if i % 2 else "input", f" 遅着{i} ", i)
            after = console.status()["transcript"]
            self.assertEqual(after["fragments"], before["fragments"])
            self.assertEqual((after["received_count"], after["late_count"], after["capacity"]), (104, 101, 100))
            raw = ai.transcript_snapshot()
            self.assertEqual(len(raw), 100)
            self.assertEqual([p["arrival_sequence"] for p in raw], list(range(5, 105)))
            self.assertTrue(all(p["received_after_gate"] for p in raw))
            self.assertEqual(raw[-1]["text"], " 遅着100 ")
            self.assertEqual((raw[-1]["start_ms"], raw[-1]["end_ms"]), (100, 101))
            after["fragments"][0]["text"] = "changed detached copy"
            self.assertEqual(console.status()["transcript"]["fragments"], before["fragments"])
            console.clear_transcript({"call_record_id": "fixture-call", "connection_generation": 17})
            self.assertEqual(ai.transcript_snapshot(), [])
            self.assertEqual(console.status()["transcript"]["fragments"], [])
            receive("output", " 消去後の遅着 ", 200)
            self.assertEqual([p["text"] for p in ai.transcript_snapshot()], [" 消去後の遅着 "])
            self.assertEqual(console.status()["transcript"]["fragments"], [])
            transport.events.append({"type": "session.closed"})
            self.assertTrue(ai.close())
            final = console.status()["transcript"]
            self.assertEqual((final["fragments"], final["late_count"], final["revision"]), ([], 102, 1))
            archive.finish(True, ai.transcript_count)
            saved = TranscriptArchive.read(Path(temporary.name) / 'private', call_id)
            self.assertEqual(saved['status'], 'saved')
            self.assertEqual(len(saved['fragments']), 105)
            self.assertEqual(saved['fragments'][0]['text'], ' 架空 ')
            self.assertEqual(saved['fragments'][-1]['text'], ' 消去後の遅着 ')
            self.assertTrue(saved['fragments'][-1]['received_after_gate'])

        # A stalled disk and a full bounded queue must not block the local
        # audio gate or be reported as a successfully saved transcript.
        with patch.object(TranscriptArchive, 'QUEUE_CAPACITY', 1):
            slow_archive = TranscriptArchive(Path(temporary.name) / 'private', str(uuid.uuid4()), 18)
        slow_transport = MemoryTransport([{'type': 'session.started', 'session': {'id': 'slow-fixture'}}])
        slow_ai = OpenAILiveAdapter(slow_transport); slow_ai.start(); slow_ai.receive()
        slow_ai.transcript_archive = slow_archive
        entered, release = threading.Event(), threading.Event()
        real_write = slow_archive._write
        def slow_write(item):
            entered.set()
            if not release.wait(5): raise OSError('fixture disk timeout')
            real_write(item)
        try:
            with patch.object(slow_archive, '_write', side_effect=slow_write):
                for index in range(3):
                    slow_transport.events.append({'type': 'session.input_transcript.delta', 'delta': f'{index}',
                                                  'start_ms': index, 'end_ms': index + 1})
                    slow_ai.receive()
                    if index == 0: self.assertTrue(entered.wait(2))
                self.assertEqual(slow_archive.status, 'failed')
                before_gate = time.monotonic(); slow_ai.stop_audio()
                self.assertLess(time.monotonic() - before_gate, 0.25)
                before_finish = time.monotonic(); slow_archive.finish(False, slow_ai.transcript_count)
                self.assertLess(time.monotonic() - before_finish, 3.5)
                release.set(); slow_archive.worker.join(3)
                self.assertFalse(slow_archive.worker.is_alive())
                self.assertEqual(slow_archive.status, 'failed')
                self.assertEqual(TranscriptArchive.read(Path(temporary.name) / 'private', slow_archive.call_record_id)['status'], 'incomplete')
        finally:
            release.set()

    def test_transcript_gate_waits_for_inflight_receive_before_freezing(self):
        from poc_server import Console
        transport = MemoryTransport([{"type": "session.started", "session": {"id": "fixture-session"}}])
        ai = OpenAILiveAdapter(transport); ai.start(); ai.receive()
        console = self.transcript_console(ai)
        transport.events.append({"type": "session.output_transcript.delta", "delta": "受信途中", "start_ms": 1, "end_ms": 2})
        entered, release, gate_started, gate_finished = (threading.Event() for _ in range(4))
        errors, result = [], []
        original_loads = json.loads
        def paused_loads(raw):
            event = original_loads(raw)
            if isinstance(event, dict) and event.get("delta") == "受信途中":
                entered.set()
                if not release.wait(2): raise AssertionError("receive was not released")
            return event
        def run_receive():
            try: result.append(ai.receive())
            except Exception as error: errors.append(error)
        def run_gate():
            gate_started.set()
            try: ai.stop_audio()
            except Exception as error: errors.append(error)
            finally: gate_finished.set()
        receiver, gate = threading.Thread(target=run_receive), threading.Thread(target=run_gate)
        with patch("voice_ai.json.loads", side_effect=paused_loads):
            try:
                receiver.start(); self.assertTrue(entered.wait(2))
                gate.start(); self.assertTrue(gate_started.wait(2))
                gate_finished.wait(0.15)  # Force the old check/append race when the gate is not serialized.
            finally:
                release.set(); receiver.join(2)
                if gate.ident is not None: gate.join(2)
        self.assertFalse(receiver.is_alive() or gate.is_alive())
        self.assertEqual(errors, [])
        self.assertFalse(result[0].received_after_gate)
        for i in range(100):
            transport.events.append({"type": "session.output_transcript.delta", "delta": f"late-{i}", "start_ms": 0, "end_ms": 1})
            ai.receive()
        with patch.object(Console, "status", side_effect=lambda: {"summary": None, "ai_error": None}):
            view = console.status()["transcript"]
        self.assertEqual([p["text"] for p in view["fragments"]], ["受信途中"])
        self.assertEqual(view["late_count"], 100)
        self.assertEqual(len(ai.transcript_snapshot()), 100)

    def test_transcript_clear_waits_for_inflight_receive_without_resurrection(self):
        from poc_server import Console
        transport = MemoryTransport([{"type": "session.started", "session": {"id": "fixture-session"}}])
        ai = OpenAILiveAdapter(transport); ai.start(); ai.receive()
        console = self.transcript_console(ai)
        transport.events.append({"type": "session.input_transcript.delta", "delta": "消去対象", "start_ms": 1, "end_ms": 2})
        entered, release, clear_started, clear_finished = (threading.Event() for _ in range(4))
        errors = []
        original_loads = json.loads
        def paused_loads(raw):
            event = original_loads(raw)
            if isinstance(event, dict) and event.get("delta") == "消去対象":
                entered.set()
                if not release.wait(2): raise AssertionError("receive was not released")
            return event
        def run_receive():
            try: ai.receive()
            except Exception as error: errors.append(error)
        def run_clear():
            clear_started.set()
            try: console.clear_transcript({"call_record_id": "fixture-call", "connection_generation": 17})
            except Exception as error: errors.append(error)
            finally: clear_finished.set()
        receiver, clear = threading.Thread(target=run_receive), threading.Thread(target=run_clear)
        with patch("voice_ai.json.loads", side_effect=paused_loads):
            try:
                receiver.start(); self.assertTrue(entered.wait(2))
                clear.start(); self.assertTrue(clear_started.wait(2))
                clear_finished.wait(0.15)
            finally:
                release.set(); receiver.join(2)
                if clear.ident is not None: clear.join(2)
        self.assertFalse(receiver.is_alive() or clear.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(ai.transcript_snapshot(), [])
        ai.stop_audio()
        with patch.object(Console, "status", side_effect=lambda: {"summary": None, "ai_error": None}):
            self.assertEqual(console.status()["transcript"]["fragments"], [])

    def test_transcript_explicit_clear_preserves_sequence_and_detached_snapshots(self):
        events = [{"type": "session.started", "session": {"id": "mock"}},
                  {"type": "session.input_transcript.delta", "delta": " 同じ ", "start_ms": 2, "end_ms": 3},
                  {"type": "session.input_transcript.delta", "delta": " 同じ ", "start_ms": 1, "end_ms": 2},
                  {"type": "session.output_transcript.delta", "delta": " 新規 ", "start_ms": 4, "end_ms": 5}]
        ai = OpenAILiveAdapter(MemoryTransport(events)); ai.start(); ai.receive(); ai.receive(); ai.receive()
        old = ai.transcript_view()
        ai.clear_transcripts()
        empty = ai.transcript_view()
        self.assertEqual((empty["fragments"], empty["received_count"], empty["revision"]), ([], 2, 1))
        self.assertEqual([p["text"] for p in old["fragments"]], [" 同じ ", " 同じ "])
        ai.receive()
        self.assertEqual([(p["arrival_sequence"], p["text"]) for p in ai.transcript_snapshot()], [(3, " 新規 ")])
        old["fragments"][0]["text"] = "changed"
        self.assertEqual(ai.transcript_view()["fragments"][0]["text"], " 新規 ")

    def test_usage_is_cumulative_and_transport_close_is_not_finalization(self):
        events = [{"type": "session.started", "session": {"id": "mock"}},
                  {"type": "session.usage.updated", "usage": {"seconds": 12}},
                  {"type": "session.usage.updated", "usage": {"seconds": 15}}]
        t = MemoryTransport(events)
        ai = OpenAILiveAdapter(t); ai.start(); ai.receive(); ai.receive(); ai.receive()
        self.assertEqual(ai.usage_seconds, 15)
        self.assertFalse(ai.close(0.02))
        self.assertEqual(ai.state, "finalization-unconfirmed")
        self.assertTrue(t.closed)
        self.assertEqual(t.sent[-1]["type"], "session.close")
        self.assertFalse(ai.close(0.02))
        self.assertEqual([event["type"] for event in t.sent].count("session.close"), 1)

    def test_rejected_commands_and_old_realtime_events_do_not_pass(self):
        for event in [{"type": "session.created"}, {"type": "error", "error": {"code": "invalid_request"}}]:
            ai = OpenAILiveAdapter(MemoryTransport([event])); ai.start()
            with self.assertRaises(RuntimeError): ai.receive()

    def test_malformed_objects_reject_without_losing_prior_cumulative_usage(self):
        for event in (None, [], {"type": "error", "error": None},
                       {"type": "session.usage.updated", "usage": None},
                       {"type": "session.usage.updated", "usage": {"seconds": "bad"}},
                       {"type": "session.usage.updated", "usage": {"seconds": 10**400}},
                       {"type": "session.usage.updated", "usage": {"seconds": 11}}):
            with self.subTest(event=event):
                t = MemoryTransport([{"type": "session.started", "session": {"id": "mock"}},
                                     {"type": "session.usage.updated", "usage": {"seconds": 12}}, event])
                ai = OpenAILiveAdapter(t); ai.start(); ai.receive(); ai.receive()
                # Skipped and recorded during a call, never applied.
                self.assertEqual(ai.receive().kind, 'control')
                self.assertEqual(ai.live_errors[-1]['branch'], 'unknown')
                self.assertEqual(ai.usage_seconds, 12)
                self.assertFalse(ai.close(0.02))
                self.assertEqual(ai.state, "finalization-unconfirmed")
                self.assertTrue(t.closed)

    def test_pcm_alignment_and_g711_roundtrip(self):
        with self.assertRaises(ValueError): encode_ulaw(b"\x00")
        pcm = struct.pack("<hhh", -10000, 0, 10000)
        result = struct.unpack("<hhh", decode_ulaw(encode_ulaw(pcm)))
        self.assertLess(max(abs(a - b) for a, b in zip(result, [-10000, 0, 10000])), 300)

    def test_nonlocal_dialing_is_disabled(self):
        for url in ["wss://api.openai.com/v1/live/sessions", "ws://localhost:80", "ws://example.com/", "ws://127.0.0.1/?key=secret"]:
            with self.assertRaises(ValueError): OpenAILiveAdapter.connect_local(url)

    def test_real_connector_refuses_before_connect_without_explicit_opt_in(self):
        with patch("websockets.sync.client.connect") as connector:
            for opt_in in (False, None, "true", 1):
                with self.subTest(opt_in=opt_in), self.assertRaises(PermissionError):
                    OpenAILiveAdapter.connect_authorized(api_key="sk-synthetic-only", allow_network=opt_in)
            with self.assertRaises(PermissionError):
                OpenAILiveAdapter.connect_authorized(api_key="sk-synthetic-only")
            for key in (None, "", " ", "sk-synthetic\nheader", 123):
                with self.subTest(key_type=type(key).__name__), self.assertRaises(ValueError):
                    OpenAILiveAdapter.connect_authorized(api_key=key, allow_network=True)
            connector.assert_not_called()

    def test_prepared_real_connector_assembly_uses_fake_only_and_preserves_lifecycle(self):
        import ssl
        from live_transport import BoundedWebSocketTransport
        fake = MemoryTransport([
            {"type": "session.started", "session": {"id": "fake_not_OpenAI"}},
            {"type": "session.usage.updated", "usage": {"seconds": 12}},
            {"type": "session.usage.updated", "usage": {"seconds": 15}},
            {"type": "session.closed", "usage": {"seconds": 16}},
        ])
        fake.socket = Mock()
        key = "sk-synthetic-connector-test-only"
        with patch("websockets.sync.client.connect", return_value=fake) as connector:
            ai = OpenAILiveAdapter.connect_authorized(api_key=key, allow_network=True)
            try:
                connector.assert_called_once()
                args, options = connector.call_args
                self.assertEqual(args, ("wss://api.openai.com/v1/live/sessions",))
                self.assertEqual(options["additional_headers"], {"Authorization": "Bearer " + key})
                self.assertTrue(options["ssl"].check_hostname)
                self.assertEqual(options["ssl"].verify_mode, ssl.CERT_REQUIRED)
                self.assertIsNone(options["proxy"])
                self.assertIsNone(options["compression"])
                self.assertEqual((options["open_timeout"], options["close_timeout"]), (5, 1))
                self.assertFalse(options["logger"].propagate)
                self.assertFalse(options["logger"].isEnabledFor(10))
                self.assertIsInstance(ai.transport, BoundedWebSocketTransport)
                self.assertEqual(ai.state, "new")
                self.assertEqual(fake.sent, [])  # A connection isn't session.start.
                self.assertFalse(ai.append_audio(bytes(320)))
                ai.start()
                self.assertFalse(ai.append_audio(bytes(320)))
                self.assertEqual(ai.receive().kind, "started")
                self.assertTrue(ai.append_audio(bytes(320)))
                ai.stop_audio()
                self.assertFalse(ai.append_audio(bytes(320)))
                self.assertTrue(ai.close())
                self.assertEqual(ai.usage_seconds, 16)
                self.assertEqual(ai.state, "closed")
                self.assertEqual([e["type"] for e in fake.sent],
                                 ["session.start", "session.input_audio.append", "session.close"])
                self.assertEqual(fake.sent[0]["session"]["audio"]["format"], {"type": "audio/pcmu", "rate": 8000})
                self.assertFalse(fake.sent[0]["session"]["store"])
                self.assertNotIn(key, json.dumps(fake.sent))
                self.assertFalse(ai.transport.thread.is_alive())
                self.assertTrue(fake.closed)
            finally:
                ai.transport.close()
        fake.socket.shutdown.assert_not_called()

    def test_prepared_real_connector_hides_handshake_error_and_does_not_retry(self):
        key = "sk-synthetic-secret-in-exception"
        with patch("websockets.sync.client.connect", side_effect=OSError("Authorization: Bearer " + key)) as connector:
            with self.assertRaises(RuntimeError) as caught:
                OpenAILiveAdapter.connect_authorized(api_key=key, allow_network=True)
            connector.assert_called_once()
            self.assertNotIn(key, str(caught.exception))
            self.assertIsNone(caught.exception.__cause__)
            self.assertTrue(caught.exception.__suppress_context__)

    def test_startup_failure_classification_is_fixed_bounded_and_secret_free(self):
        key = "sk-synthetic-secret-in-exception"
        class Unprintable(Exception):
            def __str__(self): raise AssertionError("must not stringify")
            def __repr__(self): raise AssertionError("must not repr")
        cases = [
            (TimeoutError(key), "timeout", None),
            (socket.gaierror(key), "dns", None),
            (ssl.SSLError(key), "tls", None),
            (ConnectionRefusedError(key), "connection_refused", None),
            (InvalidStatus(Response(401, key, {})), "http_rejected", 401),
            (InvalidStatus(Response(403, key, {})), "http_rejected", 403),
            (InvalidStatus(Response(True, key, {})), "http_rejected", None),
            (InvalidStatus(Response(600, key, {})), "http_rejected", None),
            (InvalidStatus(Response("401", key, {})), "http_rejected", None),
            (Unprintable(key), "unknown", None),
        ]
        output = io.StringIO()
        handler = logging.StreamHandler(output)
        root = logging.getLogger()
        old_level = root.level
        root.setLevel(logging.DEBUG); root.addHandler(handler)
        try:
            for index, (error, category, status) in enumerate(cases):
                def fail(*_args, **options):
                    options["logger"].debug("Authorization: Bearer %s", key)
                    raise error
                with self.subTest(case=index), patch("websockets.sync.client.connect", side_effect=fail) as connector:
                    with self.assertRaises(RuntimeError) as caught:
                        OpenAILiveAdapter.connect_authorized(api_key=key, allow_network=True)
                    connector.assert_called_once()
                    self.assertIs(type(caught.exception), RuntimeError)
                    self.assertEqual(str(caught.exception), "Live WebSocket connection preparation failed")
                    self.assertIsNone(caught.exception.__cause__)
                    self.assertTrue(caught.exception.__suppress_context__)
                    d = caught.exception.startup_diagnostic
                    self.assertEqual((d["stage"], d["failure"], d["http_status"]), ("connect_attempt", category, status))
                    self.assertIsNone(d["elapsed_seconds"]["ws_established"])
                    self.assertNotIn(key, json.dumps(d))
            self.assertNotIn(key, output.getvalue())
        finally:
            root.removeHandler(handler); root.setLevel(old_level); handler.close()

    def test_startup_stages_and_fallback_boundaries(self):
        from voice_ai import StartupDiagnostics, clean_startup_diagnostic
        trace = StartupDiagnostics()
        trace.mark("connect_attempt"); trace.mark("ws_established")
        ai = OpenAILiveAdapter(MemoryTransport([{"type": "session.started", "session": {"id": "fake"}}]))
        ai.startup_diagnostic = trace
        ai.start()
        self.assertEqual(trace.snapshot()["stage"], "session_start_sent")
        self.assertIsNone(trace.snapshot()["elapsed_seconds"]["session_started"])
        ai.receive()
        d = trace.snapshot()
        self.assertEqual(d["stage"], "session_started")
        self.assertIsNone(d["failure"])
        times = list(d["elapsed_seconds"].values())
        self.assertTrue(all(type(value) in (int, float) and value >= 0 for value in times))
        self.assertEqual(times, sorted(times))

        class BrokenSend(MemoryTransport):
            def send(self, _message): raise TimeoutError("synthetic-secret")
        trace = StartupDiagnostics(); trace.mark("connect_attempt"); trace.mark("ws_established")
        ai = OpenAILiveAdapter(BrokenSend([])); ai.startup_diagnostic = trace
        with self.assertRaises(TimeoutError): ai.start()
        self.assertEqual((trace.snapshot()["stage"], trace.snapshot()["failure"]), ("ws_established", "timeout"))
        self.assertIsNone(trace.snapshot()["elapsed_seconds"]["session_start_sent"])
        trace = StartupDiagnostics(); trace.mark("connect_attempt"); trace.mark("ws_established")
        ai = OpenAILiveAdapter(MemoryTransport([{"type": "error", "error": {"code": "synthetic-secret"}}]))
        ai.startup_diagnostic = trace; ai.start()
        with self.assertRaises(RuntimeError): ai.receive()
        self.assertEqual((trace.snapshot()["stage"], trace.snapshot()["failure"]), ("session_start_sent", "session_rejected"))
        self.assertNotIn("synthetic-secret", json.dumps(trace.snapshot()))
        trace = StartupDiagnostics(); trace.mark("connect_attempt"); trace.mark("ws_established")
        ai = OpenAILiveAdapter(MemoryTransport([None])); ai.startup_diagnostic = trace; ai.start()
        with self.assertRaises(ValueError): ai.receive()
        self.assertEqual((trace.snapshot()["stage"], trace.snapshot()["failure"]), ("session_start_sent", "unknown"))

        raw = {"stage": "session_started", "failure": "http_rejected", "http_status": True,
               "elapsed_seconds": {"connect_attempt": False, "ws_established": float("nan"),
                                   "session_start_sent": 10**400, "session_started": -1}}
        safe = clean_startup_diagnostic(raw)
        self.assertIsNone(safe["http_status"])
        self.assertTrue(all(value is None for value in safe["elapsed_seconds"].values()))
        safe = clean_startup_diagnostic({"stage": "session_started", "failure": "synthetic-secret", "http_status": 401,
            "elapsed_seconds": {"connect_attempt": 0, "ws_established": 2, "session_start_sent": 1, "session_started": float("inf")}})
        self.assertIsNone(safe["failure"]); self.assertIsNone(safe["http_status"])
        self.assertEqual(safe["elapsed_seconds"], {"connect_attempt": 0, "ws_established": 2, "session_start_sent": None, "session_started": None})
        with patch("voice_ai.time.monotonic", side_effect=[10.0, 9.0, float("inf")]):
            trace = StartupDiagnostics()
            trace.mark("connect_attempt"); trace.mark("ws_established"); trace.mark("session_start_sent")
        self.assertIsNone(trace.snapshot()["elapsed_seconds"]["ws_established"])
        self.assertIsNone(trace.snapshot()["elapsed_seconds"]["session_start_sent"])
        with patch("voice_ai.time.monotonic", side_effect=RuntimeError("synthetic-secret")):
            trace = StartupDiagnostics(); trace.mark("connect_attempt"); trace.mark("ws_established")
        self.assertEqual(trace.snapshot()["stage"], "ws_established")
        self.assertTrue(all(value is None for value in trace.snapshot()["elapsed_seconds"].values()))

    def test_websocket_established_but_transport_preparation_failure_is_not_lost(self):
        fake = MemoryTransport([]); fake.socket = Mock()
        with patch("websockets.sync.client.connect", return_value=fake) as connector, \
             patch("live_transport.BoundedWebSocketTransport", side_effect=OSError("synthetic-secret")):
            with self.assertRaises(RuntimeError) as caught:
                OpenAILiveAdapter.connect_authorized(api_key="synthetic-key", allow_network=True)
            connector.assert_called_once()
            self.assertTrue(fake.closed)
            d = caught.exception.startup_diagnostic
            self.assertEqual((d["stage"], d["failure"]), ("ws_established", "unknown"))
            self.assertIsNotNone(d["elapsed_seconds"]["ws_established"])
            self.assertIsNone(d["elapsed_seconds"]["session_start_sent"])

    def test_trial_refuses_incomplete_conditions_before_connector(self):
        import live_trial
        connector = Mock()
        self.assertEqual(live_trial.run(live_trial.parser().parse_args([]), connector=connector)["mode"], "dry-run")
        base = ["--live", "--model", "chosen", "--voice", "chosen", "--max-elapsed", "2",
                "--max-usage-seconds", "1", "--budget-condition", "chosen by user", "--key-stdin"]
        for missing in ("--model", "--voice", "--max-elapsed", "--max-usage-seconds", "--budget-condition", "--key-stdin"):
            args = list(base); index = args.index(missing)
            del args[index:index + (1 if missing == "--key-stdin" else 2)]
            with self.subTest(missing=missing), self.assertRaises(ValueError):
                live_trial.run(live_trial.parser().parse_args(args), connector=connector, stdin=io.StringIO("synthetic-key\n"))
        connector.assert_not_called()

    def test_trial_whole_runner_on_loopback_only_and_finalization(self):
        import live_trial
        import poc_server
        from live_transport import BoundedWebSocketTransport
        for limit_usage in (False, True):
            with self.subTest(limit_usage=limit_usage):
                server = poc_server.LoopbackLiveServer()
                original = server.engine.send
                def inject_usage(message):
                    original(message)
                    if limit_usage and json.loads(message)["type"] == "session.input_audio.append":
                        server.engine.emit({"type": "session.usage.updated", "usage": {"seconds": 1}})
                server.engine.send = inject_usage
                calls = []
                def loopback(**kwargs):
                    calls.append(kwargs)
                    ai = OpenAILiveAdapter.connect_local(f"ws://127.0.0.1:{server.port}/v1/live/sessions")
                    ai.transport = BoundedWebSocketTransport(ai.transport)
                    return ai
                args = live_trial.parser().parse_args(["--live", "--model", "chosen-model", "--voice", "chosen-voice",
                    "--max-elapsed", "2", "--max-usage-seconds", "1", "--budget-condition", "chosen", "--key-stdin"])
                try:
                    result = live_trial.run(args, connector=loopback, stdin=io.StringIO("synthetic-only\n"))
                    self.assertEqual(len(calls), 1)
                    self.assertEqual(result["reason"], "usage-limit" if limit_usage else "elapsed-limit")
                    self.assertEqual(result["finalization"], "closed")
                    self.assertGreater(len(server.engine.inputs), 0)
                    self.assertEqual(server.commands[0], "session.start")
                    self.assertEqual(server.commands[-1], "session.close")
                    self.assertNotIn("synthetic-only", json.dumps(result))
                    self.assertFalse(result["monetary_cap_guaranteed"])
                finally:
                    server.close()

    def test_trial_key_file_permissions_and_unconfirmed_close(self):
        import check_poc
        import live_trial
        import poc_server
        from live_transport import BoundedWebSocketTransport
        runs = check_poc.PRIVATE / "runs"; runs.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="trial-", dir=runs) as directory:
            key = Path(directory) / "key"; key.write_text("synthetic-only\n"); key.chmod(0o644)
            args = live_trial.parser().parse_args(["--live", "--model", "model", "--voice", "voice", "--max-elapsed", "1.2",
                "--max-usage-seconds", "1", "--budget-condition", "chosen", "--key-file", str(key)])
            connector = Mock()
            with self.assertRaises(ValueError): live_trial.run(args, connector=connector)
            connector.assert_not_called()
            key.chmod(0o600)
            server = poc_server.LoopbackLiveServer()
            original = server.engine.send
            def no_final(message):
                if json.loads(message)["type"] == "session.close":
                    server.engine.stop.set()
                    server.engine.emit({"type": "session.usage.updated", "usage": {"seconds": 0.7}})
                else:
                    original(message)
            server.engine.send = no_final
            def local(**kwargs):
                self.assertEqual(kwargs["api_key"], "synthetic-only")
                ai = OpenAILiveAdapter.connect_local(f"ws://127.0.0.1:{server.port}/v1/live/sessions")
                ai.transport = BoundedWebSocketTransport(ai.transport)
                return ai
            try:
                result = live_trial.run(args, connector=local)
                self.assertEqual(result["reason"], "elapsed-limit")
                self.assertEqual(result["finalization"], "unconfirmed")
                self.assertEqual(result["usage_seconds"], 0.7)
                self.assertEqual(list(server.commands).count("session.close"), 1)
            finally:
                server.close()

    def test_nonregular_trial_key_file_is_rejected_without_waiting_for_writer(self):
        import check_poc
        runs = check_poc.PRIVATE / "runs"; runs.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="key-input-", dir=runs) as directory:
            fifo = Path(directory) / "not-a-key-file"
            os.mkfifo(fifo, 0o600)
            # A subprocess bounds this regression even against the old blocking
            # open; no writer, key, external connection or device is involved.
            code = f"""
import sys
sys.path.insert(0, {str(Path(__file__).resolve().parent)!r})
from unittest.mock import Mock
import live_trial
connector = Mock()
args = live_trial.parser().parse_args(['--live', '--model', 'fixture', '--voice', 'fixture',
    '--max-elapsed', '1', '--max-usage-seconds', '1', '--budget-condition', 'fixture',
    '--key-file', sys.argv[1]])
try:
    live_trial.run(args, connector=connector)
except ValueError:
    connector.assert_not_called()
else:
    raise AssertionError('nonregular key input was accepted')
"""
            result = subprocess.run([sys.executable, "-B", "-c", code, str(fifo)],
                                    capture_output=True, text=True, timeout=2)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_mock_boundary_is_not_recognition_and_discards_output(self):
        ai = MockVoiceAI(); ai.start(); ai.append_audio(bytes(320))
        self.assertEqual(len(ai.receive().audio), 320)
        ai.append_audio(bytes(320)); ai.stop_audio()
        self.assertEqual(ai.receive().audio, b"")

    def test_actual_loopback_websocket_lifecycle(self):
        for finalized in (True, False):
            with self.subTest(finalized=finalized):
                self.check_loopback_finalization(finalized)

    def check_loopback_finalization(self, finalized):
        failures = []
        def handler(ws):
            try:
                self.assertEqual(json.loads(ws.recv())["type"], "session.start")
                ws.send(json.dumps({"type": "session.started", "session": {"id": "mock_ws"}}))
                event = json.loads(ws.recv())
                self.assertEqual(event["type"], "session.input_audio.append")
                ws.send(json.dumps({"type": "session.output_audio.delta", "delta": event["audio"]}))
                self.assertEqual(json.loads(ws.recv())["type"], "session.close")
                if finalized:
                    ws.send(json.dumps({"type": "session.closed", "usage": {"seconds": 0.02}, "reason": "client_close"}))
                else:
                    ws.close()
            except Exception as error:
                failures.append(error)
        sock = socket.socket(); sock.bind(("127.0.0.1", 0)); sock.listen()
        port = sock.getsockname()[1]
        with serve(handler, sock=sock, close_timeout=1) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
            ai = OpenAILiveAdapter.connect_local(f"ws://127.0.0.1:{port}/v1/live/sessions")
            try:
                ai.start(); self.assertEqual(ai.receive().kind, "started")
                ai.append_audio(struct.pack("<" + "h" * 160, *([1000] * 160)))
                self.assertEqual(len(ai.receive().audio), 320)
                self.assertEqual(ai.close(), finalized)
                self.assertEqual(ai.state, "closed" if finalized else "finalization-unconfirmed")
                self.assertEqual(ai.usage_seconds, 0.02 if finalized else None)
                self.assertEqual(ai.transport.state.name, "CLOSED")
            finally:
                ai.transport.close(); server.shutdown(); thread.join(timeout=3)
        if failures: raise failures[0]

    def test_actual_websocket_loss_during_close_is_unconfirmed_not_success(self):
        def handler(ws):
            json.loads(ws.recv())
            ws.send(json.dumps({"type": "session.started", "session": {"id": "mock_lost"}}))
            json.loads(ws.recv())
            # The transport closes without the required session.closed event.
            ws.close()
        sock = socket.socket(); sock.bind(("127.0.0.1", 0)); sock.listen()
        port = sock.getsockname()[1]
        with serve(handler, sock=sock, close_timeout=1) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
            ai = OpenAILiveAdapter.connect_local(f"ws://127.0.0.1:{port}/v1/live/sessions")
            try:
                ai.start(); ai.receive()
                self.assertFalse(ai.close(0.2))
                self.assertFalse(ai.finalized)
                self.assertEqual(ai.state, "finalization-unconfirmed")
            finally:
                ai.transport.close(); server.shutdown(); thread.join(timeout=3)


if __name__ == "__main__":
    unittest.main(verbosity=2)
