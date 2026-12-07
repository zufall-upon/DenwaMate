"""Private local reception receipts and separately stored conversation text."""
import fcntl
import json
import os
from datetime import datetime, timezone
from pathlib import Path
import queue
import secrets
import stat
import threading
import uuid

from private_store import PrivateKeyStore
import media_diagnostics


class HistoryConflict(ValueError):
    """The displayed handling revision is no longer current."""


_RECEPTION_COUNTS = ("pending_created", "proposal_rejected", "proposal_applied")
_RECEPTION_REJECTIONS = ("revision", "evidence_missing", "evidence_ambiguous", "evidence_rejected",
    "confirmation_evidence", "retired", "invalid_arguments", "unknown_function", "capacity",
    "ambiguous_delegation", "not_connected", "other")
_PENDING_REASONS = ("evidence_wait", "caller_settling", "audio_wait", "other")
_RECEPTION_COUNT_LIMIT = 65535


def compact_reception_observation(value):
    """Only bounded, payload-free local counts are eligible for persistence."""
    if not isinstance(value, dict) or value.get("availability") != "observed":
        return None
    counts, rejections, saturated = value.get("counts"), value.get("rejections"), value.get("saturated")
    if not isinstance(counts, dict) or not isinstance(rejections, dict) or type(saturated) is not bool:
        return None
    def valid(number):
        return type(number) is int and 0 <= number <= _RECEPTION_COUNT_LIMIT
    if any(not valid(counts.get(key)) for key in _RECEPTION_COUNTS):
        return None
    if any(not valid(rejections.get(key, 0)) for key in _RECEPTION_REJECTIONS):
        return None
    result = {"version": 1, "availability": "observed",
              "counts": {key: counts[key] for key in _RECEPTION_COUNTS},
              "rejections": {key: rejections[key] for key in _RECEPTION_REJECTIONS if rejections.get(key, 0)},
              "saturated": saturated}
    pending = value.get("pending_reasons")
    if pending is not None:
        if not isinstance(pending, dict) or any(not valid(pending.get(key, 0)) for key in _PENDING_REASONS):
            return None
        result["pending_reasons"] = {key: pending[key] for key in _PENDING_REASONS if pending.get(key, 0)}
    return result


