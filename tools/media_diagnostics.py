"""Small, content-free observations for a single incoming call."""
import re
import time
import queue
from websockets.exceptions import ConnectionClosed

# These are local classifications, not arbitrary provider values. The first two
# codes predate this diagnostic; the others are named in Live's public guides.
LIVE_RECEIVE_BRANCHES = frozenset({'server_error', 'unexpected_session_started',
    'audio_before_started', 'delegation_before_started', 'response_before_started',
    'unexpected_startup_event', 'backend_response_failed', 'backend_response_incomplete',
    'backend_error', 'backend_call_capacity', 'backend_call_untracked', 'unknown'})
LIVE_BACKEND_FAILURES = frozenset({'backend_response_failed', 'backend_response_incomplete', 'backend_error'})
LIVE_CLIENT_REFERENCES = frozenset({'matched', 'missing', 'invalid', 'conflicting', 'ambiguous', 'untracked'})
LIVE_RESPONSE_REFERENCES = frozenset({'matched', 'missing', 'unmatched'})
LIVE_KNOWN_SERVER_CODES = frozenset({'responses_validation_failed', 'invalid_request',
    'unknown_parameter', 'immutable_field_update', 'tool_outputs_required',
    'function_call_outputs_required'})
# unknown is retained for histories created before missing/other were split.
LIVE_SERVER_CODES = LIVE_KNOWN_SERVER_CODES | {'unknown', 'missing', 'other'}
LIVE_CLIENT_COMMANDS = frozenset({'session.start', 'session.input_audio.append',
    'session.instructions.append', 'session.commentary.append', 'response.item.create',
    'response.create', 'session.close'})
LIVE_STATES = frozenset({'new', 'starting', 'active', 'closing', 'closed',
                         'finalization-unconfirmed', 'unknown'})


def valid_continuation_context(value):
    """Only fixed, local send-time classes; never wire IDs or result contents."""
    allowed = {
        'trigger': {'response_completed', 'pending_retry'},
        'calls': {'one', 'multiple'},
        'local_results': {'all_sent', 'incomplete', 'inconsistent'},
        'result_classes': {'applied', 'rejected', 'mixed', 'other', 'none'},
        'other_observed_responses': {'none', 'one', 'multiple'},
        'pending_outputs': {'none', 'one', 'multiple'},
        'prior_continuations': {'none', 'one', 'multiple'},
    }
    return (type(value) is dict and set(value) == set(allowed) and
            all(type(value[key]) is str and value[key] in choices for key, choices in allowed.items()))


_ERROR_TOKEN = re.compile(r'[a-z][a-z0-9_.]{0,63}')


def valid_server_error(value):
    """A Live error event's type, code and redacted ASCII message (voice_ai.safe_server_error)."""
    return (type(value) is dict and set(value) == {'type', 'code', 'message'} and
            all(value[key] is None or (type(value[key]) is str and _ERROR_TOKEN.fullmatch(value[key]))
                for key in ('type', 'code')) and
            (value['message'] is None or (type(value['message']) is str and 0 < len(value['message']) <= 200 and
                                          value['message'].isascii())))


def valid_live_errors(value):
    """Live errors the call went on after: at most eight, each with its time and command.

    v0.2.16 kept only rejected continuations (no branch); from v0.2.17 every
    recorded error has its local branch and may answer no command ('unknown').
    """
    keys = {'at_ms', 'monotonic_ms', 'monotonic_ns', 'client_command', 'type', 'code', 'message'}
    return (type(value) is list and 0 < len(value) <= 8 and
            all(type(item) is dict and set(item) in (keys, keys | {'branch'}) and
                all(type(item[k]) is int and item[k] >= 0 for k in ('at_ms', 'monotonic_ms', 'monotonic_ns')) and
                item['monotonic_ms'] == item['monotonic_ns'] // 1_000_000 and
                (item['client_command'] in LIVE_CLIENT_COMMANDS or
                 ('branch' in item and item['client_command'] == 'unknown')) and
                ('branch' not in item or item['branch'] in LIVE_RECEIVE_BRANCHES) and
                valid_server_error({k: item[k] for k in ('type', 'code', 'message')}) for item in value))


LIVE_RECOVERY_CAUSES = frozenset({'live-receive', 'live-closed-active', 'live-input-send'})


def valid_live_recovery(value):
    """The one automatic Live reconnection of a call: when, why, and whether it worked."""
    return (type(value) is dict and set(value) == {'at_ms', 'monotonic_ms', 'monotonic_ns', 'cause', 'result'} and
            all(type(value[k]) is int and value[k] >= 0 for k in ('at_ms', 'monotonic_ms', 'monotonic_ns')) and
            value['monotonic_ms'] == value['monotonic_ns'] // 1_000_000 and
            value['cause'] in LIVE_RECOVERY_CAUSES and value['result'] in ('reconnected', 'failed'))


