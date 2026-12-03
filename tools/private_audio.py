"""Bounded, session-timeline candidates from reflected Live output.

This module does not open sockets or decide what is safe to say. In
particular, a timestamped transcript is not proof of ASR accuracy, generation
provenance, delivery, or that the caller heard anything.
"""
import base64
from collections import deque
import hashlib
import json
import os
from pathlib import Path
import struct
import threading
import time


FRAME_MS = 20
BYTES_PER_MS = 48  # mono PCM16LE, 24 kHz
FRAME_BYTES = FRAME_MS * BYTES_PER_MS
PCMU_BYTES_PER_MS = 8  # the Live session's own audio/pcmu 8 kHz format
MAX_VOICE_MS = 5000
END_SILENCE_FRAMES = 10
TRANSCRIPT_WAIT_SECONDS = 0.5
MAX_TRANSCRIPTS = 256
MAX_AUDIO_EVENT_BYTES = 240000
# Opt-in by creating this 0700 directory. Records event kinds, sizes, timing
# and control replies only; never text or audio.
DIAGNOSTIC_DIRECTORY = Path(os.environ.get('DENWAMATE_PRIVATE', '/home/user/_temp/DenwaMate')) / 'proxy-diag'


def pcm24_to_pcm8(pcm):
    """A small three-sample low-pass/downsample, preserving PCM16LE."""
    if not isinstance(pcm, bytes) or len(pcm) % 6:
        raise ValueError("invalid reflected PCM")
    output = bytearray()
    for first, second, third in struct.iter_unpack('<hhh', pcm):
        output.extend(struct.pack('<h', (first + second + third) // 3))
    return bytes(output)


class ReflectedCandidates:
    """Single-session, bounded VAD/transcript assembler.

    The high-water mark discards replay/overlap even after a candidate was
    retired. A discontinuity drops the current candidate; it never fills gaps.
    Transcript updates are versioned by the caller-visible snapshot digest.
    There is deliberately no inferred provider turn-complete event.
    """
    def __init__(self):
        self.audio_end = None
        self.audio_ranges = deque(maxlen=256)
        self.audio_buffer = bytearray()
        self.audio_buffer_start = None
        self.active_start = None
        self.active_end = None
        self.active = bytearray()
        self.voiced_ranges = []
        self.silence = 0
        self.discard_until_silence = False
        self.transcripts = deque(maxlen=MAX_TRANSCRIPTS)
        self.ids = deque(maxlen=MAX_TRANSCRIPTS)
        self.finished = deque(maxlen=4)
        self.next_id = 1

    def _drop_active(self):
        self.active_start = self.active_end = None
        self.active.clear()
        self.voiced_ranges.clear()
        self.silence = 0

    @staticmethod
    def _voiced(pcm):
        return sum(1 for (s,) in struct.iter_unpack('<h', pcm) if abs(s) >= 1200) >= 24

    def _frame(self, start, pcm, now):
        voiced = self._voiced(pcm)
        if self.discard_until_silence:
            self.silence = 0 if voiced else self.silence + 1
            if self.silence >= END_SILENCE_FRAMES:
                self.discard_until_silence = False
                self.silence = 0
            return
        if self.active_start is None:
            if not voiced:
                return
            self.active_start = start
        self.active.extend(pcm)
        self.active_end = start + FRAME_MS
        if voiced:
            self.voiced_ranges.append((start, start + FRAME_MS))
            self.silence = 0
        else:
            self.silence += 1
        if self.active_end - self.active_start > MAX_VOICE_MS:
            self._drop_active()
            self.discard_until_silence = True
            return
        if self.silence >= END_SILENCE_FRAMES:
            # Include the silence in the PCM, but require transcript coverage
            # only for voiced frames. No subsequent unreviewed audio follows.
            self.finished.append({'id': self.next_id, 'start_ms': self.active_start,
                                  'end_ms': self.active_end, 'pcm24': bytes(self.active),
                                  'voiced': tuple(self.voiced_ranges),
                                  'ready_at': now + TRANSCRIPT_WAIT_SECONDS})
            self.next_id += 1
            self._drop_active()

    def audio(self, event, now):
        start, end, encoded = event.get('start_ms'), event.get('end_ms'), event.get('delta')
        if type(start) is not int or type(end) is not int or start < 0 or end <= start or not isinstance(encoded, str):
            raise ValueError('invalid reflected audio range')
        if len(encoded) > ((MAX_AUDIO_EVENT_BYTES + 2) // 3) * 4:
            raise ValueError('reflected audio event too large')
        try:
            pcm = base64.b64decode(encoded, validate=True)
        except (ValueError, TypeError):
            raise ValueError('invalid reflected PCM') from None
        if pcm and len(pcm) <= MAX_AUDIO_EVENT_BYTES and len(pcm) == (end - start) * PCMU_BYTES_PER_MS:
            # The sideband reflects the session format (PCMU 8 kHz), not 24 kHz
            # PCM16. Widen each sample threefold; pcm24_to_pcm8 restores it exactly.
            from voice_ai import decode_ulaw
            samples = decode_ulaw(pcm)
            pcm = b''.join(samples[i:i + 2] * 3 for i in range(0, len(samples), 2))
        elif not pcm or len(pcm) > MAX_AUDIO_EVENT_BYTES or len(pcm) != (end - start) * BYTES_PER_MS:
            raise ValueError('invalid reflected PCM range')
        digest = hashlib.sha256(pcm).digest()
        previous = next((item for item in self.audio_ranges if item[:2] == (start, end)), None)
        if previous is not None and previous[2] != digest:
            self._drop_active()
            raise ValueError('conflicting reflected audio replay')
        if self.audio_end is not None and start < self.audio_end:
            # A replay is not a new candidate. An overlap that extends into new
            # material is ambiguous, so discard it and the unfinished segment.
            if end > self.audio_end:
                in_speech = self.active_start is not None
                self._drop_active()
                self.audio_buffer.clear()
                self.audio_buffer_start = None
                self.discard_until_silence = in_speech
                self.audio_end = end
                raise ValueError('overlapping reflected audio')
            return b''
        if self.audio_end is not None and start != self.audio_end:
            in_speech = self.active_start is not None
            self._drop_active()
            self.audio_buffer.clear()
            self.audio_buffer_start = None
            self.discard_until_silence = in_speech
        self.audio_end = end
        self.audio_ranges.append((start, end, digest))
        if self.audio_buffer_start is None:
            self.audio_buffer_start = start
        self.audio_buffer.extend(pcm)
        while len(self.audio_buffer) >= FRAME_BYTES:
            frame = bytes(self.audio_buffer[:FRAME_BYTES])
            del self.audio_buffer[:FRAME_BYTES]
            self._frame(self.audio_buffer_start, frame, now)
            self.audio_buffer_start += FRAME_MS
        return pcm24_to_pcm8(pcm)

    def transcript(self, event):
        start, end, text, event_id = (event.get('start_ms'), event.get('end_ms'),
                                      event.get('delta'), event.get('event_id'))
        if (type(start) is not int or type(end) is not int or start < 0 or end < start or
                not isinstance(text, str) or len(text.encode('utf-8')) > 4096 or
                not isinstance(event_id, str) or not 0 < len(event_id) <= 512):
            raise ValueError('invalid reflected transcript')
        # A zero-length context fragment is not evidence for output audio.
        if start == end or not text.strip():
            return
        prior = next((entry for entry in self.ids if entry[0] == event_id), None)
        if prior is not None:
            if prior != (event_id, start, end, text):
                self.finished.clear()
                self._drop_active()
                raise ValueError('conflicting reflected transcript event')
            return
        self.ids.append((event_id, start, end, text))
        self.transcripts.append((start, end, text))

    def snapshot(self, candidate):
        parts = [(start, end, text) for start, end, text in self.transcripts
                 if start < candidate['end_ms'] and end > candidate['start_ms']]
        if not parts:
            return None
        # Every voiced frame must have temporal transcript coverage. This is
        # a local selection rule, not a provider accuracy/completeness promise.
        for start, end in candidate['voiced']:
            position = start
            for left, right, _ in sorted(parts):
                if left <= position < right:
                    position = max(position, right)
            if position < end:
                return None
        text = ''.join(part[2] for part in parts)
        if not text.strip() or len(text.encode('utf-8')) > 8192:
            return None
        digest = hashlib.sha256(repr(parts).encode('utf-8')).hexdigest()
        # A delta extending into an adjacent candidate can support review,
        # but its whole text cannot be attributed to this PCM in history.
        voiced = candidate['voiced']
        contained = all(voiced[0][0] <= left < right <= voiced[-1][1] and
                        any(left < end and right > start for start, end in voiced) and
                        (i == 0 or parts[i - 1][1] <= left)
                        for i, (left, right, _) in enumerate(parts))
        return {'text': text, 'version': digest, 'contained': contained}

    def next_candidate(self, now):
        if not self.finished or self.finished[0]['ready_at'] > now:
            return None
        return self.finished.popleft()

    def reset_pending(self):
        """Forget buffered material without recycling the timeline watermark."""
        self.finished.clear()
        self._drop_active()
        self.audio_buffer.clear()
        self.audio_buffer_start = None
        self.discard_until_silence = False


class ReflectedRelay:
    """One receive-only sideband and bounded recovery review for one AI segment.

    The primary owns tools, usage and ordinary transcript handling. This
    receiver only handles reflected audio/output transcript events. The Rust
    control endpoint makes the final call/revision/owner decision.
    """
    RECOVERY_SECONDS = 18.0
    CANDIDATE_SECONDS = 3.0

    def __init__(self, connection, forward, fault, observe_managed=None):
        self.connection, self.forward, self.fault = connection, forward, fault
        self.observe_managed = observe_managed
        self.lock = threading.RLock()
        self.collector = ReflectedCandidates()
        self.recovery = None
        self.observed_audio_bytes = 0
        self.dispatch_revision = None
        self.dispatch_audio_baseline = 0
        self.stopped = threading.Event()
        self.diagnostic = deque(maxlen=2000)
        self.diagnostic_started = time.monotonic()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def mark_dispatch(self, revision):
        """Remember a local observation boundary, not provider provenance."""
        with self.lock:
            self.dispatch_revision = revision
            self.dispatch_audio_baseline = self.observed_audio_bytes

    def audio_observed_after_dispatch(self, revision):
        with self.lock:
            return (self.dispatch_revision == revision and
                    self.observed_audio_bytes > self.dispatch_audio_baseline)

    def begin(self, revision, intent, context, control, review, on_written=None):
        # Caller serializes this with the Rust dispatch and gate. Resetting the
        # local buffer is not a claim that a provider has cancelled anything.
        with self.lock:
            if self.stopped.is_set():
                raise ValueError('reflected relay unavailable')
            self.collector.reset_pending()
            self.recovery = {'revision': revision, 'intent': intent, 'context': context,
                             'control': control, 'review': review, 'on_written': on_written,
                             'deadline': time.monotonic() + self.RECOVERY_SECONDS, 'slot': None, 'enabled': False}

    def activate(self, revision):
        with self.lock:
            if self.recovery is None or self.recovery['revision'] != revision:
                raise ValueError('stale recovery')
            self.recovery['enabled'] = True

    def cancel(self):
        with self.lock:
            self.recovery = None
            self.collector.reset_pending()

    def _note(self, *item):
        # Unit fixtures may build a relay without __init__; never fail on that.
        diagnostic = getattr(self, 'diagnostic', None)
        if diagnostic is not None:
            diagnostic.append((round(time.monotonic() - self.diagnostic_started, 3),) + item)

    def _write_diagnostic(self):
        if getattr(self, 'diagnostic_written', False):
            return
        self.diagnostic_written = True
        try:
            info = os.stat(DIAGNOSTIC_DIRECTORY)
            if info.st_uid != os.getuid() or info.st_mode & 0o077:
                return
            name = DIAGNOSTIC_DIRECTORY / f"relay-{time.strftime('%Y%m%d-%H%M%S')}-{id(self):x}.json"
            fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, 'w', encoding='utf-8') as out:
                json.dump(list(self.diagnostic), out)
        except Exception:
            pass

    def close(self):
        self.stopped.set()
        self.cancel()
        self._write_diagnostic()
        try:
            self.connection.close()
        except Exception:
            pass
        if threading.current_thread() is not self.thread:
            self.thread.join(timeout=2)

    def _command(self, state, verb, candidate, version, payload=''):
        suffix = f"{state['revision']} {candidate['id']} {version}"
        reply = state['control'](f"{verb} {suffix}" + (f" {payload}" if payload else ''))
        self._note('control', verb, candidate['id'], reply)
        return reply

    def _invalidate(self, state, candidate, version):
        try:
            reply = self._command(state, 'RPROXYINVALID', candidate, version)
            if reply in {'candidate:invalidated', 'candidate:already-started', 'error:candidate', 'error:revision', 'error:frozen', 'error:state'}:
                return reply
        except Exception:
            pass
        # The reply may have been lost after queueing PCM. Re-hold before
        # abandoning local tracking; if that too is uncertain, gate the route.
        self.recovery = None
        try:
            held = state['control'](f"RPROXYHOLD {state['revision']}")
            if not (held.startswith('proxy:') or held in {'error:revision', 'error:frozen'}):
                raise RuntimeError('re-hold unconfirmed')
        except Exception:
            self.stopped.set()
            self.fault()
        return None

    def _run_review(self, state, slot, snapshot):
        try:
            action = state['review'](state['revision'], slot['candidate']['id'], snapshot['version'],
                                     state['intent'], snapshot['text'], state['context'])
        except Exception as error:
            self._note('review-error', type(error).__name__)
            action = 'discard'
        self._note('review', slot['candidate']['id'], action)
        with self.lock:
            if self.recovery is not state or state['slot'] is not slot or slot.get('version') != snapshot['version']:
                return
            now = time.monotonic()
            if now >= slot['expires'] or now >= state['deadline']:
                self._invalidate(state, slot['candidate'], snapshot['version'])
                state['slot'] = None
                return
            latest = self.collector.snapshot(slot['candidate'])
            try:
                if action != 'allow' or latest != snapshot:
                    self._invalidate(state, slot['candidate'], snapshot['version'])
                    state['slot'] = None
                    return
                pcm = pcm24_to_pcm8(slot['candidate']['pcm24'])
                reply = self._command(state, 'RPROXYAPPROVE', slot['candidate'], snapshot['version'], pcm.hex())
                if reply != 'candidate:queued':
                    self._invalidate(state, slot['candidate'], snapshot['version'])
                    state['slot'] = None
                else:
                    slot['queued'] = True
            except Exception:
                self._invalidate(state, slot['candidate'], snapshot['version'])
                state['slot'] = None

    def _text_changed(self, state):
        slot = state['slot']
        if not slot or not slot.get('version'):
            return
        current = self.collector.snapshot(slot['candidate'])
        if current is not None and current['version'] == slot['version']:
            return
        invalidated = self._invalidate(state, slot['candidate'], slot['version'])
        # If PCM is still queued, withdraw it and re-review the augmented
        # candidate under a new app ID. Already sent audio cannot be recalled.
        if invalidated == 'candidate:invalidated':
            candidate = dict(slot['candidate'])
            candidate['id'] = self.collector.next_id
            self.collector.next_id += 1
            state['slot'] = {'candidate': candidate, 'expires': time.monotonic() + self.CANDIDATE_SECONDS}
        else:
            state['slot'] = None

    def _tick(self, now):
        state = self.recovery
        if state is None or not state['enabled']:
            return
        if now >= state['deadline']:
            self._note('recovery-timeout', state['revision'])
            try:
                state['control'](f"RPROXYTIMEOUT {state['revision']}")
            finally:
                self.recovery = None
                self.collector.reset_pending()
            return
        slot = state['slot']
        if slot and slot.get('queued'):
            reply = self._command(state, 'RPROXYQUERY', slot['candidate'], slot['version'])
            if reply == 'candidate:written':
                state['slot'] = None
                candidate = slot['candidate']
                snapshot = self.collector.snapshot(candidate)
                if (state['on_written'] and snapshot and snapshot['version'] == slot['version'] and
                        snapshot['contained'] and snapshot['text'] == state['intent']):
                    return state['on_written'], snapshot['text'], candidate['start_ms'], candidate['end_ms']
                return
            if reply == 'candidate:missing':
                state['slot'] = None
                slot = None
        if slot is None:
            candidate = self.collector.next_candidate(now)
            if candidate is None:
                return
            self._note('candidate', candidate.get('id'), candidate.get('start_ms'), candidate.get('end_ms'))
            slot = {'candidate': candidate, 'expires': now + self.CANDIDATE_SECONDS}
            state['slot'] = slot
        if slot.get('version') and not slot.get('queued') and now >= slot['expires']:
            self._invalidate(state, slot['candidate'], slot['version'])
            state['slot'] = None
            return
        if slot.get('version'):
            return
        if now >= slot['expires']:
            state['slot'] = None
            return
        snapshot = self.collector.snapshot(slot['candidate'])
        if snapshot is None:
            return
        reply = self._command(state, 'RPROXYCANDIDATE', slot['candidate'], snapshot['version'])
        if reply != 'candidate:pending':
            state['slot'] = None
            return
        slot['version'] = snapshot['version']
        threading.Thread(target=self._run_review, args=(state, slot, snapshot), daemon=True).start()

    def _run(self):
        try:
            while not self.stopped.is_set():
                try:
                    raw = self.connection.recv(timeout=0.05)
                except TimeoutError:
                    raw = None
                event = None
                if raw is not None:
                    event = json.loads(raw)
                    if not isinstance(event, dict):
                        raise ValueError('invalid sideband event')
                    # Observe created IDs outside the relay lock; do not
                    # dispatch tool events or usage a second time.
                    if self.observe_managed is not None and event.get('type') == 'response.event':
                        self.observe_managed(event)
                with self.lock:
                    if self.stopped.is_set():
                        break
                    now = time.monotonic()
                    if event is not None:
                        kind = event.get('type')
                        delta = event.get('delta')
                        start, end = event.get('start_ms'), event.get('end_ms')
                        self._note('event', kind, start, end, len(delta) if isinstance(delta, str) else None,
                                   'event_id' in event, self.recovery is not None)
                        if kind in ('session.output_audio.delta', 'session.output_transcript.delta'):
                            try:
                                if kind == 'session.output_audio.delta':
                                    pcm = self.collector.audio(event, now)
                                    if pcm and any(pcm):
                                        self.observed_audio_bytes += len(pcm)
                                    if pcm and self.recovery is None:
                                        self.forward(pcm)
                                else:
                                    self.collector.transcript(event)
                                    if self.recovery is not None:
                                        self._text_changed(self.recovery)
                            except (ValueError, UnicodeError) as error:
                                self._note('rejected', kind, str(error)[:80])
                                # Reject this candidate rather than inventing
                                # missing samples or treating malformed text as
                                # proof. Later independent segments can recover.
                                state = self.recovery
                                slot = state['slot'] if state else None
                                if slot and slot.get('version'):
                                    try:
                                        self._invalidate(state, slot['candidate'], slot['version'])
                                    except Exception:
                                        pass
                                if state:
                                    state['slot'] = None
                                self.collector.reset_pending()
                        elif kind == 'error':
                            raise RuntimeError('sideband reported an error')
                        # Primary is the sole consumer of usage, tools and all
                        # other session events; never dispatch them twice.
                    written = self._tick(now)
                if written:
                    # Never take the adapter transcript lock inside the relay
                    # lock: dispatch takes them in the opposite order.
                    record, text, start, end = written
                    record(text, start, end)
        except Exception as error:
            self._note('relay-fault', type(error).__name__, str(error)[:80])
            if not self.stopped.is_set():
                self.fault()
        finally:
            self._write_diagnostic()