class TranscriptArchive:
    """Append-only per-call text, independent of the bounded display window.

    A terminal marker is written only after the receiver has stopped and every
    append was acknowledged. An interrupted or failed writer stays incomplete.
    """
    DIRECTORY = 'transcripts'
    QUEUE_CAPACITY = 512
    FINISH_WAIT_SECONDS = 2.0

    def __init__(self, directory, call_record_id, generation):
        if str(uuid.UUID(call_record_id)) != call_record_id or type(generation) is not int or generation <= 0:
            raise ValueError('invalid transcript identity')
        self.directory, self.call_record_id, self.generation = Path(directory), call_record_id, generation
        self.lock = threading.Lock()
        self.status, self.count, self.accepted, self.fd = 'open', 0, 0, None
        self.pending = queue.Queue(maxsize=self.QUEUE_CAPACITY)
        self.stopping = threading.Event()
        self.worker = None
        self.terminal = None
        # Saving the received AI text does not establish completeness of the
        # whole call. No human speech-to-text producer exists on this route.
        self.coverage = {'version': 1, 'completeness': 'unknown', 'human_gap': None}
        try:
            folder = self._folder(create=True)
            try:
                self.fd = os.open(call_record_id + '.jsonl', os.O_WRONLY | os.O_CREAT | os.O_EXCL |
                                  os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=folder)
                os.fchmod(self.fd, 0o600)
                self._write({'type': 'start', 'version': 1, 'call_record_id': call_record_id,
                             'connection_generation': generation})
                os.fsync(folder)
            finally:
                os.close(folder)
        except (OSError, ValueError, TypeError, UnicodeError):
            self.status = 'failed'
            if self.fd is not None:
                os.close(self.fd)
                self.fd = None
        if self.status == 'open':
            self.worker = threading.Thread(target=self._consume, daemon=True)
            try:
                self.worker.start()
            except RuntimeError:
                self.status = 'failed'
                self.worker = None
                os.close(self.fd)
                self.fd = None

    def _folder(self, create=False):
        parent = PrivateKeyStore(self.directory)._directory(create=create)
        try:
            if create:
                try:
                    os.mkdir(self.DIRECTORY, 0o700, dir_fd=parent)
                except FileExistsError:
                    pass
            fd = os.open(self.DIRECTORY, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=parent)
            info = os.fstat(fd)
            if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
                os.close(fd)
                raise ValueError('unsafe transcript directory')
            return fd
        finally:
            os.close(parent)

    def _write(self, item):
        data = (json.dumps(item, ensure_ascii=False, separators=(',', ':')) + '\n').encode('utf-8')
        view = memoryview(data)
        while view:
            written = os.write(self.fd, view)
            if written <= 0:
                raise OSError('transcript write failed')
            view = view[written:]
        os.fsync(self.fd)

    def append(self, adapter, event):
        with self.lock:
            if self.status != 'open' or self.stopping.is_set():
                return
            try:
                if event.arrival_sequence != self.accepted + 1:
                    raise ValueError('transcript sequence gap')
                item = {'type': 'fragment', 'call_record_id': self.call_record_id,
                        'connection_generation': self.generation, 'ai_segment_id': adapter.ai_segment_id,
                        'live_session_id': adapter.session_id,
                        'speaker': 'caller' if event.kind == 'caller_text' else 'assistant',
                        'text': event.text, 'start_ms': event.start_ms, 'end_ms': event.end_ms,
                        'arrival_sequence': event.arrival_sequence, 'received_after_gate': event.received_after_gate,
                        'segment': event.segment}
                self.pending.put_nowait(item)
                self.accepted += 1
            except Exception:
                self.status = 'failed'
                self.stopping.set()

    def handoff_started(self):
        # Called immediately before the route switch request, after AI gating.
        # The request time is an observation, not an exact media boundary.
        with self.lock:
            if self.coverage['human_gap'] is None:
                self.coverage = {'version': 1, 'completeness': 'unknown', 'human_gap': {
                    'started_at': datetime.now(timezone.utc).isoformat(),
                    'ended_at': None, 'boundary': 'handoff-attempt',
                    'end_boundary': 'archive-finish', 'route': 'unconfirmed',
                    'accepted_count_at_attempt': self.accepted}}

    def handoff_confirmed(self):
        with self.lock:
            if self.coverage['human_gap'] is not None:
                self.coverage['human_gap']['route'] = 'confirmed'
                self.coverage['completeness'] = 'incomplete'

    def coverage_snapshot(self):
        with self.lock:
            gap = self.coverage['human_gap']
            return {**self.coverage, 'human_gap': dict(gap) if gap is not None else None}

    def _consume(self):
        # Disk latency must not block the Live receiver or the human gate.
        # A full queue or any write failure leaves no success marker.
        try:
            while True:
                try:
                    item = self.pending.get(timeout=0.05)
                except queue.Empty:
                    if self.stopping.is_set():
                        break
                    continue
                try:
                    with self.lock:
                        write = self.status == 'open'
                    if write:
                        self._write(item)
                        with self.lock:
                            self.count += 1
                except Exception:
                    with self.lock:
                        self.status = 'failed'
                        self.stopping.set()
                finally:
                    self.pending.task_done()
            with self.lock:
                complete = (self.status == 'open' and self.terminal is not None and self.terminal[0] and
                            self.terminal[1] == self.count == self.accepted)
            if complete:
                # Legacy v1 readers ignore extra fields on the end marker.
                # No caller text or provider arguments enter this observation.
                end = {'type': 'end', 'received_count': self.count, 'coverage': self.coverage_snapshot()}
                if self.terminal[2] is not None:
                    end['reception_observation'] = self.terminal[2]
                self._write(end)
                with self.lock:
                    if self.status == 'open': self.status = 'saved'
            else:
                with self.lock:
                    if self.status == 'open': self.status = 'incomplete'
        except Exception:
            with self.lock:
                self.status = 'failed'
        finally:
            if self.fd is not None:
                try: os.close(self.fd)
                except OSError:
                    with self.lock: self.status = 'failed'
                self.fd = None

    def finish(self, stopped, received_count, reception_observation=None):
        with self.lock:
            if self.terminal is None:
                self.terminal = (stopped, received_count, compact_reception_observation(reception_observation))
                gap = self.coverage['human_gap']
                if gap is not None:
                    gap['ended_at'] = datetime.now(timezone.utc).isoformat()
            self.stopping.set()
        if self.worker is not None:
            self.worker.join(self.FINISH_WAIT_SECONDS)
            if self.worker.is_alive():
                with self.lock:
                    if self.status == 'open': self.status = 'incomplete'

    @classmethod
    def read(cls, directory, call_record_id):
        if str(uuid.UUID(call_record_id)) != call_record_id:
            raise ValueError('invalid transcript identity')
        reader = cls.__new__(cls)
        reader.directory = Path(directory)
        try:
            folder = reader._folder()
            try:
                fd = os.open(call_record_id + '.jsonl', os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=folder)
            finally:
                os.close(folder)
        except FileNotFoundError:
            return {'status': 'unavailable', 'call_record_id': call_record_id, 'fragments': []}
        try:
            ReceptionHistory._file(fd)
            with os.fdopen(fd, 'r', encoding='utf-8') as stream:
                lines = stream.readlines()
        except BaseException:
            try: os.close(fd)
            except OSError: pass
            raise
        fragments, seen, ended, incomplete = [], {}, False, False
        coverage = {'version': 1, 'completeness': 'unknown', 'human_gap': None}
        reception_observation = None
        if not lines:
            raise ValueError('invalid transcript')
        header = json.loads(lines[0])
        if (header.get('type') != 'start' or header.get('version') != 1 or header.get('call_record_id') != call_record_id or
                type(header.get('connection_generation')) is not int):
            raise ValueError('invalid transcript header')
        for line in lines[1:]:
            try:
                item = json.loads(line)
            except (ValueError, UnicodeError):
                incomplete = True
                break
            if item.get('type') == 'end':
                ended = item.get('received_count') == len(fragments)
                candidate = item.get('reception_observation')
                compact = compact_reception_observation(candidate)
                # Unknown or corrupt diagnostics never become public payloads
                # and do not make otherwise readable conversation text vanish.
                reception_observation = (compact if compact is not None and type(candidate.get('version')) is int and
                                         candidate['version'] == 1 and compact == candidate else None)
                if 'coverage' in item:
                    candidate = item['coverage']
                    if not isinstance(candidate, dict) or candidate.get('version') != 1:
                        raise ValueError('invalid transcript coverage')
                    gap = candidate.get('human_gap')
                    if candidate.get('completeness') == 'unknown' and gap is None:
                        coverage = {'version': 1, 'completeness': 'unknown', 'human_gap': None}
                    elif (isinstance(gap, dict) and
                          (candidate.get('completeness'), gap.get('route')) in
                          (('incomplete', 'confirmed'), ('unknown', 'unconfirmed')) and
                          gap.get('boundary') == 'handoff-attempt' and gap.get('end_boundary') == 'archive-finish' and
                          gap.get('route') in ('confirmed', 'unconfirmed') and
                          type(gap.get('accepted_count_at_attempt')) is int and
                          0 <= gap['accepted_count_at_attempt'] <= len(fragments) and
                          all(isinstance(gap.get(k), str) and 0 < len(gap[k]) <= 64 for k in ('started_at', 'ended_at'))):
                        coverage = {'version': 1, 'completeness': candidate['completeness'], 'human_gap': {
                            k: gap[k] for k in ('started_at', 'ended_at', 'boundary', 'end_boundary',
                                               'route', 'accepted_count_at_attempt')}}
                    else:
                        raise ValueError('invalid transcript coverage')
                continue
            if ended or item.get('type') != 'fragment' or item.get('call_record_id') != call_record_id or item.get('connection_generation') != header['connection_generation']:
                raise ValueError('invalid transcript fragment')
            seq = item.get('arrival_sequence')
            if type(seq) is not int or not isinstance(item.get('text'), str) or item.get('speaker') not in ('caller', 'assistant'):
                raise ValueError('invalid transcript fragment')
            if seq in seen:
                if seen[seq] != item: raise ValueError('conflicting transcript fragment')
                continue
            if seq != len(fragments) + 1:
                incomplete = True
            seen[seq] = item
            fragments.append({k: v for k, v in item.items() if k != 'type'})
        result = {'status': 'saved' if ended and not incomplete else 'incomplete',
                  'call_record_id': call_record_id, 'coverage': coverage, 'fragments': fragments}
        if result['status'] == 'saved' and reception_observation is not None:
            result['reception_observation'] = reception_observation
        return result