def valid_live_receive(value):
    keys = {'branch', 'server_code', 'state', 'delegation_mode',
            'audio_enabled', 'audio_gated', 'pending_count'}
    if (type(value) is not dict or not keys <= set(value) or
            set(value) - keys - {'client_command', 'client_reference', 'response_reference', 'continuation_context',
                                 'server_error'}):
        return False
    if 'server_error' in value and (value['branch'] != 'server_error' or not valid_server_error(value['server_error'])):
        return False
    branch, server_code = value['branch'], value['server_code']
    return (type(branch) is str and branch in LIVE_RECEIVE_BRANCHES and
            type(server_code) is str and
            (server_code in LIVE_SERVER_CODES if branch == 'server_error' else server_code == 'not_applicable') and
            ('client_command' not in value or
             (type(value['client_command']) is str and
              (value['client_command'] in LIVE_CLIENT_COMMANDS | {'unknown'} if branch == 'server_error'
               else value['client_command'] == 'not_applicable'))) and
            ('client_reference' not in value or
             (branch == 'server_error' and type(value['client_reference']) is str and
              value['client_reference'] in LIVE_CLIENT_REFERENCES and 'client_command' in value and
              ((value['client_reference'] == 'matched') == (value['client_command'] in LIVE_CLIENT_COMMANDS)))) and
            ('response_reference' not in value or
             (branch in LIVE_BACKEND_FAILURES and type(value['response_reference']) is str and
              value['response_reference'] in LIVE_RESPONSE_REFERENCES)) and
            ('continuation_context' not in value or
             (branch == 'server_error' and value.get('client_command') == 'response.create' and
              value.get('client_reference') == 'matched' and value['delegation_mode'] == 'responses' and
              valid_continuation_context(value['continuation_context']))) and
            type(value['state']) is str and value['state'] in LIVE_STATES and
            value['delegation_mode'] in ('client', 'responses', 'unknown') and
            type(value['audio_enabled']) is bool and type(value['audio_gated']) is bool and
            type(value['pending_count']) is int and 0 <= value['pending_count'] <= 16)


def clock():
    # Wall time permits correlation with the controller; monotonic time orders
    # local observations without assuming that the wall clock never changed.
    monotonic = time.monotonic_ns()
    return {'at_ms': time.time_ns() // 1_000_000,
            'monotonic_ms': monotonic // 1_000_000, 'monotonic_ns': monotonic}


def exception_class(error):
    if error is None:
        return None
    # No exception message, provider response, path, frame, or credential.
    if isinstance(error, queue.Full):
        return 'QueueFull'
    for cls in (TimeoutError, ConnectionResetError, BrokenPipeError, ConnectionClosed,
                ConnectionError, OSError, ValueError, RuntimeError, KeyError, TypeError):
        if isinstance(error, cls):
            return cls.__name__
    return 'Exception'


def fault(source, code, error=None):
    cause, seen = error, set()
    while cause is not None and id(cause) not in seen:
        seen.add(id(cause))
        if cause.__cause__ is None:
            break
        cause = cause.__cause__
    def errno(exc):
        number = getattr(exc, 'errno', None)
        return number if type(number) is int and 0 <= number <= 65535 else None
    result = {**clock(), 'source': source, 'code': code,
              'error_class': exception_class(error), 'error_errno': errno(error),
              'cause_class': exception_class(cause), 'cause_errno': errno(cause)}
    detail = getattr(error, '_denwamate_receive_diagnostic', None)
    if source == 'live-peer' and code == 'live-receive' and valid_live_receive(detail):
        result['live_receive'] = dict(detail)
    return result


def millis(value):
    return int(value * 1000) if value else None


def validate(value):
    """Validate the persisted shape without accepting arbitrary diagnostic text."""
    def integer(number, nullable=False):
        return (number is None and nullable) or (type(number) is int and number >= 0)

    def timestamp(item):
        return (integer(item.get('at_ms')) and integer(item.get('monotonic_ms')) and
                integer(item.get('monotonic_ns')) and item['monotonic_ms'] == item['monotonic_ns'] // 1_000_000)

    def live_queue(item):
        if item is None:
            return True
        keys = {'at_ms', 'monotonic_ms', 'monotonic_ns', 'created_at_ms', 'created_monotonic_ms',
                'queued', 'capacity', 'dropped', 'cleared', 'packets',
                'input_sent', 'last_input_received_ms', 'last_input_sent_ms', 'last_output_sent_ms'}
        return (isinstance(item, dict) and set(item) == keys and timestamp(item) and
                all(integer(item[k]) for k in ('created_at_ms', 'created_monotonic_ms', 'queued', 'capacity',
                                               'dropped', 'cleared', 'packets', 'input_sent')) and
                item['queued'] <= item['capacity'] and
                all(integer(item[k], True) for k in ('last_input_received_ms', 'last_input_sent_ms', 'last_output_sent_ms')))

    def external_queue(item):
        if item is None:
            return True
        keys = {'at_ms', 'monotonic_ms', 'monotonic_ns', 'created_at_ms', 'created_monotonic_ms',
                'input_queued', 'output_queued', 'capacity', 'counts',
                'last_input_sent_ms', 'last_output_sent_ms'}
        counts = {'input_overflow', 'output_overflow', 'input_stale', 'output_stale',
                  'input_before_admission', 'input_forwarded', 'output_forwarded'}
        return (isinstance(item, dict) and set(item) == keys and timestamp(item) and
                all(integer(item[k]) for k in ('created_at_ms', 'created_monotonic_ms',
                                               'input_queued', 'output_queued', 'capacity')) and
                item['input_queued'] <= item['capacity'] and item['output_queued'] <= item['capacity'] and
                isinstance(item['counts'], dict) and set(item['counts']) == counts and
                all(integer(n) for n in item['counts'].values()) and
                all(integer(item[k], True) for k in ('last_input_sent_ms', 'last_output_sent_ms')))

    classes = {None, 'QueueFull', 'TimeoutError', 'ConnectionResetError', 'BrokenPipeError', 'ConnectionClosed', 'ConnectionError',
               'OSError', 'ValueError', 'RuntimeError', 'KeyError', 'TypeError', 'Exception'}
    sources = {'live-peer', 'live-transport', 'external-pcm', 'local-caller', 'media-monitor', 'managed-audio'}
    codes = {'input-udp-receive', 'input-queue-or-udp', 'input-queue-overflow', 'startup-input-timeout', 'input-queue-stale',
             'input-rejected', 'live-input-send', 'live-receive', 'live-closed-active', 'output-udp-send',
             'route-unspecified', 'external-disconnected', 'caller-socket', 'ami-control-lost', 'relay-exited',
             'pbx-exited', 'live-route', 'multiple-observed', 'managed-audio-failed', 'adapter-unhealthy',
             'adapter-start-or-check', 'writer-failed', 'writer-overflow', 'writer-timeout'}
    request_sources = {'media-monitor', 'time-limit-monitor', 'console-stop', 'console-action', 'console-cancel',
                       'console-close', 'no-response-worker', 'reception-worker', 'incoming-runner', 'unknown'}
    reasons = {'media-fault', 'channel-ended', 'time-limit', 'test-stop', 'local-end', 'local-bye',
               'mobile-channel-ended', 'reception-complete', 'no-response', 'other'}
    base = {'version', 'connection_generation', 'first_error', 'end_request', 'live_queue', 'external_queue'}
    if (not isinstance(value, dict) or not base <= set(value) or set(value) - base - {'live_errors', 'live_recovery'} or
            ('live_errors' in value and not valid_live_errors(value['live_errors'])) or
            ('live_recovery' in value and not valid_live_recovery(value['live_recovery'])) or
            value['version'] != 1 or not integer(value['connection_generation']) or value['connection_generation'] == 0 or
            not live_queue(value['live_queue']) or not external_queue(value['external_queue'])):
        raise ValueError('invalid media diagnostic')
    first = value['first_error']
    if first is not None:
        required = {'at_ms', 'monotonic_ms', 'monotonic_ns', 'source', 'code', 'error_class', 'error_errno', 'cause_class', 'cause_errno'}
        if (not isinstance(first, dict) or not required <= set(first) or
                set(first) - required - {'live_queue', 'external_queue', 'live_receive'} or not timestamp(first) or
                first['source'] not in sources or first['code'] not in codes or
                first['error_class'] not in classes or first['cause_class'] not in classes or
                not all(integer(first[k], True) and (first[k] is None or first[k] <= 65535)
                        for k in ('error_errno', 'cause_errno')) or
                not live_queue(first.get('live_queue')) or not external_queue(first.get('external_queue')) or
                ('live_receive' in first and (first['source'] != 'live-peer' or first['code'] != 'live-receive' or
                                              not valid_live_receive(first['live_receive'])))):
            raise ValueError('invalid media fault')
    request = value['end_request']
    triggers = {None, 'incoming-timeout', 'elapsed-limit', 'usage-limit', 'media-fault', 'interrupted',
                'incoming-fault', 'cleanup-unconfirmed', 'other'}
    if (not isinstance(request, dict) or set(request) != {'at_ms', 'monotonic_ms', 'monotonic_ns', 'source', 'reason', 'trigger'} or
            not timestamp(request) or request['source'] not in request_sources or request['reason'] not in reasons or
            request['trigger'] not in triggers):
        raise ValueError('invalid finish request')