class ReceptionHistory:
    DEFAULT_DIRECTORY = Path(os.environ.get('DENWAMATE_PRIVATE', '/home/user/_temp/DenwaMate')) / 'application-private'
    DATA = 'reception-history.json'
    LOCK = 'reception-history.lock'
    MAX_BYTES = 8 * 1024 * 1024
    HANDLING_STATES = {'unhandled', 'in_progress', 'done'}
    MAX_REVISION = 2**53 - 1
    ACTIVE_REASON = 'reception-active'
    # What became of the phone call after the reception stopped with an error.
    # Current receptions never end it; the others are kept for earlier records.
    PHONE_HANGUP_RESULTS = {'left-connected', 'state-unknown', 'already-ended',
                            'ended', 'taken-over', 'other-call', 'failed', 'unconfirmed'}
    PHONE_FAILURE_REASON = 'phone-reception-failed'
    # Where the caller's audio went on this PC (counts and milliseconds only):
    # the Windows phone worker, and the WSL reader that forwards it to reception.
    PHONE_AUDIO_WORKER = ('stream_ms', 'samples', 'reads', 'read_gap_max_ms', 'read_late', 'frames_sent',
                          'frames_refused', 'frame_age_max_ms', 'output_played', 'output_expired')
    # Worker 0.0.6.0 (outcome v5) also counts the quiet AI frames it skipped, the
    # AI frames still unread when the phone audio ended, and the longest wait.
    PHONE_AUDIO_WORKER_V5 = PHONE_AUDIO_WORKER + ('output_trimmed', 'output_left', 'output_age_max_ms')
    PHONE_AUDIO_WSL = ('received', 'sent', 'stale', 'future', 'early', 'repeat',
                       'age_max_ms', 'aged_100ms', 'loop_gap_max_ms')
    # Version 2 adds the AI's voice on its way to the phone through WSL: frames
    # from the reception, written to the worker, too old, or not written.
    PHONE_AUDIO_OUTPUT = ('received', 'sent', 'stale', 'dropped')

    @staticmethod
    def phone_audio_summary(outcome, counts, timing, output=None):
        """Durable phone audio counts from the worker outcome and the WSL reader, or None."""
        def pick(source, names):
            if not isinstance(source, dict):
                return None
            values = {name: source.get(name) for name in names}
            if any(type(v) is not int or not 0 <= v <= 0xffffffff for v in values.values()):
                return None
            return values
        version = outcome.get('version') if isinstance(outcome, dict) else None
        worker = pick(outcome, {4: ReceptionHistory.PHONE_AUDIO_WORKER,
                                5: ReceptionHistory.PHONE_AUDIO_WORKER_V5}[version]) if version in (4, 5) else None
        wsl = pick({**(counts if isinstance(counts, dict) else {}), **(timing if isinstance(timing, dict) else {})},
                   ReceptionHistory.PHONE_AUDIO_WSL) if isinstance(counts, dict) and isinstance(timing, dict) else None
        if worker is None and wsl is None:
            return None
        return {'version': 2, 'worker': worker, 'wsl': wsl,
                'output': pick(output, ReceptionHistory.PHONE_AUDIO_OUTPUT)}

    @staticmethod
    def _validate_phone_audio(value):
        # Version 1 (v0.2.12-v0.2.13 records) has no output part.
        if (not isinstance(value, dict) or type(value.get('version')) is not int or
                (value['version'], set(value)) not in ((1, {'version', 'worker', 'wsl'}),
                                                           (2, {'version', 'worker', 'wsl', 'output'}))):
            raise ValueError('invalid phone audio record')
        for part, names in (('worker', (ReceptionHistory.PHONE_AUDIO_WORKER, ReceptionHistory.PHONE_AUDIO_WORKER_V5)),
                            ('wsl', (ReceptionHistory.PHONE_AUDIO_WSL,)), ('output', (ReceptionHistory.PHONE_AUDIO_OUTPUT,))):
            item = value.get(part)
            if item is None:
                continue
            if (not isinstance(item, dict) or all(set(item) != set(n) for n in names) or
                    any(type(v) is not int or not 0 <= v <= 0xffffffff for v in item.values())):
                raise ValueError('invalid phone audio record')
        if value['worker'] is None and value['wsl'] is None:
            raise ValueError('invalid phone audio record')

    def __init__(self, directory=None):
        self.directory = Path(directory) if directory is not None else self.DEFAULT_DIRECTORY
        self._mutex = threading.RLock()
        self.last_write_status = 'none'

    @staticmethod
    def _file(fd):
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or
                stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1):
            raise ValueError('unsafe history file')

    def _lock(self, directory):
        flags = os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC
        try:
            fd = os.open(self.LOCK, flags | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=directory)
            created = True
        except FileExistsError:
            fd = os.open(self.LOCK, flags, dir_fd=directory)
            created = False
        try:
            if created: os.fchmod(fd, 0o600)
            self._file(fd)
            # Another owner must not indefinitely block call finalization.
            # Contention is a visible failure, never an implied save.
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fd
        except BaseException:
            os.close(fd)
            raise

    @staticmethod
    def _validate(record):
        expected = {'call_record_id', 'observed_at', 'source', 'end_reason', 'end_status', 'snapshot', 'fields'}
        if not isinstance(record, dict) or not expected <= set(record) or set(record) - expected - {
                'handling', 'confirmations', 'media_diagnostic', 'candidate_provenance', 'phone_hangup', 'phone_audio'}:
            raise ValueError('invalid history record')
        if 'phone_audio' in record:
            ReceptionHistory._validate_phone_audio(record['phone_audio'])
        if 'phone_hangup' in record and (not isinstance(record['phone_hangup'], str) or
                record['phone_hangup'] not in ReceptionHistory.PHONE_HANGUP_RESULTS):
            raise ValueError('invalid phone hang-up result')
        if 'media_diagnostic' in record:
            media_diagnostics.validate(record['media_diagnostic'])
        if 'handling' in record:
            handling = record['handling']
            if (not isinstance(handling, dict) or set(handling) != {'status', 'revision'} or
                    handling['status'] not in ReceptionHistory.HANDLING_STATES or
                    type(handling['revision']) is not int or not 1 <= handling['revision'] <= ReceptionHistory.MAX_REVISION):
                raise ValueError('invalid handling state')
        if not isinstance(record['call_record_id'], str):
            raise ValueError('invalid call identity')
        if str(uuid.UUID(record['call_record_id'])) != record['call_record_id']:
            raise ValueError('invalid call identity')
        if (not isinstance(record['observed_at'], str) or not 1 <= len(record['observed_at']) <= 40 or
                record['source'] not in {'mock', 'injected-test', 'authorized-live-request'} or
                not isinstance(record['end_reason'], str) or not 1 <= len(record['end_reason']) <= 60 or
                record['end_status'] not in {'ended', 'fault', 'unconfirmed'} or
                record['snapshot'] not in {'terminal', 'frozen', 'last-observed', 'unavailable'}):
            raise ValueError('invalid history metadata')
        fields = record['fields']
        if record['snapshot'] == 'unavailable':
            if fields is not None or record.get('confirmations') or record.get('candidate_provenance'):
                raise ValueError('unavailable snapshot has fields')
            return
        if not isinstance(fields, dict) or set(fields) != {'name', 'purpose', 'callback'}:
            raise ValueError('invalid history fields')
        for item in fields.values():
            if (not isinstance(item, dict) or set(item) != {'state', 'value', 'revision'} or
                    item['state'] not in {'missing', 'pending', 'confirmed', 'refused'} or
                    not isinstance(item['value'], str) or len(item['value']) > 4096 or
                    type(item['revision']) is not int or item['revision'] < 0 or
                    (item['state'] in {'missing', 'refused'} and item['value'])):
                raise ValueError('invalid history field')
        provenance = record.get('candidate_provenance', {})
        if not isinstance(provenance, dict) or set(provenance) - set(fields):
            raise ValueError('invalid candidate provenance')
        for field, item in provenance.items():
            if (not isinstance(item, dict) or set(item) != {
                    'origin', 'quote_alignment', 'revision', 'connection_generation', 'ai_segment_id'} or
                    item['origin'] != 'ai' or item['quote_alignment'] not in {'matched', 'unverified'} or
                    fields[field]['state'] not in {'pending', 'confirmed'} or
                    type(item['revision']) is not int or item['revision'] != fields[field]['revision'] or
                    type(item['connection_generation']) is not int or item['connection_generation'] <= 0 or
                    not isinstance(item['ai_segment_id'], str) or not 1 <= len(item['ai_segment_id']) <= 128):
                raise ValueError('invalid candidate provenance')
        confirmations = record.get('confirmations', {})
        if not isinstance(confirmations, dict) or set(confirmations) - set(fields):
            raise ValueError('invalid history confirmations')
        for field, evidence in confirmations.items():
            keys = {'revision', 'question', 'answer', 'question_spans', 'answer_spans', 'output_first',
                    'output_last', 'output_state', 'connection_generation', 'ai_segment_id'}
            semantic = isinstance(evidence, dict) and evidence.get('output_state') == 'llm-semantic'
            output_valid = (isinstance(evidence, dict) and
                ((semantic and evidence.get('output_first') is None and evidence.get('output_last') is None) or
                 (evidence.get('output_state') == 'sent-to-audiosocket' and
                  type(evidence.get('output_first')) is int and type(evidence.get('output_last')) is int and
                  0 < evidence['output_first'] <= evidence['output_last'])))
            if (not isinstance(evidence, dict) or set(evidence) != keys or fields[field]['state'] != 'confirmed' or
                    type(evidence['revision']) is not int or evidence['revision'] != fields[field]['revision'] or
                    not isinstance(evidence['question'], str) or not 1 <= len(evidence['question']) <= 2048 or
                    not isinstance(evidence['answer'], str) or not 1 <= len(evidence['answer']) <= 4096 or
                    type(evidence['connection_generation']) is not int or evidence['connection_generation'] <= 0 or
                    not isinstance(evidence['ai_segment_id'], str) or not 1 <= len(evidence['ai_segment_id']) <= 128 or
                    not output_valid):
                raise ValueError('invalid history confirmation')
            for key in ('question_spans', 'answer_spans'):
                spans = evidence[key]
                minimum = 0 if semantic and key == 'question_spans' else 1
                if (not isinstance(spans, list) or not minimum <= len(spans) <= 1024 or any(
                        not isinstance(span, dict) or set(span) != {'sequence', 'start', 'end'} or
                        any(type(span[k]) is not int for k in ('sequence', 'start', 'end')) or
                        span['sequence'] <= 0 or not 0 <= span['start'] < span['end'] for span in spans)):
                    raise ValueError('invalid history confirmation spans')

    def _read(self, directory):
        try:
            fd = os.open(self.DATA, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=directory)
        except FileNotFoundError:
            return []
        try:
            self._file(fd)
            data = bytearray()
            while len(data) <= self.MAX_BYTES:
                chunk = os.read(fd, min(65536, self.MAX_BYTES + 1 - len(data)))
                if not chunk: break
                data.extend(chunk)
            if len(data) > self.MAX_BYTES: raise ValueError('history too large')
        finally:
            os.close(fd)
        payload = json.loads(data.decode('utf-8'))
        if not isinstance(payload, dict) or set(payload) != {'version', 'records'} or payload['version'] != 1 or not isinstance(payload['records'], list):
            raise ValueError('invalid history')
        seen = set()
        for record in payload['records']:
            self._validate(record)
            if record['call_record_id'] in seen: raise ValueError('duplicate history identity')
            seen.add(record['call_record_id'])
        return payload['records']

    def read(self):
        with self._mutex:
            try:
                directory = PrivateKeyStore(self.directory)._directory()
            except FileNotFoundError:
                return []
            try:
                lock = self._lock(directory)
                try: return self._read(directory)
                finally: os.close(lock)
            finally:
                os.close(directory)

    def _write(self, directory, records):
        data = json.dumps({'version': 1, 'records': records}, ensure_ascii=False).encode('utf-8')
        if len(data) > self.MAX_BYTES: raise ValueError('history too large')
        temp = 'reception-history.tmp-' + secrets.token_hex(16)
        created = False
        try:
            fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=directory)
            created = True
            with os.fdopen(fd, 'wb') as output:
                os.fchmod(output.fileno(), 0o600)
                output.write(data)
                output.flush()
                os.fsync(output.fileno())
            os.replace(temp, self.DATA, src_dir_fd=directory, dst_dir_fd=directory)
            created = False
            os.fsync(directory)
        finally:
            if created: os.unlink(temp, dir_fd=directory)

    def set_handling(self, call_record_id, status, expected_revision):
        # The revision is a compare-and-swap token, including across processes.
        if (not isinstance(call_record_id, str) or str(uuid.UUID(call_record_id)) != call_record_id or
                status not in self.HANDLING_STATES or type(expected_revision) is not int or
                not 0 <= expected_revision < self.MAX_REVISION):
            raise ValueError('invalid handling update')
        with self._mutex:
            directory = PrivateKeyStore(self.directory)._directory()
            try:
                lock = self._lock(directory)
                try:
                    records = self._read(directory)
                    for record in records:
                        if record['call_record_id'] != call_record_id: continue
                        current = record.get('handling', {'status': 'unhandled', 'revision': 0})
                        if current['revision'] != expected_revision:
                            raise HistoryConflict('stale handling revision')
                        record['handling'] = {'status': status, 'revision': expected_revision + 1}
                        self._write(directory, records)
                        return record
                    raise ValueError('unknown call identity')
                finally:
                    os.close(lock)
            finally:
                os.close(directory)

    def note_phone_hangup(self, call_record_id, result, *, source):
        """Add the hang-up result to the call's record, creating one if none was saved."""
        with self._mutex:
            directory = PrivateKeyStore(self.directory)._directory(create=True)
            try:
                lock = self._lock(directory)
                try:
                    records = self._read(directory)
                    record = next((r for r in records if r['call_record_id'] == call_record_id), None)
                    if record is None:
                        record = {'call_record_id': call_record_id,
                                  'observed_at': datetime.now(timezone.utc).isoformat(), 'source': source,
                                  'end_reason': self.PHONE_FAILURE_REASON, 'end_status': 'fault',
                                  'snapshot': 'unavailable', 'fields': None}
                        records.append(record)
                    record['phone_hangup'] = result
                    self._validate(record)
                    self._write(directory, records)
                finally:
                    os.close(lock)
            finally:
                os.close(directory)

    def note_phone_audio(self, call_record_id, summary):
        """Add phone audio counts to an existing call record; False when there is none."""
        self._validate_phone_audio(summary)
        with self._mutex:
            directory = PrivateKeyStore(self.directory)._directory(create=True)
            try:
                lock = self._lock(directory)
                try:
                    records = self._read(directory)
                    record = next((r for r in records if r['call_record_id'] == call_record_id), None)
                    if record is None:
                        return False
                    record['phone_audio'] = summary
                    self._validate(record)
                    self._write(directory, records)
                    return True
                finally:
                    os.close(lock)
            finally:
                os.close(directory)

    def save(self, record):
        with self._mutex:
            try:
                self._validate(record)
                directory = PrivateKeyStore(self.directory)._directory(create=True)
                try:
                    lock = self._lock(directory)
                    try:
                        records = self._read(directory)
                        for index, old in enumerate(records):
                            if old['call_record_id'] == record['call_record_id']:
                                old_value = {k: v for k, v in old.items()
                                             if k not in {'observed_at', 'handling', 'phone_hangup', 'phone_audio'}}
                                new_value = {k: v for k, v in record.items()
                                             if k not in {'observed_at', 'handling', 'phone_hangup', 'phone_audio'}}
                                if old_value != new_value:
                                    if (old['end_reason'] != self.ACTIVE_REASON or old['end_status'] != 'unconfirmed' or
                                            old['source'] != record['source'] or old['fields'] is None or record['fields'] is None):
                                        raise ValueError('conflicting call identity')
                                    for field, before in old['fields'].items():
                                        after = record['fields'][field]
                                        if after['revision'] < before['revision']:
                                            raise ValueError('stale reception revision')
                                        if after['revision'] == before['revision'] and (
                                                after['value'] != before['value'] or
                                                (before['state'] == 'confirmed' and after['state'] != 'confirmed')):
                                            raise ValueError('conflicting reception revision')
                                    updated = dict(record)
                                    for kept in ('handling', 'phone_hangup', 'phone_audio'):
                                        if kept in old: updated[kept] = old[kept]
                                    records[index] = updated
                                    self._write(directory, records)
                                self.last_write_status = 'saved'
                                return
                        self._write(directory, records + [record])
                    finally:
                        os.close(lock)
                finally:
                    os.close(directory)
                self.last_write_status = 'saved'
            except (OSError, ValueError, TypeError, UnicodeError):
                self.last_write_status = 'failed'
                raise
