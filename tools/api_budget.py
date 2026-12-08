"""Persistent, deliberately fail-closed campaign observations, not an invoice."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
import threading
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

from private_store import PrivateKeyStore


LIMIT = Decimal('30')
RESERVE = Decimal('1')
LIVE_PER_MINUTE = Decimal('0.05')
# Observed cumulative seconds, not verified final usage or invoice amounts.
HISTORY = (None, 0, 54, 54, 54)
DEFAULT_DIRECTORY = Path(os.environ.get('DENWAMATE_PRIVATE', '/home/user/_temp/DenwaMate')) / 'budget-private'
MAX_BYTES = 1024 * 1024
MAX_RECORDS = 2000
TOKEN_FIELDS = ('input_tokens', 'output_tokens', 'total_tokens', 'cached_tokens', 'cache_write_tokens')
HISTORY_EARLIEST = '2026-11-10T00:00:00Z'  # Earlier than all five recorded local trials.
HISTORY_LATEST = '2026-11-11T16:39:38Z'    # After the five, not a provider billing cutoff.
OUTPUT_TOKENS = 1024
# The request size is enforced locally. The token figure is a conservative
# planning assumption, not a provider-enforced input-token or dollar cap.
PRIVATE_RESPONSE_CALLS = 4
PRIVATE_RESPONSE_INPUT_BYTES = 65536
PRIVATE_RESPONSE_INPUT_TOKENS = 65536
PRIVATE_RESPONSE_CONDITIONS = {'private_response_calls': PRIVATE_RESPONSE_CALLS,
                               'private_response_input_bytes': PRIVATE_RESPONSE_INPUT_BYTES,
                               'private_response_input_tokens': PRIVATE_RESPONSE_INPUT_TOKENS,
                               'private_response_output_tokens': OUTPUT_TOKENS,
                               # Recovery reviews share this same finite call
                               # allowance and durable journal; the extra
                               # socket is attached to the existing session.
                               'private_recovery_review_shared_allowance': True,
                               'private_sideband_attach_connections': 1,
                               # A disclosed planning reserve, not an official
                               # price or provider-enforced charge ceiling.
                               'private_sideband_reserve_usd': '1'}
EXTERNAL_SELF_CONFIRMATION = 'external-self-confirmation'
BROWSER_USER_OPERATION = 'browser-user-operation'
PHONE_USER_OPERATION = 'phone-user-operation'
EXTERNAL_PRICE_EXPIRES_AT = '2026-11-16T14:59:59Z'
EXTERNAL_RESPONSE_STOP = 10
CONVERSATION_SECONDS = 300
CONVERSATION_USAGE_SECONDS = 420
STARTUP_GRACE_SECONDS = 60
CLOSE_GRACE_SECONDS = 20
# The technical probe is a separate source-bound browser/private scenario.
# Its elapsed time includes startup and cleanup, not just connected media.
TECHNICAL_SECONDS = 120
TECHNICAL_USAGE_SECONDS = 120
TECHNICAL_MODE = 'private-browser-120-v1'
# This is an observed stop request, not a provider-side response or cost cap.
MANAGED_STOP_CONDITIONS = {'managed_stop_mode': 'unique-created-v1', 'managed_stop_observed_responses': 10}
MANAGED_STOP_DELAY_CALLS = 12
PLAN_FIELDS = ('input_tokens', 'calls', 'plan_basis', 'delay_seconds', 'delay_calls', 'delay_basis', 'price_confirmed')
AGGREGATE_FIELDS = {'kind', 'source', 'organization', 'project', 'period_start', 'period_end', 'observed_at',
                    'amount', 'history_included', 'account_confirmed', 'records', 'coverage_evidence'}
PLAN_PRICE_FIELDS = ('live_price_source', 'responses_price_source', 'price_conditions', 'price_observed_at')
PLAN_SUBMISSION_FIELDS = {'organization', 'project', 'conditions', *PLAN_FIELDS, *PLAN_PRICE_FIELDS}
RISK_FIELDS = {'attempt_id', 'source_ref', 'source_sha256', 'conditions', 'observed_at',
                'live_max_seconds', 'responses_max_calls', 'responses_max_input_tokens',
                'responses_max_output_tokens', 'live_basis', 'responses_basis'}
HISTORICAL_RISK_FIELDS = {'kind', 'source_ref', 'source_sha256', 'observation', 'basis',
                          'live_seconds', 'response_calls', 'response_input_tokens', 'response_output_tokens',
                          'stop_observed_responses'}
OBSERVATION_FIELDS = ('source', 'organization', 'project', 'period_start', 'period_end', 'observed_at', 'amount')
RISK_CONDITIONS = ('model', 'voice', 'backend', 'backend_model', 'media', 'source', 'managed_audio',
                   'incoming_technology', 'incoming_local_caller', 'incoming_external_consent',
                   'incoming_profile', 'incoming_sip_profile', 'allow_backend_charges', 'incoming_wait',
                   'elapsed', 'usage', 'output_tokens', 'retry', 'live_usd_per_minute',
                   'input_usd_per_million', 'output_usd_per_million', 'input_multiplier',
                   'output_multiplier', 'live_multiplier')


def phone_settings_approved(args):
    """Normal user-operated reception: the smartphone worker or the fixed line."""
    return _worker_phone_settings_approved(args) or fixed_line_settings_approved(args)


def fixed_line_settings_approved(args):
    """Fixed-line (HGW IP extension) standby, operated by the user like the phone."""
    from windows_phone.normal_policy import MODE, valid_seconds
    from fixed_line import FixedLineSettings
    settings = getattr(args, "incoming_fixed_line", None)
    return (getattr(args, "budget_mode", None) == MODE and isinstance(settings, FixedLineSettings) and
            getattr(args, "incoming_phone_factory", None) is None and
            valid_seconds(args.max_elapsed) and valid_seconds(args.max_usage_seconds) and
            args.phone_audio_consent is True and args.phone_cost_consent is True and
            args.media == "incoming" and args.incoming_technology == "PJSIP" and
            args.incoming_caller_source == "fixed-line" and args.incoming_external_consent is False and
            args.incoming_local_caller is False and args.incoming_browser_audio is False and
            args.incoming_managed_audio is False and args.personal_browser_grant is False and
            args.external_cost_confirmed is False and
            args.incoming_wait == settings.ring_seconds and
            (args.incoming_private_proxy is False or
             (args.incoming_private_proxy is True and getattr(args, 'voice_provider', 'openai') == 'openai' and
              args.allow_backend_charges is True and args.backend_model == 'gpt-6-luna')) and
            args.incoming_technical_short is False and args.incoming_managed_response_stop is False and
            args.incoming_conversation_timed is False and args.incoming_live_capture_directory is None)


def _worker_phone_settings_approved(args):
    from windows_phone.normal_policy import MODE, NormalWorker, valid_seconds
    return (getattr(args, "budget_mode", None) == MODE and
            isinstance(getattr(args, "incoming_phone_factory", None), NormalWorker) and
            valid_seconds(args.max_elapsed) and valid_seconds(args.max_usage_seconds) and
            args.phone_audio_consent is True and args.phone_cost_consent is True and
            args.media == "incoming" and args.incoming_technology == "Local" and
            args.incoming_caller_source == "external-pcm" and args.incoming_external_consent is True and
            args.incoming_local_caller is True and args.incoming_browser_audio is False and
            args.incoming_managed_audio is False and args.personal_browser_grant is False and
            args.external_cost_confirmed is False and
            (args.incoming_private_proxy is False or
             (args.incoming_private_proxy is True and getattr(args, 'voice_provider', 'openai') == 'openai' and
              args.allow_backend_charges is True and args.backend_model == 'gpt-6-luna')) and
            args.incoming_technical_short is False and args.incoming_managed_response_stop is False and
            args.incoming_conversation_timed is False and args.incoming_live_capture_directory is None)


def _runtime_fingerprint():
    """Bind plans to the actual runner/adapter/budget source, not just model names."""
    directory = Path(__file__).parent
    digest = hashlib.sha256()
    for name in ('api_budget.py', 'api_setup.py', 'poc_server.py', 'live_trial.py', 'incoming_trial.py',
                 'voice_ai.py', 'gemini_live.py', 'private_audio.py', 'live_transport.py', 'media_diagnostics.py', 'local_caller.py', 'reception_history.py',
                 'external_audio.py', 'external_pcm_bridge.py', 'desktop_dots_trial.py',
                 'dots_nonbilling_probe.py', 'private_browser_short_trial.py',
                 'windows_phone/normal_policy.py', 'windows_phone/normal_release.py',
                 'windows_phone/package_status.py', 'windows_phone/worker.cpp'):
        digest.update(name.encode('ascii') + b'\0' + (directory / name).read_bytes() + b'\0')
    for path in sorted((directory / "windows_phone").glob("*.hpp")):
        digest.update(path.name.encode('ascii') + b'\0' + path.read_bytes() + b'\0')
    # IncomingConsole compiles this source for each call. A plan bound only to
    # Python could otherwise silently admit different reception/media code.
    digest.update(b'../src/main.rs\0' + (directory.parent / 'src' / 'main.rs').read_bytes() + b'\0')
    # These files now participate in the PC closing and its playback receipt.
    # Bind them to the same already-authorized runner snapshot.
    for relative in ('web/app.js', 'web/audio-worklet.js', 'fixtures/reception-closing.wav'):
        digest.update(relative.encode('ascii') + b'\0' + (directory.parent / relative).read_bytes() + b'\0')
    return digest.hexdigest()


# A running server must not register or use a plan for source changed underneath it.
_LOADED_FINGERPRINT = _runtime_fingerprint()


def developer_plan_conditions(scenario='dots', sip_binding=None, *, private_proxy=False, technical_short=False,
                              managed_response_stop=False):
    """Public conditions for one captured natural-conversation trial."""
    conditions = {'model': 'gpt-live-1', 'voice': 'harema', 'backend': 'responses',
            'backend_model': 'gpt-6-luna', 'media': 'incoming', 'source': 'external-pcm',
            'managed_audio': True, 'incoming_technology': 'Local', 'incoming_local_caller': True,
            'incoming_external_consent': True, 'incoming_profile': None, 'incoming_sip_profile': None,
            'allow_backend_charges': True, 'elapsed': CONVERSATION_SECONDS, 'usage': CONVERSATION_USAGE_SECONDS, 'incoming_wait': 30,
            'output_tokens': OUTPUT_TOKENS, 'retry': False,
            'live_usd_per_minute': str(LIVE_PER_MINUTE), 'input_usd_per_million': '0.125',
            'output_usd_per_million': '0.5', 'input_multiplier': '4.4', 'output_multiplier': '3.3',
            'live_multiplier': '1.1', 'runtime_sha256': _LOADED_FINGERPRINT}
    if type(private_proxy) is not bool or type(technical_short) is not bool or type(managed_response_stop) is not bool:
        raise ValueError('invalid private Responses mode')
    if managed_response_stop and not technical_short:
        raise ValueError('managed observation stop requires the short private browser trial')
    if technical_short and (scenario != 'browser' or sip_binding is not None or not private_proxy):
        raise ValueError('short technical trial requires browser and private Responses')
    if private_proxy:
        conditions.update(PRIVATE_RESPONSE_CONDITIONS)
    if technical_short:
        conditions.update(elapsed=TECHNICAL_SECONDS, usage=TECHNICAL_USAGE_SECONDS,
                          timing_mode=TECHNICAL_MODE, close_reserve_seconds=CLOSE_GRACE_SECONDS)
    if managed_response_stop:
        conditions.update(MANAGED_STOP_CONDITIONS)
    if scenario == 'pjsip':
        if not isinstance(sip_binding, str) or not re.fullmatch(r'[0-9a-f]{32}', sip_binding):
            raise ValueError('captured PJSIP binding required')
        conditions.update(source='pjsip', managed_audio=False, incoming_technology='PJSIP',
                          incoming_local_caller=False, incoming_external_consent=False,
                          incoming_sip_profile=sip_binding)
    elif scenario == 'browser' and sip_binding is None:
        conditions.update(managed_audio=False)
    elif scenario != 'dots' or sip_binding is not None:
        raise ValueError('unknown developer plan scenario')
    return conditions


def _expected_plan_conditions(conditions):
    private = isinstance(conditions, dict) and bool(set(conditions) & set(PRIVATE_RESPONSE_CONDITIONS))
    technical = isinstance(conditions, dict) and 'timing_mode' in conditions
    managed_stop = isinstance(conditions, dict) and bool(set(conditions) & set(MANAGED_STOP_CONDITIONS))
    if isinstance(conditions, dict) and conditions.get('source') == 'pjsip':
        return developer_plan_conditions('pjsip', conditions.get('incoming_sip_profile'), private_proxy=private, technical_short=technical, managed_response_stop=managed_stop)
    if isinstance(conditions, dict) and conditions.get('source') == 'external-pcm' and conditions.get('managed_audio') is False:
        return developer_plan_conditions('browser', private_proxy=private, technical_short=technical, managed_response_stop=managed_stop)
    return developer_plan_conditions(private_proxy=private, technical_short=technical, managed_response_stop=managed_stop)


def _now():
    return datetime.now(timezone.utc)


def _utc(value):
    if not isinstance(value, str) or not re.fullmatch(r'\d{4}-\d\d-\d\dT\d\d:\d\d(?::\d\d)?Z', value):
        raise ValueError('UTC timestamp required')
    try:
        return datetime.fromisoformat(value[:-1] + '+00:00')
    except ValueError:
        raise ValueError('invalid UTC timestamp') from None


def _stamp():
    return _now().isoformat(timespec='seconds').replace('+00:00', 'Z')


def external_price_status():
    """The original, fixed price evidence expires independently of cost consent."""
    try:
        expiry = _utc(EXTERNAL_PRICE_EXPIRES_AT)
        if expiry != _utc('2026-11-16T14:59:59Z'):
            return 'price_unknown'
        now = _now()
        if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
            return 'price_unknown'
        return 'valid' if now.astimezone(timezone.utc) < expiry else 'price_expired'
    except (ValueError, TypeError, OverflowError, AttributeError):
        return 'price_unknown'


# The ordinary PC conversation may also use Gemini Live; the same Live model
# structures the reception. Older experiment routes remain OpenAI only.
GEMINI_BROWSER_SETTINGS = ('gemini-3.8-live', 'Kore', 'gemini-3.8-live')


def _browser_settings_approved(args, mode):
    """Check the captured browser-caller settings for the specified route."""
    normal = mode == BROWSER_USER_OPERATION
    timing = (None, None) if normal else (CONVERSATION_SECONDS, CONVERSATION_USAGE_SECONDS)
    provider = getattr(args, 'voice_provider', 'openai')
    expected = (GEMINI_BROWSER_SETTINGS if normal and provider == 'gemini' else
                ('gpt-live-1.1' if normal else 'gpt-live-1', 'harema', 'gpt-6-luna'))
    return (
        provider in ('openai', 'gemini') and
        getattr(args, 'budget_mode', None) == mode and
        getattr(args, 'external_cost_confirmed', None) is True and
        (args.model, args.voice, args.backend_model, args.max_elapsed, args.max_usage_seconds) ==
            (*expected, *timing) and
        (args.media, args.incoming_caller_source, args.incoming_managed_audio, args.incoming_wait,
         args.incoming_technology, args.incoming_local_caller, args.incoming_external_consent,
         args.incoming_profile, args.incoming_sip_profile, args.allow_backend_charges,
         args.incoming_browser_audio, args.incoming_conversation_timed) ==
            ('incoming', 'external-pcm', False, 30, 'Local', True, True, None, None, True, True, not normal) and
        OUTPUT_TOKENS == 1024 and
        (getattr(args, 'personal_browser_grant', False) is False or
         (getattr(args, 'personal_browser_grant', None) is True and
          getattr(args, 'incoming_private_proxy', None) is False and
          getattr(args, 'incoming_technical_short', None) is False and
          getattr(args, 'incoming_managed_response_stop', None) is False and
          getattr(args, 'incoming_fixed_test_greeting', None) is False and
          getattr(args, 'incoming_live_capture_directory', None) is None))
    )


def external_settings_approved(args):
    return _browser_settings_approved(args, EXTERNAL_SELF_CONFIRMATION)


def browser_user_settings_approved(args):
    return (getattr(args, 'personal_browser_grant', False) is False and
            getattr(args, 'incoming_technical_short', False) is False and
            getattr(args, 'incoming_managed_response_stop', False) is False and
            getattr(args, 'incoming_live_capture_directory', None) is None and
            getattr(args, 'incoming_fixed_test_greeting', False) is False and
            _browser_settings_approved(args, BROWSER_USER_OPERATION))


def _text(value, minimum=1, maximum=160):
    if (not isinstance(value, str) or not minimum <= len(value.strip()) <= maximum or
            any(ord(char) < 32 for char in value) or re.search(r'\bsk-[A-Za-z0-9_-]+', value)):
        raise ValueError('invalid description')
    return value.strip()


def _scope(item):
    for key in ('organization', 'project'):
        value = _text(item[key], 2, 80).casefold()
        unknown_or_mixed = (value in {'none', 'all', '全体', '全project'} or
            not any(char.isalnum() for char in value) or
            re.search(r'(?:^|[\s_\-/])(?:unknown|unconfirmed|mixed|multiple)(?:$|[\s_\-/])|'
                      r'(?:^|[\s_\-/])all[\s_\-/]+projects?(?:$|[\s_\-/])|不明|未確認|混在|複数|すべて|全て', value) or
            (key == 'project' and re.search(r'[,，、;/|+]', value)))
        if unknown_or_mixed:
            raise ValueError('unidentified or mixed scope')


def _developer_plan(plan):
    """Validate stored evidence structurally; applicability is checked separately."""
    expected_fields = PLAN_SUBMISSION_FIELDS | {'kind', 'captured_at', 'revision', 'record_ids'}
    if (not isinstance(plan, dict) or set(plan) not in (expected_fields, expected_fields | {'unconfirmed_bounds'},
                                                        expected_fields | {'historical_risk'},
                                                        expected_fields | {'historical_risk', 'successor'}) or
            plan['kind'] != 'developer-v1' or not isinstance(plan['revision'], str) or
            not re.fullmatch(r'[0-9a-f]{32}', plan['revision'])):
        raise ValueError('invalid developer plan')
    ids = plan['record_ids']
    if (not isinstance(ids, list) or len(ids) > MAX_RECORDS or
            any(not isinstance(ident, str) or not re.fullmatch(r'[0-9a-f]{32}', ident) for ident in ids) or
            len(ids) != len(set(ids))):
        raise ValueError('invalid plan attempt boundary')
    _scope(plan)
    for key in ('plan_basis', 'delay_basis', 'price_conditions'):
        value = _text(plan[key], 30, 300)
        if re.search(r'\b(?:unknown|unconfirmed|tbd)\b|不明|未確認', value, re.IGNORECASE):
            raise ValueError('plan evidence incomplete')
    for key, source in (('live_price_source', 'https://developers.openai.com/api/docs/models/gpt-live-1'),
                        ('responses_price_source', 'https://developers.openai.com/api/docs/models/gpt-6-luna')):
        if _text(plan[key], 20, 300) != source:
            raise ValueError('price source required')
    captured, priced = _utc(plan['captured_at']), _utc(plan['price_observed_at'])
    if priced > captured:
        raise ValueError('price capture after plan')
    conditions = plan['conditions']
    expected = _expected_plan_conditions(conditions)
    if not isinstance(conditions, dict) or set(conditions) != set(expected):
        raise ValueError('invalid plan conditions')
    for key, value in expected.items():
        if type(conditions[key]) is not type(value):
            raise ValueError('invalid plan condition type')
        if isinstance(value, str):
            _text(conditions[key], 1, 160)
    if not re.fullmatch(r'[0-9a-f]{64}', conditions['runtime_sha256']):
        raise ValueError('invalid plan runtime')
    if (type(plan['input_tokens']) is not int or not 1 <= plan['input_tokens'] <= 922000 or
            type(plan['calls']) is not int or not 1 <= plan['calls'] <= 1000 or
            type(plan['delay_calls']) is not int or not 1 <= plan['delay_calls'] <= 1000 or
            _number(plan['delay_seconds']) is None or not 0 < Decimal(str(plan['delay_seconds'])) <= 3600 or
            plan['price_confirmed'] is not True):
        raise ValueError('invalid plan assumptions')
    if 'managed_stop_mode' in conditions and (
            'successor' not in plan or not isinstance(plan.get('historical_risk'), dict) or
            plan['historical_risk'].get('stop_observed_responses') is not None or
            plan['calls'] != MANAGED_STOP_CONDITIONS['managed_stop_observed_responses'] or
            plan['input_tokens'] < 30000 or plan['delay_calls'] < MANAGED_STOP_DELAY_CALLS or
            Decimal(str(plan['delay_seconds'])) < 120):
        raise ValueError('managed observation stop assumptions incomplete')
    if 'unconfirmed_bounds' in plan:
        bounds = plan['unconfirmed_bounds']
        if not isinstance(bounds, list) or len(bounds) > MAX_RECORDS:
            raise ValueError('invalid unconfirmed bounds')
        seen = set()
        for bound in bounds:
            if not isinstance(bound, dict) or set(bound) != RISK_FIELDS:
                raise ValueError('invalid unconfirmed bound')
            ident = bound['attempt_id']
            if ident not in ids or ident in seen:
                raise ValueError('invalid bound attempt')
            seen.add(ident)
            _text(bound['source_ref'], 20, 300)
            if not isinstance(bound['source_sha256'], str) or not re.fullmatch(r'[0-9a-f]{64}', bound['source_sha256']):
                raise ValueError('invalid bound source fingerprint')
            for name in ('live_basis', 'responses_basis'):
                basis = _text(bound[name], 40, 300)
                if re.search(r'\b(?:unknown|unconfirmed|tbd)\b|不明|未確認', basis, re.IGNORECASE):
                    raise ValueError('unconfirmed bound lacks evidence')
            if _utc(bound['observed_at']) > captured:
                raise ValueError('bound evidence captured after plan')
            bound_conditions = bound['conditions']
            expected_conditions = {key: plan['conditions'][key] for key in RISK_CONDITIONS}
            if (not isinstance(bound_conditions, dict) or bound_conditions != expected_conditions or
                    any(type(bound_conditions[key]) is not type(value) for key, value in expected_conditions.items())):
                raise ValueError('bound conditions mismatch')
            if (_number(bound['live_max_seconds']) is None or
                    not 0 < Decimal(str(bound['live_max_seconds'])) <= 86400 or
                    type(bound['responses_max_calls']) is not int or not 1 <= bound['responses_max_calls'] <= 1000 or
                    type(bound['responses_max_input_tokens']) is not int or not 1 <= bound['responses_max_input_tokens'] <= 922000 or
                    type(bound['responses_max_output_tokens']) is not int or
                    not OUTPUT_TOKENS <= bound['responses_max_output_tokens'] <= 1000000):
                raise ValueError('invalid bound limits')
    if 'historical_risk' in plan:
        risk = plan['historical_risk']
        if not isinstance(risk, dict) or set(risk) != HISTORICAL_RISK_FIELDS or risk['kind'] != 'historical-stress-v1':
            raise ValueError('invalid historical risk assumption')
        _text(risk['source_ref'], 20, 300)
        if not isinstance(risk['source_sha256'], str) or not re.fullmatch(r'[0-9a-f]{64}', risk['source_sha256']):
            raise ValueError('invalid historical risk source fingerprint')
        _text(risk['basis'], 40, 300)
        observation = risk['observation']
        if not isinstance(observation, dict) or set(observation) != set(OBSERVATION_FIELDS):
            raise ValueError('invalid risk observation')
        _scope(observation)
        start, end, observed = (_utc(observation[k]) for k in ('period_start', 'period_end', 'observed_at'))
        if (observation['source'] not in ('dashboard', 'csv-view') or
                (observation['organization'], observation['project']) != (plan['organization'], plan['project']) or
                not start < end <= observed <= captured or _number(observation['amount']) is None):
            raise ValueError('invalid risk observation')
        if (_number(risk['live_seconds']) is None or not 0 < Decimal(str(risk['live_seconds'])) <= 86400 or
                type(risk['response_calls']) is not int or not 1 <= risk['response_calls'] <= 1000 or
                type(risk['response_input_tokens']) is not int or not 1 <= risk['response_input_tokens'] <= 922000 or
                type(risk['response_output_tokens']) is not int or not OUTPUT_TOKENS <= risk['response_output_tokens'] <= 1000000 or
                (risk['stop_observed_responses'] is not None and
                 (type(risk['stop_observed_responses']) is not int or risk['stop_observed_responses'] != 10))):
            raise ValueError('invalid historical risk assumptions')
    if 'successor' in plan:
        successor = plan['successor']
        if (not isinstance(successor, dict) or set(successor) != {'parent_revision', 'prior_attempt_id'} or
                not all(isinstance(successor[key], str) and re.fullmatch(r'[0-9a-f]{32}', successor[key])
                        for key in successor)):
            raise ValueError('invalid successor boundary')
    return plan


def _developer_plan_applicable(plan, now, organization=None, project=None):
    if (not plan or plan.get('kind') != 'developer-v1' or
            (organization is not None and (plan['organization'], plan['project']) != (organization, project)) or
            plan['conditions'] != _expected_plan_conditions(plan['conditions']) or _runtime_fingerprint() != _LOADED_FINGERPRINT):
        return False
    captured, priced = _utc(plan['captured_at']), _utc(plan['price_observed_at'])
    risk = plan.get('historical_risk')
    return (priced <= captured <= now and now - priced <= timedelta(hours=24) and now - captured <= timedelta(hours=24) and
            (not risk or (_utc(risk['observation']['observed_at']) <= now and
                          now - _utc(risk['observation']['observed_at']) <= timedelta(hours=24))) and
            all(_utc(bound['observed_at']) <= now and now - _utc(bound['observed_at']) <= timedelta(hours=24)
                for bound in plan.get('unconfirmed_bounds', [])))


def _risk_plan_identity(plan):
    """The same economic assumptions cannot be reused by relabelling evidence."""
    risk = plan['historical_risk']
    conditions = {key: value for key, value in plan['conditions'].items() if key != 'runtime_sha256'}
    # Adding a private-call budget must not make a consumed historical-risk
    # assumption reusable under a new label.
    for key in PRIVATE_RESPONSE_CONDITIONS:
        conditions.pop(key, None)
    for key in MANAGED_STOP_CONDITIONS:
        conditions.pop(key, None)
    # Shrinking a future run does not make the same historic exposure reusable.
    if conditions.pop('timing_mode', None) is not None:
        conditions.pop('close_reserve_seconds', None)
        conditions.update(elapsed=CONVERSATION_SECONDS, usage=CONVERSATION_USAGE_SECONDS)
    if conditions['source'] == 'pjsip':
        # A new captured profile identity is not a new economic risk assumption.
        conditions['incoming_sip_profile'] = 'captured-pjsip-profile'
    identity = {'organization': plan['organization'], 'project': plan['project'], 'conditions': conditions,
                'input_tokens': plan['input_tokens'], 'calls': plan['calls'],
                'delay_seconds': str(Decimal(str(plan['delay_seconds'])).normalize()), 'delay_calls': plan['delay_calls'],
                'live_seconds': str(Decimal(str(risk['live_seconds'])).normalize()),
                'response_calls': risk['response_calls'], 'response_input_tokens': risk['response_input_tokens'],
                'response_output_tokens': risk['response_output_tokens'],
                'stop_observed_responses': risk['stop_observed_responses']}
    return hashlib.sha256(json.dumps(identity, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def _risk_plan_identities(plan):
    """Recognize the same historical exposure across both supported media routes.

    Keep the original Dots identity so already-consumed historical plans do not
    become reusable when PJSIP support is introduced.
    """
    route_fields = ('source', 'managed_audio', 'incoming_technology', 'incoming_local_caller',
                    'incoming_external_consent', 'incoming_sip_profile')
    identities = set()
    for route in (developer_plan_conditions(), developer_plan_conditions('browser'), developer_plan_conditions('pjsip', '0' * 32)):
        conditions = dict(plan['conditions'])
        conditions.update({key: route[key] for key in route_fields})
        identities.add(_risk_plan_identity({**plan, 'conditions': conditions}))
    return identities


def _boundary_identity(record_ids):
    """A start right belongs to a ledger boundary, not an economic label."""
    payload = json.dumps(['historical-successor-boundary-v1', record_ids], separators=(',', ':'))
    return hashlib.sha256(payload.encode('ascii')).hexdigest()


def _prior_risk_plan(data):
    """Find the last reconciled plan at the immediately preceding boundary."""
    records = data['attempts']
    if not records or records[-1]['status'] != 'finished':
        return None
    stamps = data.get('times', {}).get(records[-1]['id'])
    if not stamps or not stamps['finished']:
        return None
    prefix = [record['id'] for record in records[:-1]]
    found = None
    for item in [*data.get('reconciliation_history', []), data.get('reconciliation')]:
        if not item or item.get('kind') != 'aggregate-v1':
            continue
        plan = item.get('plan')
        if (isinstance(plan, dict) and 'historical_risk' in plan and plan['record_ids'] == prefix and
                _utc(plan['captured_at']) <= _utc(stamps['started']) and
                _utc(item['observed_at']) <= _utc(stamps['started'])):
            found = plan
    return found


def _successor_parent(plan, data):
    """Validate one successor boundary against durable prior state.

    This is an estimate of exposure, not proof of a provider-side spending cap.
    The old economic identity and its consumed record are never removed.
    """
    records = data['attempts']
    ids = [record['id'] for record in records]
    successor = plan.get('successor')
    parent = _prior_risk_plan(data)
    current = data.get('reconciliation')
    if (data.get('version') not in (6, 7) or not records or not parent or
            not isinstance(successor, dict) or successor.get('parent_revision') != parent['revision'] or
            successor.get('prior_attempt_id') != ids[-1] or plan['record_ids'] != ids or
            not (_risk_plan_identities(parent) & set(data.get('consumed_risk_plans', []))) or
            _boundary_identity(ids) in data.get('consumed_risk_plans', []) or
            not current or current.get('kind') != 'aggregate-v1' or set(current['records']) != set(ids)):
        raise ValueError('successor boundary unavailable')
    last = records[-1]
    result = last['result']
    stamps = data['times'][last['id']]
    journal = data.get('private_journals', {}).get(last['id'])
    prior_conditions = parent['conditions']
    if (last['status'] != 'finished' or result['connection_attempts'] != 1 or
            result['finalization'] not in ('closed', 'unconfirmed') or
            (last['model'], last['backend']) != (prior_conditions['model'], prior_conditions['backend_model']) or
            prior_conditions.get('timing_mode') != TECHNICAL_MODE or not journal or not journal['sealed'] or
            any(journal[key] != prior_conditions[condition] for key, condition in (
                ('max_calls', 'private_response_calls'), ('input_bytes', 'private_response_input_bytes'),
                ('input_tokens', 'private_response_input_tokens'), ('output_tokens', 'private_response_output_tokens'))) or
            _private_uncertain(journal, result['responses'])):
        raise ValueError('successor prior result unavailable')
    # The new stop applies only to the next attempt. The parent is kept intact
    # and is still used, with its original assumptions, for prior exposure.
    new_stop = ('managed_stop_mode' in plan['conditions'] and 'managed_stop_mode' not in prior_conditions)
    ignored = {'runtime_sha256'} | (set(MANAGED_STOP_CONDITIONS) if new_stop else set())
    same_fields = tuple(k for k in PLAN_FIELDS if not (new_stop and k in ('calls', 'plan_basis')))
    if ({k: v for k, v in plan['conditions'].items() if k not in ignored} !=
            {k: v for k, v in prior_conditions.items() if k not in ignored} or
            any(plan[k] != parent[k] for k in (*same_fields, 'live_price_source', 'responses_price_source', 'price_conditions')) or
            {k: v for k, v in plan['historical_risk'].items() if k != 'observation'} !=
            {k: v for k, v in parent['historical_risk'].items() if k != 'observation'}):
        raise ValueError('successor assumptions differ from prior plan')
    previous = parent['historical_risk']['observation']
    observed = plan['historical_risk']['observation']
    if (any((Decimal(str(observed[k])) != Decimal(str(current[k])) if k == 'amount' else observed[k] != current[k])
            for k in OBSERVATION_FIELDS) or
            (observed['source'], observed['organization'], observed['project']) !=
            (previous['source'], previous['organization'], previous['project']) or
            _utc(observed['period_start']) > _utc(previous['period_start']) or
            _utc(observed['period_end']) < max(_utc(previous['period_end']), _utc(stamps['finished'])) or
            _utc(observed['observed_at']) <= max(_utc(previous['observed_at']), _utc(stamps['finished'])) or
            Decimal(str(observed['amount'])) < Decimal(str(previous['amount']))):
        raise ValueError('successor observation or boundary differs')
    _, floor_input, floor_calls = _observed_floor(records[:-1], data.get('private_journals'))
    max_input = max(parent['input_tokens'], floor_input)
    max_calls = (parent['calls'] + parent['delay_calls'] if 'managed_stop_mode' in parent['conditions']
                 else max(parent['calls'], floor_calls))
    private_ids = {entry['usage']['id_hash'] for entry in journal['attempts'] if entry['usage'] is not None}
    managed = [response for response in result['responses'] if response['id_hash'] not in private_ids]
    if ((result['live_seconds'] is not None and Decimal(str(result['live_seconds'])) >
         Decimal(str(prior_conditions['usage'])) + Decimal(str(parent['delay_seconds']))) or
            len(managed) > max_calls or
            any(not _usage_within_bounds(r, max_input, OUTPUT_TOKENS) for r in managed)):
        raise ValueError('successor prior observations exceed reservation')
    return parent, journal


def _successor_offer(data):
    """Publish only opaque references; registration revalidates under the lock."""
    try:
        parent = _prior_risk_plan(data)
        if not parent:
            return None
        current = data['reconciliation']
        ids = [record['id'] for record in data['attempts']]
        ref = {'parent_revision': parent['revision'], 'prior_attempt_id': ids[-1]}
        candidate = {**parent, 'record_ids': ids, 'successor': ref,
                     'conditions': {**parent['conditions'], 'runtime_sha256': _LOADED_FINGERPRINT},
                     'historical_risk': {**parent['historical_risk'],
                                         'observation': {k: current[k] for k in OBSERVATION_FIELDS}}}
        _successor_exposure(candidate, data)
        return ref
    except (KeyError, TypeError, ValueError):
        return None


def _successor_exposure(plan, data):
    """Count the original stress once and each consumed trial reservation once."""
    journals = data.get('private_journals', {})
    consumed = set(data.get('consumed_risk_plans', []))
    view, current = data, plan
    previous_live = previous_responses = Decimal(0)
    seen = set()
    while 'successor' in current:
        parent, journal = _successor_parent(current, view)
        record = view['attempts'][-1]
        if record['id'] in seen:
            raise ValueError('duplicate successor exposure')
        seen.add(record['id'])
        prefix = view['attempts'][:-1]
        _, observed_input, observed_calls = _observed_floor(prefix, journals)
        old_effective = {**parent, 'input_tokens': max(parent['input_tokens'], observed_input),
                         'calls': (parent['calls'] if 'managed_stop_mode' in parent['conditions']
                                   else max(parent['calls'], observed_calls))}
        live, responses, delay_live, delay_responses = _delayed_components(old_effective)
        # A sealed journal without leases proves only this private allowance
        # was unused; it does not prove managed or Live usage was zero.
        if not journal['attempts']:
            plain = {**old_effective, 'conditions': {k: v for k, v in old_effective['conditions'].items()
                                                      if k not in PRIVATE_RESPONSE_CONDITIONS}}
            responses = _projection(plain)[1]
        previous_live += live + delay_live
        previous_responses += responses + delay_responses
        if 'successor' not in parent:
            historic_live, historic_response, effective = _historical_risk(parent, prefix, journals)
            return historic_live, historic_response, effective, previous_live, previous_responses
        boundary = _boundary_identity(parent['record_ids'])
        if boundary not in consumed:
            raise ValueError('successor consumed boundary unavailable')
        # Reconstruct the saved observation at this *past* boundary only for
        # validation; never mutate the durable ledger or release its right.
        matching = [item for item in data.get('reconciliation_history', [])
                    if item.get('kind') == 'aggregate-v1' and item.get('plan') == parent and
                    set(item.get('records', [])) == set(parent['record_ids'])]
        if not matching:
            raise ValueError('successor observation provenance unavailable')
        view = {**data, 'attempts': prefix, 'reconciliation': matching[-1],
                'consumed_risk_plans': [ident for ident in data['consumed_risk_plans'] if ident != boundary]}
        current = parent
    raise ValueError('successor provenance unavailable')


def _validate_reconciliation(item, records):
    """Validate the stored, user-transcribed evidence; never assert provider authenticity."""
    if isinstance(item, dict) and item.get('kind') == 'aggregate-v1':
        return _validate_aggregate(item, records)
    keys = {'source', 'organization', 'project', 'period_start', 'period_end', 'observed_at',
            'amount', 'history', 'records', 'input_tokens', 'calls', 'plan_basis',
            'delay_seconds', 'delay_calls', 'delay_basis', 'price_confirmed', 'account_confirmed'}
    if not isinstance(item, dict) or set(item) != keys or item['source'] not in ('dashboard', 'csv-view'):
        raise ValueError('invalid reconciliation')
    _text(item['organization'], 2, 80); _text(item['project'], 2, 80)
    _text(item['plan_basis'], 20, 300)
    _text(item['delay_basis'], 20, 300)
    start, end, observed = (_utc(item[k]) for k in ('period_start', 'period_end', 'observed_at'))
    if not start < end <= observed or _number(item['amount']) is None:
        raise ValueError('invalid period or amount')
    if item['price_confirmed'] is not True or item['account_confirmed'] is not True:
        raise ValueError('scope and pricing confirmation required')
    if (type(item['input_tokens']) is not int or not 1 <= item['input_tokens'] <= 922000 or
            type(item['calls']) is not int or not 1 <= item['calls'] <= 1000 or
            type(item['delay_calls']) is not int or not 1 <= item['delay_calls'] <= 1000 or
            _number(item['delay_seconds']) is None or not 0 < Decimal(str(item['delay_seconds'])) <= 3600):
        raise ValueError('invalid estimate assumptions')
    history = item['history']
    refs = item['records']
    if not isinstance(history, list) or len(history) != len(HISTORY) or not isinstance(refs, list) or len(refs) > MAX_RECORDS:
        raise ValueError('invalid evidence list')
    evidence, previous = [], None
    for entry in history:
        if not isinstance(entry, dict) or set(entry) != {'when', 'evidence'}:
            raise ValueError('invalid historical evidence')
        when = _utc(entry['when'])
        if (not start <= when <= end or not _utc(HISTORY_EARLIEST) <= when <= _utc(HISTORY_LATEST) or
                (previous is not None and when < previous)):
            raise ValueError('historical evidence outside period')
        previous = when
        evidence.append(_text(entry['evidence'], 12, 200))
    if len(set(evidence)) != len(evidence):
        raise ValueError('distinct historical evidence required')
    seen = set()
    ids = {record['id'] for record in records}
    for entry in refs:
        if (not isinstance(entry, dict) or set(entry) != {'id', 'when', 'evidence'} or
                entry['id'] not in ids or entry['id'] in seen or not start <= _utc(entry['when']) <= end):
            raise ValueError('invalid attempt evidence')
        seen.add(entry['id']); _text(entry['evidence'], 12, 200)
    return item


def _validate_aggregate(item, records):
    """One explicit aggregate attestation, not a provider-verified invoice."""
    if set(item) != AGGREGATE_FIELDS | {'plan'} or item['source'] not in ('dashboard', 'csv-view'):
        raise ValueError('invalid aggregate reconciliation')
    _scope(item)
    start, end, observed = (_utc(item[k]) for k in ('period_start', 'period_end', 'observed_at'))
    if not start < end <= observed or _number(item['amount']) is None:
        raise ValueError('invalid period or amount')
    if item['history_included'] is not True or item['account_confirmed'] is not True:
        raise ValueError('aggregate scope and inclusion unconfirmed')
    _text(item['coverage_evidence'], 20, 300)
    refs = item['records']
    if (not isinstance(refs, list) or len(refs) > MAX_RECORDS or
            any(not isinstance(ref, str) for ref in refs) or len(refs) != len(set(refs)) or
            set(refs) - {record['id'] for record in records}):
        raise ValueError('invalid aggregate attempt references')
    plan = item['plan']
    if plan is not None:
        if isinstance(plan, dict) and plan.get('kind') == 'developer-v1':
            _developer_plan(plan)
            # Cost observations and developer plans have independent capture
            # times. Applicability and attempt boundaries are checked at use.
            if (plan['organization'], plan['project']) != (item['organization'], item['project']):
                raise ValueError('plan scope mismatch')
        elif not isinstance(plan, dict) or set(plan) != set(PLAN_FIELDS) | {'captured_at'}:
            raise ValueError('invalid retained plan')
        else:
            _text(plan['plan_basis'], 20, 300); _text(plan['delay_basis'], 20, 300)
            if (type(plan['input_tokens']) is not int or not 1 <= plan['input_tokens'] <= 922000 or
                    type(plan['calls']) is not int or not 1 <= plan['calls'] <= 1000 or
                    type(plan['delay_calls']) is not int or not 1 <= plan['delay_calls'] <= 1000 or
                    _number(plan['delay_seconds']) is None or not 0 < Decimal(str(plan['delay_seconds'])) <= 3600 or
                    plan['price_confirmed'] is not True or _utc(plan['captured_at']) > observed):
                raise ValueError('invalid retained plan')
    return item


def _included_ids(item):
    return set(item['records']) if item.get('kind') == 'aggregate-v1' else {ref['id'] for ref in item['records']}


def _retained_plan(old, item, now):
    if not old or (old['organization'], old['project']) != (item['organization'], item['project']):
        return None
    if old.get('kind') == 'aggregate-v1':
        plan = old['plan']
    else:
        plan = {**{key: old[key] for key in PLAN_FIELDS}, 'captured_at': old['observed_at']}
    if plan is None or now - _utc(plan['captured_at']) > timedelta(hours=24):
        return None
    return plan.copy()


def _aggregate_attempts_ok(records, times, start, end, *, observed_before=None, allow_unconfirmed=False):
    seen = {}
    for record in records:
        result = record['result']
        stamps = times.get(record['id'])
        if (record['status'] != 'finished' or record['model'] != 'gpt-live-1' or
                record['backend'] != 'gpt-6-luna' or not stamps or not stamps['finished'] or
                not start <= _utc(stamps['started']) <= _utc(stamps['finished']) <= end or
                # Seconds-only stamps cannot prove an attempt finished before
                # a cost observation in that very same second.
                (observed_before is not None and _utc(stamps['finished']) >= observed_before) or
                result['finalization'] not in (('closed', 'not-started', 'unconfirmed') if allow_unconfirmed else ('closed', 'not-started')) or
                (result['finalization'] == 'not-started' and
                 (result['connection_attempts'] != 0 or result['live_seconds'] not in (None, 0) or result['responses']))):
            return False
        for response in result['responses']:
            i, o, total = (response[key] for key in ('input_tokens', 'output_tokens', 'total_tokens'))
            cached, write = (response[key] for key in ('cached_tokens', 'cache_write_tokens'))
            if ((i is not None and o is not None and total is not None and total != i + o) or
                    (total is not None and ((i is not None and i > total) or (o is not None and o > total))) or
                    (i is not None and cached is not None and cached > i) or
                    (i is not None and write is not None and write > i) or
                    (i is not None and cached is not None and write is not None and cached + write > i) or
                    (total is not None and sum(_token_floors(response)) > total)):
                return False
            previous = seen.setdefault(response['id_hash'], response)
            if previous != response:
                return False
    return True


def _token_floors(item):
    """Derive lower bounds without filling in missing provider usage fields."""
    i, o, total = (item[key] for key in ('input_tokens', 'output_tokens', 'total_tokens'))
    minimum_input = max(i or 0, (item['cached_tokens'] or 0) + (item['cache_write_tokens'] or 0))
    minimum_output = o or 0
    if total is not None:
        if o is not None:
            minimum_input = max(minimum_input, total - o)
        if i is not None:
            minimum_output = max(minimum_output, total - i)
    return minimum_input, minimum_output


def _usage_within_bounds(item, max_input, max_output):
    minimum_input, minimum_output = _token_floors(item)
    # If the split is absent, the retained total still cannot exceed the
    # combined bounds. A known component tightens that comparison further.
    upper_input = item['input_tokens'] if item['input_tokens'] is not None else max_input
    upper_output = item['output_tokens'] if item['output_tokens'] is not None else max_output
    return (minimum_input <= max_input and minimum_output <= max_output and
            (item['total_tokens'] is None or item['total_tokens'] <= upper_input + upper_output))


def _unconfirmed_reserves(plan, records, times, now, private_journals=None):
    """Charge the whole independently bounded exposure, even if already reflected.

    Evidence is developer attestation, not provider verification. A requested
    stop time or the generic margin by itself is not a bound on an unclosed
    remote session. Every such attempt needs its own two source-backed bounds.
    """
    private_journals = private_journals or {}
    unknown = [r for r in records if r['result']['finalization'] == 'unconfirmed' or
               _private_uncertain(private_journals.get(r['id']), r['result']['responses'])]
    if not unknown:
        return (Decimal(0), Decimal(0)) if not plan or not plan.get('unconfirmed_bounds') else None
    if not plan or plan.get('kind') != 'developer-v1':
        return None
    bounds = {bound['attempt_id']: bound for bound in plan.get('unconfirmed_bounds', [])}
    if set(bounds) != {r['id'] for r in unknown}:
        return None
    live, responses = Decimal(0), Decimal(0)
    for record in unknown:
        bound, result = bounds[record['id']], record['result']
        stamps = times.get(record['id'])
        if (not stamps or not stamps['finished'] or _utc(bound['observed_at']) < _utc(stamps['finished']) or
                _utc(bound['observed_at']) > now or now - _utc(bound['observed_at']) > timedelta(hours=24) or
                record['model'] != bound['conditions']['model'] or record['backend'] != bound['conditions']['backend_model'] or
                result['connection_attempts'] != 1 or
                (result['live_seconds'] is not None and Decimal(str(result['live_seconds'])) > Decimal(str(bound['live_max_seconds']))) or
                len(result['responses']) + _private_missing(private_journals.get(record['id'])) > bound['responses_max_calls'] or
                any(not _usage_within_bounds(r, bound['responses_max_input_tokens'], bound['responses_max_output_tokens'])
                    for r in result['responses'])):
            return None
        live += LIVE_PER_MINUTE * Decimal('1.1') * Decimal(str(bound['live_max_seconds'])) / 60
        responses += (Decimal(bound['responses_max_input_tokens']) * Decimal('.55') +
                      Decimal(bound['responses_max_output_tokens']) * Decimal('1.65')) * bound['responses_max_calls'] / 1000000
    return live, responses


def _historical_risk(plan, records, private_journals=None):
    """Stress reserve, not an upper bound, for all prior potentially unreflected usage."""
    risk = plan['historical_risk']
    known_seconds = sum(Decimal(value) for value in HISTORY if value is not None)
    responses = {}
    for record in records:
        result = record['result']
        if result['live_seconds'] is not None:
            known_seconds += Decimal(str(result['live_seconds']))
        for response in result['responses']:
            responses[response['id_hash']] = response
    # Unknown private attempts are calls, not zero responses. Distinct observed
    # ids and absent receipts are kept separate, without inventing provider ids.
    observed_attempts = sum(len(r['result']['responses']) + _private_missing((private_journals or {}).get(r['id']))
                            for r in records if r['result'] is not None)
    count = max(risk['response_calls'], len(responses), observed_attempts)
    max_input, max_output = risk['response_input_tokens'], risk['response_output_tokens']
    for response in responses.values():
        input_floor, output_floor = _token_floors(response)
        max_input, max_output = max(max_input, input_floor), max(max_output, output_floor)
        if response['total_tokens'] is not None:
            max_input = max(max_input, response['total_tokens'] - max_output)
    seconds = max(Decimal(str(risk['live_seconds'])), known_seconds)
    live = LIVE_PER_MINUTE * Decimal('1.1') * seconds / 60
    responses_cost = (Decimal(max_input) * Decimal('.55') + Decimal(max_output) * Decimal('1.65')) * count / 1000000
    return live, responses_cost, {'live_seconds': float(seconds), 'response_calls': count,
                                  'response_input_tokens': max_input, 'response_output_tokens': max_output}


def _projection(item):
    # Conservative price assumptions: long-context 2x input / 1.5x output,
    # Fast 2x and region 1.1x; price cache writes at the higher input rate.
    # Counts are explicit assumptions, not a server-enforced delegation cap.
    input_rate, output_rate = Decimal('.125') * 2 * 2 * Decimal('1.1'), Decimal('.5') * Decimal('1.5') * 2 * Decimal('1.1')
    per_call = (Decimal(item['input_tokens']) * input_rate + Decimal(OUTPUT_TOKENS) * output_rate) / 1000000
    private = item.get('conditions', {})
    private_cost = Decimal(0)
    if 'private_response_calls' in private:
        private_cost = (Decimal(private['private_response_input_tokens']) * input_rate +
                        Decimal(private['private_response_output_tokens']) * output_rate) * private['private_response_calls'] / 1000000
    live_per_second = LIVE_PER_MINUTE * Decimal('1.1') / 60
    # Legacy plans did not capture a time setting. Their current admission
    # uses today's bounded scenario rather than an obsolete 60-second quote.
    live_seconds = item.get('conditions', {}).get('usage', CONVERSATION_USAGE_SECONDS)
    sideband_reserve = Decimal(private.get('private_sideband_reserve_usd', '0'))
    return (live_per_second * Decimal(str(live_seconds)) + sideband_reserve, per_call * item['calls'] + private_cost,
            live_per_second * Decimal(str(item['delay_seconds'])) + per_call * item['delay_calls'])


def _delayed_components(plan):
    live, response, delayed = _projection(plan)
    delayed_live = LIVE_PER_MINUTE * Decimal('1.1') * Decimal(str(plan['delay_seconds'])) / 60
    return live, response, delayed_live, delayed - delayed_live


def _observed_floor(records, private_journals=None):
    """Known Live reference and observed response maxima, not complete billing."""
    live = sum(Decimal(value) for value in HISTORY if value is not None) * LIVE_PER_MINUTE / 60
    max_input, max_calls = 0, 1  # The fifth historical trial observed one response.
    for record in records:
        result = record['result']
        if result is None:
            continue
        if record['model'] == 'gpt-live-1' and result['live_seconds'] is not None:
            live += Decimal(str(result['live_seconds'])) * LIVE_PER_MINUTE / 60
        max_calls = max(max_calls, len(result['responses']) + _private_missing((private_journals or {}).get(record['id'])))
        max_input = max([max_input] + [_token_floors(response)[0] for response in result['responses']])
    return live, max_input, max_calls


def _number(value):
    if isinstance(value, bool) or value is None:
        return None
    try:
        result = Decimal(str(value))
        return result if result.is_finite() and 0 <= result <= Decimal('1000000000') else None
    except (InvalidOperation, ValueError, TypeError):
        return None


def _count(value):
    return value if type(value) is int and 0 <= value <= 1000000000 else None


def decide(actual_total, next_estimate, reserve=RESERVE):
    """Arithmetic helper only; an unknown amount must never authorize a run."""
    actual, planned, margin = (_number(value) for value in (actual_total, next_estimate, reserve))
    if actual is None or planned is None or margin is None:
        return {'allowed': False, 'remaining_usd': None, 'shortfall_usd': None, 'reason': 'unknown'}
    remaining = LIMIT - actual
    shortfall = max(Decimal(0), planned + margin - remaining)
    return {'allowed': shortfall == 0, 'remaining_usd': float(remaining),
            'shortfall_usd': float(shortfall), 'reason': 'within_plan' if shortfall == 0 else 'insufficient'}


def _usage(raw):
    """Keep only provider counts and a one-way response identity, never payloads."""
    if not isinstance(raw, dict):
        return None
    response_id, usage = raw.get('response_id'), raw.get('usage')
    if not isinstance(response_id, str) or not 1 <= len(response_id) <= 512 or not isinstance(usage, dict):
        return None
    details = usage.get('input_tokens_details')
    details = details if isinstance(details, dict) else {}
    return {'id_hash': hashlib.sha256(response_id.encode('utf-8', 'strict')).hexdigest(),
            'input_tokens': _count(usage.get('input_tokens')),
            'output_tokens': _count(usage.get('output_tokens')),
            'total_tokens': _count(usage.get('total_tokens')),
            'cached_tokens': _count(details.get('cached_tokens')),
            'cache_write_tokens': _count(details.get('cache_write_tokens'))}


def _complete_usage(item):
    values = [item[name] for name in TOKEN_FIELDS]
    if any(value is None for value in values):
        return False
    i, o, total, cached, write = values
    return total == i + o and cached + write <= i


def _private_missing(journal):
    return sum(entry['usage'] is None for entry in journal['attempts']) if journal else 0


def _private_unknown(journal):
    if not journal:
        return False
    ids = []
    for entry in journal['attempts']:
        usage = entry['usage']
        if (usage is None or not _complete_usage(usage) or
                usage['input_tokens'] > journal['input_tokens'] or usage['output_tokens'] > journal['output_tokens']):
            return True
        ids.append(usage['id_hash'])
    return len(ids) != len(set(ids))


def _private_uncertain(journal, responses):
    if _private_unknown(journal):
        return True
    if not journal:
        return False
    private_ids = [e['usage']['id_hash'] for e in journal['attempts'] if e['usage'] is not None]
    # The finished result contains the journal entries plus managed receipts.
    # An id shared by those independent paths cannot prove two billed calls.
    result_ids = [item['id_hash'] for item in responses]
    return any(result_ids.count(ident) > private_ids.count(ident) for ident in set(private_ids))


def _safe_result(result):
    result = result if isinstance(result, dict) else {}
    attempts = _count(result.get('connection_attempts'))
    if attempts is not None and attempts > 1:
        attempts = None
    raw_seconds = result.get('usage_seconds')
    seconds = _number(raw_seconds) if type(raw_seconds) in (int, float) else None
    responses = result.get('backend_usage')
    invalid = not isinstance(responses, list) or len(responses) > 1000
    items = []
    if not invalid:
        for raw in responses:
            try:
                item = _usage(raw)
            except (UnicodeError, TypeError, ValueError):
                item = None
            if item is None:
                invalid = True
            else:
                items.append(item)
    finalization = result.get('finalization')
    return {'connection_attempts': attempts,
            'finalization': finalization if finalization in ('closed', 'unconfirmed', 'not-started') else 'unconfirmed',
            'live_seconds': float(seconds) if seconds is not None else None,
            'responses_invalid_or_missing': invalid, 'responses': items}


def _validate(data):
    if not isinstance(data, dict) or type(data.get('version')) is not int:
        raise ValueError('invalid budget ledger')
    if data['version'] == 1 and set(data) == {'version', 'attempts'}:
        pass
    elif data['version'] == 2 and set(data) == {'version', 'attempts', 'times', 'reconciliation'}:
        pass
    elif data['version'] == 3 and set(data) == {'version', 'attempts', 'times', 'reconciliation', 'developer_plan'}:
        pass
    elif data['version'] == 4 and set(data) == {'version', 'attempts', 'times', 'reconciliation', 'developer_plan', 'reconciliation_history'}:
        pass
    elif data['version'] == 5 and set(data) == {'version', 'attempts', 'times', 'reconciliation', 'developer_plan',
                                                'reconciliation_history', 'consumed_risk_plans'}:
        pass
    elif data['version'] in (6, 7) and set(data) == {'version', 'attempts', 'times', 'reconciliation', 'developer_plan',
                                                'reconciliation_history', 'consumed_risk_plans', 'private_journals'}:
        pass
    else:
        raise ValueError('invalid budget ledger')
    records = data['attempts']
    if not isinstance(records, list) or len(records) > MAX_RECORDS:
        raise ValueError('invalid budget ledger')
    seen = set()
    for record in records:
        if not isinstance(record, dict) or set(record) != {'id', 'status', 'model', 'backend', 'result'}:
            raise ValueError('invalid budget ledger')
        ident = record['id']
        if not isinstance(ident, str) or not re.fullmatch(r'[0-9a-f]{32}', ident) or ident in seen:
            raise ValueError('invalid budget ledger')
        seen.add(ident)
        if record['status'] not in ('pending', 'finished') or record['model'] not in ('gpt-live-1', 'other') or record['backend'] not in ('gpt-6-luna', 'other', 'none'):
            raise ValueError('invalid budget ledger')
        result = record['result']
        if record['status'] == 'pending':
            if result is not None:
                raise ValueError('invalid budget ledger')
            continue
        if not isinstance(result, dict) or set(result) != {'connection_attempts', 'finalization', 'live_seconds', 'responses_invalid_or_missing', 'responses'}:
            raise ValueError('invalid budget ledger')
        if ((result['connection_attempts'] is not None and _count(result['connection_attempts']) not in (0, 1)) or
                result['finalization'] not in ('closed', 'unconfirmed', 'not-started') or
                (result['live_seconds'] is not None and
                 (type(result['live_seconds']) not in (int, float) or _number(result['live_seconds']) is None)) or
                type(result['responses_invalid_or_missing']) is not bool or
                not isinstance(result['responses'], list) or len(result['responses']) > 1000):
            raise ValueError('invalid budget ledger')
        for item in result['responses']:
            if (not isinstance(item, dict) or set(item) != {'id_hash', *TOKEN_FIELDS} or
                    not isinstance(item['id_hash'], str) or not re.fullmatch(r'[0-9a-f]{64}', item['id_hash']) or
                    any(item[name] is not None and _count(item[name]) is None for name in TOKEN_FIELDS)):
                raise ValueError('invalid budget ledger')
    if data['version'] in (2, 3, 4, 5, 6, 7):
        times = data['times']
        if not isinstance(times, dict) or set(times) - seen:
            raise ValueError('invalid attempt timestamps')
        for ident, stamps in times.items():
            if not isinstance(stamps, dict) or set(stamps) != {'started', 'finished'}:
                raise ValueError('invalid attempt timestamps')
            started = _utc(stamps['started'])
            if stamps['finished'] is not None and _utc(stamps['finished']) < started:
                raise ValueError('invalid attempt timestamps')
            record = next(record for record in records if record['id'] == ident)
            if (record['status'] == 'pending') != (stamps['finished'] is None):
                raise ValueError('invalid attempt timestamps')
        if data['reconciliation'] is not None:
            _validate_reconciliation(data['reconciliation'], records)
        if data['version'] in (3, 4, 5, 6, 7) and data['developer_plan'] is not None:
            _developer_plan(data['developer_plan'])
        if data['version'] in (4, 5, 6, 7):
            history = data['reconciliation_history']
            if not isinstance(history, list) or len(history) > MAX_RECORDS:
                raise ValueError('invalid reconciliation history')
            for item in history:
                _validate_reconciliation(item, records)
        if data['version'] in (5, 6, 7):
            consumed = data['consumed_risk_plans']
            if (not isinstance(consumed, list) or len(consumed) > MAX_RECORDS or
                    any(not isinstance(ident, str) or not re.fullmatch(r'[0-9a-f]{64}', ident) for ident in consumed) or
                    len(set(consumed)) != len(consumed)):
                raise ValueError('invalid consumed risk plans')
        if data['version'] in (6, 7):
            journals = data['private_journals']
            if not isinstance(journals, dict) or set(journals) - seen:
                raise ValueError('invalid private Responses journals')
            for ident, journal in journals.items():
                record = next(record for record in records if record['id'] == ident)
                # v7 adds only explicitly tagged normal journals. Existing
                # v6 trial journals retain their exact bounded representation.
                normal = (data['version'] == 7 and isinstance(journal, dict) and
                          journal.get('mode') == BROWSER_USER_OPERATION)
                fields = {'max_calls', 'input_bytes', 'input_tokens', 'output_tokens', 'sealed', 'attempts'}
                if normal:
                    fields.add('mode')
                if (not isinstance(journal, dict) or set(journal) != fields or
                        (journal['max_calls'] is not None if normal else
                         type(journal['max_calls']) is not int or not 1 <= journal['max_calls'] <= 64) or
                        any(type(journal[k]) is not int or not 1 <= journal[k] <= 1000000
                            for k in ('input_bytes', 'input_tokens', 'output_tokens')) or type(journal['sealed']) is not bool or
                        not isinstance(journal['attempts'], list) or
                        (not normal and len(journal['attempts']) > journal['max_calls']) or
                        (record['status'] == 'finished' and not journal['sealed'])):
                    raise ValueError('invalid private Responses journal')
                leases = set()
                for entry in journal['attempts']:
                    if (not isinstance(entry, dict) or set(entry) != {'id', 'settled', 'usage'} or
                            not isinstance(entry['id'], str) or not re.fullmatch(r'[0-9a-f]{32}', entry['id']) or
                            entry['id'] in leases or type(entry['settled']) is not bool or
                            (not entry['settled'] and entry['usage'] is not None)):
                        raise ValueError('invalid private Responses attempt')
                    leases.add(entry['id'])
                    usage = entry['usage']
                    if usage is not None and (not isinstance(usage, dict) or set(usage) != {'id_hash', *TOKEN_FIELDS} or
                            not isinstance(usage['id_hash'], str) or not re.fullmatch(r'[0-9a-f]{64}', usage['id_hash']) or
                            any(usage[name] is not None and _count(usage[name]) is None for name in TOKEN_FIELDS)):
                        raise ValueError('invalid private Responses usage')
    return records


def _empty():
    return {'version': 2, 'attempts': [], 'times': {}, 'reconciliation': None}


def _upgrade(data):
    if data['version'] == 1:
        return {'version': 2, 'attempts': data['attempts'], 'times': {}, 'reconciliation': None}
    return data


class PriorBudgetRequired(ValueError):
    """A portable session must not silently replace prior history with an empty ledger."""


class PrivateCallLimit(ValueError):
    """The owned private journal is healthy but has no remaining requests."""


class PrivateResponsesBudget:
    """Per-run capability; the durable ledger, not this object, owns leases."""
    def __init__(self, ledger, ident, stop_event, *, keep_call_on_limit=False):
        self.ledger, self.ident, self.stop_event = ledger, ident, stop_event
        self.keep_call_on_limit = keep_call_on_limit
        self.lock = threading.Lock()
        self.closed = False
        self.attempts = 0

    def reserve(self):
        with self.lock:
            if self.closed or self.stop_event.is_set():
                raise ValueError('private Responses stopped')
            try:
                token = self.ledger.reserve_private(self.ident)
                self.attempts += 1
                return token
            except PrivateCallLimit:
                if not self.keep_call_on_limit:
                    self.stop_event.set()
                raise
            except Exception:
                self.stop_event.set()
                raise ValueError('private Responses admission unavailable') from None

    def count(self):
        with self.lock:
            return self.attempts

    def settle(self, token, usage):
        try:
            confirmed = self.ledger.settle_private(self.ident, token, usage)
        except Exception:
            self.stop_event.set()
            raise ValueError('private Responses accounting unconfirmed') from None
        if not confirmed:
            self.stop_event.set()
            raise ValueError('private Responses accounting unconfirmed')

    def seal(self):
        with self.lock:
            self.closed = True
            self.ledger.seal_private(self.ident)


class BudgetLedger:
    """An atomic pre-run intent and sanitized observations in a separate private directory.

    An unfinished intent survives crashes and excludes later paid starts. File
    and directory permissions protect against accidents, not this same OS user.
    """
    def __init__(self, directory=None):
        self.require_prior = directory is None and os.environ.get('DENWAMATE_REQUIRE_PRIOR_BUDGET') == '1'
        self.directory = Path(directory) if directory is not None else DEFAULT_DIRECTORY
        self._directory_store = PrivateKeyStore(self.directory)

    @staticmethod
    def _file(directory, name, flags, mode=0o600):
        fd = os.open(name, flags | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK, mode, dir_fd=directory)
        try:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or
                    stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1):
                raise ValueError('unsafe budget file')
            return fd
        except BaseException:
            os.close(fd)
            raise

    def _active(self, directory):
        try:
            fd = self._file(directory, 'active', os.O_RDONLY)
        except FileNotFoundError:
            return None
        try:
            raw = os.read(fd, 33).decode('ascii')
        finally:
            os.close(fd)
        if not re.fullmatch(r'[0-9a-f]{32}', raw):
            raise ValueError('invalid active budget marker')
        return raw

    def _mark_active(self, directory, ident):
        # The pending ledger record is already durable. A partial marker also
        # fails closed if creating or syncing it is interrupted.
        fd = os.open('active', os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                     0o600, dir_fd=directory)
        try:
            os.fchmod(fd, 0o600)
            payload = ident.encode('ascii')
            while payload:
                count = os.write(fd, payload)
                if count <= 0:
                    raise OSError('budget marker write failed')
                payload = payload[count:]
            os.fsync(fd)
        finally:
            os.close(fd)
        os.fsync(directory)

    def _reconciliation_dirty(self, directory):
        if directory is None:
            return False
        try:
            fd = self._file(directory, 'reconciliation-pending', os.O_RDONLY)
        except FileNotFoundError:
            return False
        os.close(fd)
        return True

    def _mark_reconciliation_dirty(self, directory):
        fd = self._file(directory, 'reconciliation-pending', os.O_WRONLY | os.O_CREAT)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        os.fsync(directory)

    def _plan_dirty(self, directory):
        if directory is None:
            return False
        try:
            fd = self._file(directory, 'plan-pending', os.O_RDONLY)
        except FileNotFoundError:
            return False
        os.close(fd)
        return True

    def _mark_plan_dirty(self, directory):
        fd = self._file(directory, 'plan-pending', os.O_WRONLY | os.O_CREAT)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        os.fsync(directory)

    def _clear_plan_dirty(self, directory):
        try:
            os.unlink('plan-pending', dir_fd=directory)
            os.fsync(directory)
        except OSError:
            try:
                self._mark_plan_dirty(directory)
            except OSError:
                pass
            raise

    def _locked(self, create, operation, *, external=False, allow_unknown=False):
        # A public WSL launch requires inherited history for the legacy
        # financial route. The separately confirmed browser route records its
        # own one-shot intent even when that history was not imported. Keep a
        # durable distinction so its new local journal cannot later be mistaken
        # for inherited history by the legacy route.
        unknown_name = 'external-prior-history-unknown-v1'
        try:
            directory = self._directory_store._directory(create=create and (not self.require_prior or external))
        except FileNotFoundError:
            if self.require_prior and not external:
                raise PriorBudgetRequired('prior budget history is required') from None
            if not create:
                return operation(None, _empty(), None)
            raise
        try:
            lock = self._file(directory, 'ledger.lock', os.O_RDWR | os.O_CREAT)
            try:
                fcntl.flock(lock, fcntl.LOCK_EX)
                try:
                    marker = self._file(directory, unknown_name, os.O_RDONLY)
                except FileNotFoundError:
                    unknown_prior = False
                else:
                    os.close(marker)
                    unknown_prior = True
                if unknown_prior and not (external or allow_unknown):
                    raise PriorBudgetRequired('prior budget history is required')
                try:
                    fd = self._file(directory, 'ledger.json', os.O_RDONLY)
                except FileNotFoundError:
                    if self.require_prior and not external:
                        raise PriorBudgetRequired('prior budget history is required') from None
                    if self.require_prior and external:
                        # Do not reconstruct or overwrite partial or unfamiliar
                        # state. A fresh directory (and our own lock/marker) is
                        # the only safe missing-history case.
                        if set(os.listdir(directory)) - {'ledger.lock', unknown_name}:
                            raise PriorBudgetRequired('existing budget state is incomplete') from None
                        if create and not unknown_prior:
                            marker = self._file(directory, unknown_name, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
                            try:
                                os.fsync(marker)
                            finally:
                                os.close(marker)
                            os.fsync(directory)
                    data = _empty()
                else:
                    try:
                        if os.fstat(fd).st_size > MAX_BYTES:
                            raise ValueError('budget ledger too large')
                        with os.fdopen(fd, 'r', encoding='utf-8') as source:
                            fd = None
                            data = json.load(source)
                            _validate(data)
                            data = _upgrade(data)
                    finally:
                        if fd is not None:
                            os.close(fd)
                active = self._active(directory)
                if active is not None and not any(record['id'] == active for record in data['attempts']):
                    raise ValueError('orphaned active budget marker')
                return operation(directory, data, active)
            finally:
                os.close(lock)
        finally:
            os.close(directory)

    def _write(self, directory, data):
        _validate(data)
        encoded = json.dumps(data, ensure_ascii=True, separators=(',', ':')).encode('ascii')
        if len(encoded) > MAX_BYTES:
            raise ValueError('budget ledger too large')
        temp = '.ledger-' + secrets.token_hex(16)
        created = False
        try:
            fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                         0o600, dir_fd=directory)
            created = True
            try:
                os.fchmod(fd, 0o600)
                while encoded:
                    count = os.write(fd, encoded)
                    if count <= 0:
                        raise OSError('budget write failed')
                    encoded = encoded[count:]
                os.fsync(fd)
            finally:
                os.close(fd)
            os.replace(temp, 'ledger.json', src_dir_fd=directory, dst_dir_fd=directory)
            created = False
            os.fsync(directory)
        finally:
            if created:
                try:
                    os.unlink(temp, dir_fd=directory)
                except FileNotFoundError:
                    pass

    def begin(self, model, backend_model):
        def add(directory, data, active):
            return self._begin_locked(directory, data, active, model, backend_model)
        return self._locked(True, add)

    def _begin_locked(self, directory, data, active, model, backend_model, risk_identity=None, private_proxy=False,
                      boundary_identity=None, *, external=False, private_mode=None):
        if private_mode is not None and (private_mode != BROWSER_USER_OPERATION or not external or not private_proxy):
            raise ValueError('invalid private Responses mode')
        records = data['attempts']
        if ((not external and self._reconciliation_dirty(directory)) or active is not None or len(records) >= MAX_RECORDS or
                any(record['status'] == 'pending' for record in records)):
            raise ValueError('unresolved paid trial')
        ident = secrets.token_hex(16)
        records.append({'id': ident, 'status': 'pending',
                        'model': 'gpt-live-1' if model == 'gpt-live-1' else 'other',
                        'backend': 'none' if backend_model is None else 'gpt-6-luna' if backend_model == 'gpt-6-luna' else 'other',
                        'result': None})
        data['times'][ident] = {'started': _stamp(), 'finished': None}
        if risk_identity is not None:
            consumed = data.get('consumed_risk_plans', [])
            additions = list(dict.fromkeys(ident for ident in (risk_identity, boundary_identity) if ident is not None))
            if any(ident in consumed for ident in additions) or len(consumed) + len(additions) > MAX_RECORDS:
                raise ValueError('historical risk plan already consumed')
            data.update(version=data['version'] if data['version'] in (6, 7) else 5, developer_plan=data.get('developer_plan'),
                        reconciliation_history=data.get('reconciliation_history', []),
                        consumed_risk_plans=[*consumed, *additions])
        if private_proxy:
            if data['version'] not in (6, 7):
                data.update(version=6, developer_plan=data.get('developer_plan'),
                            reconciliation_history=data.get('reconciliation_history', []),
                            consumed_risk_plans=data.get('consumed_risk_plans', []), private_journals={})
            data['private_journals'][ident] = {'max_calls': PRIVATE_RESPONSE_CALLS, 'input_bytes': PRIVATE_RESPONSE_INPUT_BYTES,
                                               'input_tokens': PRIVATE_RESPONSE_INPUT_TOKENS, 'output_tokens': OUTPUT_TOKENS,
                                               'sealed': False, 'attempts': []}
            if private_mode == BROWSER_USER_OPERATION:
                # Ordinary user opt-in is not an additional experimental grant.
                # Keep pre-request persistence and all per-request safety bounds,
                # but do not import the old trial's four-call allowance.
                data['version'] = 7
                data['private_journals'][ident].update(mode=private_mode, max_calls=None)
        self._write(directory, data)
        self._mark_active(directory, ident)
        return ident

    def _external_used(self, directory):
        if directory is None:
            return False
        try:
            fd = self._file(directory, 'external-self-confirmation-v1', os.O_RDONLY)
        except FileNotFoundError:
            return False
        os.close(fd)
        return True

    def _external_reason(self, directory, data, active):
        price = external_price_status()
        if price != 'valid':
            return price
        if _runtime_fingerprint() != _LOADED_FINGERPRINT:
            return 'runtime_changed'
        if active is not None or any(record['status'] == 'pending' for record in data['attempts']):
            return 'pending'
        if len(data['attempts']) >= MAX_RECORDS:
            return 'unavailable'
        if self._external_used(directory):
            return 'already_used'
        return 'external_confirmation'

    def external_snapshot(self):
        # This is a non-financial start condition, not a cost reconciliation.
        try:
            reason = self._locked(False, self._external_reason, external=True)
        except (OSError, ValueError, UnicodeError, TypeError, json.JSONDecodeError, RecursionError):
            reason = 'unavailable'
        return {'mode': EXTERNAL_SELF_CONFIRMATION, 'allowed': reason == 'external_confirmation',
                'reason': reason, 'monetary_cap_guaranteed': False}

    def admit_external(self, args):
        """Reserve the one explicit browser attempt under the same cross-server lock."""
        def add(directory, data, active):
            if self._external_reason(directory, data, active) != 'external_confirmation' or not external_settings_approved(args):
                raise ValueError('external confirmation start unavailable')
            # Persist consumption first. A partial write, crash or later failure
            # must never permit a replay. This is not a financial observation.
            fd = self._file(directory, 'external-self-confirmation-v1',
                            os.O_WRONLY | os.O_CREAT | os.O_EXCL)
            try:
                payload = b'reserved-v1'
                while payload:
                    count = os.write(fd, payload)
                    if count <= 0:
                        raise OSError('external reservation write failed')
                    payload = payload[count:]
                os.fsync(fd)
            finally:
                os.close(fd)
            os.fsync(directory)
            ident = self._begin_locked(directory, data, active, args.model, args.backend_model,
                                       private_proxy=getattr(args, 'incoming_private_proxy', False),
                                       external=True)
            return ident, EXTERNAL_RESPONSE_STOP
        return self._locked(True, add, external=True)

    def _browser_user_reason(self, directory, data, active):
        # The old experiment's date and spent markers remain in place, but
        # they are not authorization conditions for an explicit user start.
        if _runtime_fingerprint() != _LOADED_FINGERPRINT:
            return 'runtime_changed'
        if active is not None or any(record['status'] == 'pending' for record in data['attempts']):
            return 'pending'
        if len(data['attempts']) >= MAX_RECORDS:
            return 'unavailable'
        return 'user_confirmation'

    def browser_user_snapshot(self):
        try:
            reason = self._locked(False, self._browser_user_reason, external=True)
        except (OSError, ValueError, UnicodeError, TypeError, json.JSONDecodeError, RecursionError):
            reason = 'unavailable'
        return {'mode': BROWSER_USER_OPERATION, 'allowed': reason == 'user_confirmation',
                'reason': reason, 'monetary_cap_guaranteed': False}

    def phone_standby_allowed(self):
        """Read-only health check. Never consume a ledger attempt for ringing."""
        try:
            return self._locked(False, self._phone_clear, external=True)
        except (OSError, ValueError, TypeError, RecursionError):
            return False

    def _phone_clear(self, directory, data, active):
        # Historical billing plans and reconciliation are external to phone
        # reception. Keep the shared active/pending connection exclusion.
        return self._browser_user_reason(directory, data, active) == 'user_confirmation'

    def reserve_phone_connection(self, args):
        """Caller must first claim its admitted worker; no browser grant or monetary cap."""
        def add(directory, data, active):
            if fixed_line_settings_approved(args):
                # Fixed line: DenwaMate answered the HGW extension; this is that call's one record.
                if not self._phone_clear(directory, data, active):
                    raise ValueError("phone usage reservation unavailable")
                return self._begin_locked(directory, data, active, args.model, args.backend_model,
                                          private_proxy=args.incoming_private_proxy, external=True)
            if ((args.budget_mode == PHONE_USER_OPERATION and not phone_settings_approved(args)) or
                    getattr(args, 'phone_audio_consent', False) is not True or
                    getattr(args, 'phone_cost_consent', False) is not True or
                    getattr(args, 'incoming_phone_factory', None) is None or
                    args.media != 'incoming' or args.incoming_caller_source != 'external-pcm' or
                    args.incoming_external_consent is not True or args.incoming_local_caller is not True or
                    args.incoming_browser_audio is not False or args.incoming_managed_audio is not False or
                    args.personal_browser_grant is not False or args.external_cost_confirmed is not False or
                    args.budget_mode not in (None, PHONE_USER_OPERATION) or
                    (args.incoming_private_proxy is not False and args.budget_mode != PHONE_USER_OPERATION) or
                    not self._phone_clear(directory, data, active)):
                raise ValueError("phone usage reservation unavailable")
            return self._begin_locked(directory, data, active, args.model, args.backend_model,
                                      private_proxy=args.incoming_private_proxy, external=True)
        return self._locked(True, add, external=True)

    def admit_browser_user(self, args):
        def add(directory, data, active):
            if (self._browser_user_reason(directory, data, active) != 'user_confirmation' or
                    not browser_user_settings_approved(args)):
                raise ValueError('browser user operation unavailable')
            ident = self._begin_locked(directory, data, active, args.model, args.backend_model,
                                       private_proxy=getattr(args, 'incoming_private_proxy', False),
                                       external=True,
                                       private_mode=BROWSER_USER_OPERATION if args.incoming_private_proxy else None)
            # A normal user call has no experiment response-count quota.
            return ident, None
        return self._locked(True, add, external=True)

    def _personal_browser_reason(self, directory, data, active):
        price = external_price_status()
        if price != 'valid':
            return price
        if _runtime_fingerprint() != _LOADED_FINGERPRINT:
            return 'runtime_changed'
        if active is not None or any(record['status'] == 'pending' for record in data['attempts']):
            return 'pending'
        if len(data['attempts']) >= MAX_RECORDS:
            return 'unavailable'
        if directory is None:
            return 'prior_unavailable'
        for name, expected in (('external-self-confirmation-v1', b'reserved-v1'),
                               ('external-synthetic-additional-v1', b'reserved-synthetic-additional-v1')):
            try:
                fd = self._file(directory, name, os.O_RDONLY)
            except FileNotFoundError:
                return 'prior_unavailable'
            try:
                if os.read(fd, 64) != expected:
                    return 'prior_unavailable'
            finally:
                os.close(fd)
        if len(data['attempts']) < 2 or any(record['status'] != 'finished' for record in data['attempts'][-2:]):
            return 'prior_unavailable'
        try:
            fd = self._file(directory, 'external-personal-browser-20261116-v1', os.O_RDONLY)
        except FileNotFoundError:
            return 'external_confirmation'
        os.close(fd)
        return 'already_used'

    def personal_browser_snapshot(self):
        try:
            reason = self._locked(False, self._personal_browser_reason, external=True)
        except (OSError, ValueError, UnicodeError, TypeError, json.JSONDecodeError, RecursionError):
            reason = 'unavailable'
        return {'mode': EXTERNAL_SELF_CONFIRMATION, 'allowed': reason == 'external_confirmation',
                'reason': reason, 'monetary_cap_guaranteed': False}

    def admit_personal_browser(self, args):
        # A separate marker, never a reset of either preceding consumed grant.
        def add(directory, data, active):
            if (self._personal_browser_reason(directory, data, active) != 'external_confirmation' or
                    getattr(args, 'personal_browser_grant', None) is not True or
                    not external_settings_approved(args)):
                raise ValueError('personal browser confirmation unavailable')
            fd = self._file(directory, 'external-personal-browser-20261116-v1',
                            os.O_WRONLY | os.O_CREAT | os.O_EXCL)
            try:
                payload = b'reserved-personal-browser-v1'
                while payload:
                    count = os.write(fd, payload)
                    if count <= 0:
                        raise OSError('personal browser reservation write failed')
                    payload = payload[count:]
                os.fsync(fd)
            finally:
                os.close(fd)
            os.fsync(directory)
            ident = self._begin_locked(directory, data, active, args.model, args.backend_model, external=True)
            return ident, EXTERNAL_RESPONSE_STOP
        return self._locked(True, add, external=True)

    def admit(self, model, voice, backend_model, elapsed, usage, *, media=None, source=None,
              managed_audio=None, incoming_wait=None, incoming_technology=None, incoming_local_caller=None,
              incoming_external_consent=None, incoming_profile=None, incoming_sip_profile=None,
              allow_backend_charges=None, capture_policy=False, browser_audio=False, private_proxy=False,
              technical_short=False, managed_response_stop=False):
        """Check the current ledger and reserve an intent in the same cross-server lock."""
        def add(directory, data, active):
            view = _snapshot(data['attempts'], active, data)
            if type(technical_short) is not bool:
                raise ValueError('invalid trial timing mode')
            timing = ((TECHNICAL_SECONDS, TECHNICAL_USAGE_SECONDS) if technical_short else
                      (CONVERSATION_SECONDS, CONVERSATION_USAGE_SECONDS))
            if (self._reconciliation_dirty(directory) or self._plan_dirty(directory) or not view['allowed'] or (model, voice, backend_model, elapsed, usage) !=
                    ('gpt-live-1', 'harema', 'gpt-6-luna', *timing)):
                raise ValueError('paid trial budget is unresolved')
            plan = data.get('developer_plan')
            if incoming_technology == 'PJSIP' and (not plan or plan['conditions']['source'] != 'pjsip'):
                # A legacy unbound reconciliation cannot authorize a new real
                # telephone route merely because its arithmetic is within the limit.
                raise ValueError('captured PJSIP developer plan required')
            if type(private_proxy) is not bool:
                raise ValueError('invalid private Responses mode')
            if technical_short and (not browser_audio or not private_proxy):
                raise ValueError('short technical trial settings differ from plan')
            if type(managed_response_stop) is not bool:
                raise ValueError('invalid managed observation stop')
            if browser_audio and (not plan or plan['conditions'] != developer_plan_conditions('browser', private_proxy=private_proxy, technical_short=technical_short, managed_response_stop=managed_response_stop)):
                raise ValueError('browser caller developer plan required')
            if plan and ('managed_stop_mode' in plan['conditions']) != managed_response_stop:
                raise ValueError('managed observation stop differs from plan')
            if managed_response_stop and not browser_audio:
                raise ValueError('managed observation stop requires browser plan')
            if private_proxy and (not plan or any(plan['conditions'].get(k) != v for k, v in PRIVATE_RESPONSE_CONDITIONS.items())):
                raise ValueError('private Responses developer plan required')
            if not private_proxy and plan and set(plan['conditions']) & set(PRIVATE_RESPONSE_CONDITIONS):
                raise ValueError('paid trial settings differ from plan')
            if plan:
                conditions = plan['conditions']
                if (conditions['elapsed'], conditions['usage'], 'timing_mode' in conditions) != (elapsed, usage, technical_short):
                    raise ValueError('paid trial settings differ from plan')
                if (media, source, managed_audio, incoming_wait) != (conditions['media'], conditions['source'],
                        conditions['managed_audio'], conditions['incoming_wait']):
                    raise ValueError('paid trial settings differ from plan')
                if (incoming_technology, incoming_local_caller, incoming_external_consent, incoming_profile,
                        incoming_sip_profile, allow_backend_charges) != (
                        conditions['incoming_technology'], conditions['incoming_local_caller'],
                        conditions['incoming_external_consent'], conditions['incoming_profile'],
                        conditions['incoming_sip_profile'], conditions['allow_backend_charges']):
                    raise ValueError('paid trial settings differ from plan')
            risk_identity = None
            boundary_identity = None
            if plan and 'historical_risk' in plan:
                boundary_identity = _boundary_identity(plan['record_ids'])
                if 'successor' in plan:
                    _successor_exposure(plan, data)
                    risk_identity = boundary_identity
                else:
                    risk_identity = _risk_plan_identity(plan)
                    if _risk_plan_identities(plan) & set(data.get('consumed_risk_plans', [])):
                        raise ValueError('historical risk plan already consumed')
                if boundary_identity in data.get('consumed_risk_plans', []):
                    raise ValueError('historical risk boundary already consumed')
            ident = self._begin_locked(directory, data, active, model, backend_model, risk_identity, private_proxy,
                                       boundary_identity)
            policy = (dict(MANAGED_STOP_CONDITIONS) if managed_response_stop else
                      plan['historical_risk']['stop_observed_responses'] if risk_identity else None)
            return (ident, policy) if capture_policy else ident
        return self._locked(True, add)

    def register_plan(self, submission):
        """Register developer evidence only; never create a cost attestation or start a trial."""
        def save(directory, data, active):
            # A failed plan update must not revive an old plan after a later cost reconciliation.
            self._mark_plan_dirty(directory)
            if not isinstance(submission, dict) or set(submission) not in (PLAN_SUBMISSION_FIELDS, PLAN_SUBMISSION_FIELDS | {'unconfirmed_bounds'},
                                                                            PLAN_SUBMISSION_FIELDS | {'historical_risk'},
                                                                            PLAN_SUBMISSION_FIELDS | {'historical_risk', 'successor'}):
                raise ValueError('invalid developer plan submission')
            item = json.loads(json.dumps({**submission, 'kind': 'developer-v1',
                                          'captured_at': _stamp(), 'revision': secrets.token_hex(16),
                                          'record_ids': [record['id'] for record in data['attempts']]}))
            _developer_plan(item)
            now = _now()
            if not _developer_plan_applicable(item, now):
                raise ValueError('plan conditions or price capture unconfirmed')
            if active is not None or any(record['status'] == 'pending' for record in data['attempts']):
                raise ValueError('unfinished intent')
            old = data['reconciliation']
            if old and (old['organization'], old['project']) != (item['organization'], item['project']):
                raise ValueError('plan scope differs from reconciliation')
            if 'historical_risk' in item:
                provenance = [data.get('developer_plan')] + [entry.get('plan') for entry in
                    [*data.get('reconciliation_history', []), old] if isinstance(entry, dict)]
                if (data.get('consumed_risk_plans') and not any(isinstance(p, dict) and 'historical_risk' in p
                                                                for p in provenance)):
                    raise ValueError('consumed history lacks plan provenance')
                if 'successor' in item:
                    _successor_exposure(item, data)
                else:
                    if _risk_plan_identities(item) & set(data.get('consumed_risk_plans', [])):
                        raise ValueError('historical risk plan already consumed')
                    prior = _prior_risk_plan(data)
                    if prior and _risk_plan_identities(prior) & set(data.get('consumed_risk_plans', [])):
                        raise ValueError('successor evidence required')
                if _boundary_identity(item['record_ids']) in data.get('consumed_risk_plans', []):
                    raise ValueError('historical risk boundary already consumed')
            _, observed_input, observed_calls = _observed_floor(data['attempts'], data.get('private_journals'))
            if 'historical_risk' not in item and (item['input_tokens'] < observed_input or item['calls'] < observed_calls):
                raise ValueError('plan contradicts observed usage')
            if 'unconfirmed_bounds' in item and _unconfirmed_reserves(item, data['attempts'], data['times'], now, data.get('private_journals')) is None:
                raise ValueError('unconfirmed attempt bounds do not apply')
            data.update(version=data['version'] if data['version'] in (4, 5, 6, 7) else 3, developer_plan=item)
            self._write(directory, data)
            self._clear_plan_dirty(directory)
        return self._locked(True, save)

    def reconcile(self, submission):
        def save(directory, data, active):
            # This marker precedes validation and replace. A failed update cannot
            # silently leave a previously eligible snapshot usable after restart.
            self._mark_reconciliation_dirty(directory)
            records = data['attempts']
            aggregate = isinstance(submission, dict) and submission.get('kind') == 'aggregate-v1'
            now = _now()
            if aggregate:
                if set(submission) != AGGREGATE_FIELDS:
                    raise ValueError('invalid aggregate submission')
                registered = data.get('developer_plan')
                if registered is not None:
                    if (registered['organization'], registered['project']) != (submission['organization'], submission['project']):
                        raise ValueError('aggregate scope differs from developer plan')
                    plan = (registered.copy() if not self._plan_dirty(directory) and
                            registered['record_ids'] == [record['id'] for record in records] and
                            _developer_plan_applicable(registered, now, submission['organization'], submission['project'])
                            else None)
                else:
                    plan = _retained_plan(data['reconciliation'], submission, now)
                item = {**submission, 'plan': plan}
                _validate_aggregate(item, records)
                if plan and 'historical_risk' in plan:
                    expected = plan['historical_risk']['observation']
                    if any((Decimal(str(expected[key])) != Decimal(str(item[key])) if key == 'amount'
                            else expected[key] != item[key]) for key in OBSERVATION_FIELDS):
                        raise ValueError('risk observation differs from reconciliation')
            else:
                item = _validate_reconciliation(submission, records)
            if active is not None or any(r['status'] == 'pending' for r in records):
                raise ValueError('unfinished intent')
            covered = _included_ids(item)
            risk_plan = aggregate and plan and 'historical_risk' in plan
            if {r['id'] for r in records} != covered and not (risk_plan and covered <= {r['id'] for r in records}):
                raise ValueError('attempt boundary changed')
            start, end, observed = (_utc(item[k]) for k in ('period_start', 'period_end', 'observed_at'))
            if (start > _utc(HISTORY_EARLIEST) or end < _utc(HISTORY_LATEST) or
                    observed > now or now - observed > timedelta(hours=24)):
                raise ValueError('period or capture inadequate')
            observed_live, observed_input, observed_calls = _observed_floor(
                [r for r in records if r['id'] in covered] if risk_plan else records, data.get('private_journals'))
            if (Decimal(str(item['amount'])) < observed_live or
                    (not aggregate and (item['input_tokens'] < observed_input or item['calls'] < observed_calls))):
                raise ValueError('amount or plan contradicts observed usage')
            if aggregate:
                if not _aggregate_attempts_ok([r for r in records if r['id'] in covered], data['times'], start, end, observed_before=observed, allow_unconfirmed=True):
                    raise ValueError('aggregate attempts not established')
                if risk_plan and not _aggregate_attempts_ok(records, data['times'], start, now, allow_unconfirmed=True):
                    raise ValueError('risk attempt observations inconsistent')
            else:
                for record in records:
                    result = record['result']
                    if (result['finalization'] not in ('closed', 'not-started') or
                            (result['finalization'] == 'not-started' and result['connection_attempts'] != 0)):
                        raise ValueError('attempt termination unconfirmed')
                    times = data['times'].get(record['id'])
                    if times and (_utc(times['started']) < start or _utc(times['finished']) > end):
                        raise ValueError('attempt outside period')
                    if times:
                        ref = next(ref for ref in item['records'] if ref['id'] == record['id'])
                        when = _utc(ref['when'])
                        if not _utc(times['started']) <= when <= end:
                            raise ValueError('attempt reference outside recorded boundary')
            old = data['reconciliation']
            if old and (item['organization'] != old['organization'] or item['project'] != old['project'] or
                        start > _utc(old['period_start']) or end < _utc(old['period_end']) or
                        observed < _utc(old['observed_at']) or Decimal(str(item['amount'])) < Decimal(str(old['amount']))):
                raise ValueError('scope or cumulative amount regressed')
            # Copy through JSON: the caller cannot mutate the durable evidence after validation.
            if data['version'] not in (4, 5, 6, 7):
                data.update(version=4, developer_plan=data.get('developer_plan'), reconciliation_history=[])
            if old is not None and old != item:
                data['reconciliation_history'].append(old)
            data['reconciliation'] = json.loads(json.dumps(item, ensure_ascii=True))
            self._write(directory, data)
            try:
                os.unlink('reconciliation-pending', dir_fd=directory)
                os.fsync(directory)
            except OSError:
                try:
                    self._mark_reconciliation_dirty(directory)
                except OSError:
                    pass
                raise
        return self._locked(True, save)

    def reserve_private(self, ident):
        """Persist one uncertain additional call before constructing HTTPS."""
        def reserve(directory, data, active):
            journal = data.get('private_journals', {}).get(ident)
            if (active != ident or not journal or journal['sealed'] or
                    not any(r['id'] == ident and r['status'] == 'pending' for r in data['attempts']) or
                    _runtime_fingerprint() != _LOADED_FINGERPRINT):
                raise ValueError('private Responses admission unavailable')
            if journal['max_calls'] is not None and len(journal['attempts']) >= journal['max_calls']:
                # In-flight leases still settle independently and must stop
                # the call if their accounting fails.
                settled = {**journal, 'attempts': [e for e in journal['attempts'] if e['settled']]}
                if _private_unknown(settled):
                    raise ValueError('private Responses accounting unconfirmed')
                raise PrivateCallLimit('private Responses call limit reached')
            token = secrets.token_hex(16)
            journal['attempts'].append({'id': token, 'settled': False, 'usage': None})
            self._write(directory, data)
            return token
        return self._locked(False, reserve, allow_unknown=True)

    def settle_private(self, ident, token, raw):
        try:
            safe = _usage(raw)
        except (TypeError, ValueError, UnicodeError):
            safe = None
        def settle(directory, data, active):
            journal = data.get('private_journals', {}).get(ident)
            if active != ident or not journal or not any(r['id'] == ident and r['status'] == 'pending' for r in data['attempts']):
                raise ValueError('private Responses receipt is late')
            matches = [e for e in journal['attempts'] if e['id'] == token and not e['settled']]
            if len(matches) != 1:
                raise ValueError('private Responses receipt unavailable')
            matches[0].update(settled=True, usage=safe)
            self._write(directory, data)
            settled = {**journal, 'attempts': [e for e in journal['attempts'] if e['settled']]}
            return not _private_unknown(settled)
        return self._locked(False, settle, allow_unknown=True)

    def seal_private(self, ident):
        def seal(directory, data, active):
            journal = data.get('private_journals', {}).get(ident)
            if journal and journal['sealed']:
                return
            if active != ident or not journal:
                raise ValueError('private Responses admission unavailable')
            if not journal['sealed']:
                journal['sealed'] = True
                self._write(directory, data)
        return self._locked(False, seal, allow_unknown=True)

    def finish(self, ident, result):
        safe = _safe_result(result)
        def finish_record(directory, data, active):
            records = data['attempts']
            matches = [record for record in records if record['id'] == ident and record['status'] == 'pending']
            if len(matches) != 1 or active != ident:
                raise ValueError('unresolved paid trial not found')
            journal = data.get('private_journals', {}).get(ident)
            if journal:
                journal['sealed'] = True
                safe['responses'].extend(e['usage'] for e in journal['attempts'] if e['usage'] is not None)
                if _private_uncertain(journal, safe['responses']):
                    safe['responses_invalid_or_missing'] = True
            matches[0].update(status='finished', result=safe)
            if ident in data['times']:
                data['times'][ident]['finished'] = _stamp()
            self._write(directory, data)
            # Keep this separate marker until the replacement AND its directory
            # sync succeed. Even a post-rename failure remains unresolved.
            os.unlink('active', dir_fd=directory)
            os.fsync(directory)
        self._locked(False, finish_record, allow_unknown=True)

    def finish_stale_pending(self):
        """Server start only: an earlier process's pending intent can never be
        finished by that process. Record it as unconfirmed instead of blocking
        every later start. Nothing is deleted."""
        def resolve(directory, data, active):
            stale = [record for record in data['attempts'] if record['status'] == 'pending']
            if not stale and active is None:
                return 0
            for record in stale:
                journal = data.get('private_journals', {}).get(record['id'])
                if journal:
                    journal['sealed'] = True
                record.update(status='finished', result=_safe_result({}))
                if record['id'] in data['times']:
                    data['times'][record['id']]['finished'] = _stamp()
            self._write(directory, data)
            if active is not None:
                os.unlink('active', dir_fd=directory)
                os.fsync(directory)
            return len(stale)
        try:
            return self._locked(False, resolve, allow_unknown=True)
        except (OSError, ValueError, UnicodeError, TypeError, json.JSONDecodeError, RecursionError):
            return None

    def snapshot(self):
        try:
            def view(directory, data, active):
                result = _snapshot(data['attempts'], active, data)
                if self._reconciliation_dirty(directory):
                    result.update(allowed=False, reason='reconciliation_unconfirmed',
                                  actual_total_usd=None, remaining_usd=None, shortfall_usd=None,
                                  unreflected_reserve_usd=None, unreflected_live_usd=None,
                                  unreflected_responses_usd=None, historical_risk=None,
                                  historical_risk_live_usd=None, historical_risk_responses_usd=None,
                                  previous_exposure_live_usd=None, previous_exposure_responses_usd=None,
                                  successor_context=None,
                                  stop_margin_usd=None, planned_total_usd=None, planned_headroom_usd=None)
                if self._plan_dirty(directory):
                    result.update(allowed=False, plan_registration={'status': 'unconfirmed'},
                                  next_live_60s_estimate_usd=None, next_live_estimate_usd=None, next_responses_estimate_usd=None,
                                  unreflected_reserve_usd=None, unreflected_live_usd=None,
                                  unreflected_responses_usd=None, historical_risk=None,
                                  historical_risk_live_usd=None, historical_risk_responses_usd=None,
                                  previous_exposure_live_usd=None, previous_exposure_responses_usd=None,
                                  stop_margin_usd=None, planned_total_usd=None, planned_headroom_usd=None)
                    if not result['pending_attempts'] and not self._reconciliation_dirty(directory):
                        result['reason'] = 'plan_unconfirmed'
                return result
            return self._locked(False, view)
        except PriorBudgetRequired:
            result = _snapshot([])
            result.update(ledger_status='unavailable', attempts=None, live_usage_seconds=None,
                          observed_live_estimate_usd=None, observed_responses=None, pending_attempts=None,
                          attempt_observations=None, reason='prior_history_required')
            return result
        except (OSError, ValueError, UnicodeError, TypeError, json.JSONDecodeError, RecursionError):
            result = _snapshot([])
            result.update(ledger_status='unavailable', attempts=None, live_usage_seconds=None,
                          observed_live_estimate_usd=None, observed_responses=None, pending_attempts=None,
                          attempt_observations=None, reason='ledger_unavailable')
            return result


def _snapshot(records, active=None, data=None):
    data = data or _empty()
    journals = data.get('private_journals', {})
    seconds = list(HISTORY)
    live_cost = sum(Decimal(value) for value in HISTORY if value is not None) * LIVE_PER_MINUTE / 60
    unique, duplicates, conflicts, malformed = {}, 0, 0, 0
    pending = int(active is not None and not any(record['id'] == active and record['status'] == 'pending' for record in records))
    observations = []
    for record in records:
        result = record['result']
        if record['status'] == 'pending':
            pending += 1
            seconds.append(None)
            observations.append({'status': 'pending', 'model': record['model'], 'backend': record['backend'],
                                 'connection_attempts': None, 'finalization': 'unconfirmed', 'live_seconds': None,
                                 'responses_received': None, 'response_records_partial': True,
                                 'responses_completeness': 'unconfirmed', 'journal_incomplete': True})
            journal = journals.get(record['id'])
            if journal:
                observations[-1]['private_responses_attempts'] = len(journal['attempts'])
                observations[-1]['private_responses_unconfirmed'] = _private_unknown(journal)
            continue
        value = result['live_seconds']
        seconds.append(value)
        observations.append({'status': 'finished', 'model': record['model'], 'backend': record['backend'],
                             'connection_attempts': result['connection_attempts'], 'finalization': result['finalization'],
                             'live_seconds': value, 'responses_received': len(result['responses']),
                             'response_records_partial': result['responses_invalid_or_missing'] or
                             any(not _complete_usage(item) for item in result['responses']),
                             'responses_completeness': 'unconfirmed' if record['backend'] != 'none' else 'not-configured',
                             'journal_incomplete': active == record['id']})
        journal = journals.get(record['id'])
        if journal:
            observations[-1]['private_responses_attempts'] = len(journal['attempts'])
            observations[-1]['private_responses_unconfirmed'] = _private_uncertain(journal, result['responses'])
        if value is not None and record['model'] == 'gpt-live-1':
            live_cost += Decimal(str(value)) * LIVE_PER_MINUTE / 60
        if result['responses_invalid_or_missing']:
            malformed += 1
        for item in result['responses']:
            ident = item['id_hash']
            if ident in unique:
                duplicates += 1
                if unique[ident][0] != item or unique[ident][1] != record['backend']:
                    conflicts += 1
            else:
                unique[ident] = (item, record['backend'])
    partial = sum(not _complete_usage(item) for item, _ in unique.values())
    known_input = sum(item['input_tokens'] for item, _ in unique.values() if item['input_tokens'] is not None)
    known_output = sum(item['output_tokens'] for item, _ in unique.values() if item['output_tokens'] is not None)
    response_cost = Decimal(0)
    estimable = bool(unique) and not partial and not conflicts and not malformed
    for item, model in unique.values():
        if model != 'gpt-6-luna' or item['input_tokens'] is None or item['input_tokens'] > 272000:
            estimable = False
            continue
        if _complete_usage(item):
            uncached = item['input_tokens'] - item['cached_tokens'] - item['cache_write_tokens']
            response_cost += (Decimal(uncached) * Decimal('.10') + Decimal(item['cached_tokens']) * Decimal('.01') +
                              Decimal(item['cache_write_tokens']) * Decimal('.125') + Decimal(item['output_tokens']) * Decimal('.50')) / 1000000
    view = {
        'limit_usd': int(LIMIT), 'attempts': len(HISTORY) + len(records), 'live_usage_seconds': seconds,
        'observed_live_estimate_usd': float(live_cost), 'responses_usage': 'incomplete_or_unknown',
        'observed_responses': {'unique': len(unique), 'duplicates': duplicates, 'conflicts': conflicts,
                               'partial': partial, 'malformed_or_missing_runs': malformed,
                               'input_tokens_known': known_input, 'output_tokens_known': known_output,
                               'standard_reference_usd': float(response_cost) if estimable else None},
        'ledger_status': 'pending' if pending else 'ready', 'pending_attempts': pending, 'attempt_observations': observations,
        'actual_total_usd': None, 'next_live_60s_estimate_usd': None, 'next_live_estimate_usd': None, 'next_responses_estimate_usd': None,
        'reserve_usd': float(RESERVE), **decide(None, None), 'monetary_cap_guaranteed': False,
    }
    item = data.get('reconciliation')
    registered = data.get('developer_plan')
    applicable = bool(registered and registered['record_ids'] == [record['id'] for record in records] and
                      _developer_plan_applicable(registered, _now()))
    view['plan_registration'] = ({'status': 'registered' if applicable else 'expired_or_changed',
                                  'organization': registered['organization'], 'project': registered['project'],
                                  'captured_at': registered['captured_at'],
                                  'price_observed_at': registered['price_observed_at']} if registered else None)
    view.update(reconciliation=None, unreflected_reserve_usd=None,
                unreflected_live_usd=None, unreflected_responses_usd=None,
                historical_risk=None, historical_risk_live_usd=None, historical_risk_responses_usd=None,
                previous_exposure_live_usd=None, previous_exposure_responses_usd=None,
                successor_context=_successor_offer(data),
                stop_margin_usd=None, planned_total_usd=None, planned_headroom_usd=None,
                reconciliation_history=[{key: old[key] for key in ('source', 'organization', 'project', 'period_start', 'period_end', 'observed_at', 'amount')}
                                        for old in data.get('reconciliation_history', [])],
                record_references=[{'id': record['id'], 'status': record['status'],
                                    'finalization': record['result']['finalization'] if record['result'] else 'unconfirmed',
                                    **data.get('times', {}).get(record['id'], {'started': None, 'finished': None})}
                                   for record in records])
    if item is None:
        view['reason'] = 'unreconciled' if not pending else 'pending'
        return view
    aggregate = item.get('kind') == 'aggregate-v1'
    plan = item['plan'] if aggregate else item
    if registered is not None and (not aggregate or plan != registered or not applicable or
                                   (registered['organization'], registered['project']) !=
                                   (item['organization'], item['project'])):
        plan = None
    if plan and plan.get('kind') == 'developer-v1':
        view['plan_conditions'] = plan['conditions'].copy()
    summary_keys = ('source', 'organization', 'project', 'period_start', 'period_end', 'observed_at', 'amount')
    view['reconciliation'] = {key: item[key] for key in summary_keys}
    view['actual_total_usd'] = float(Decimal(str(item['amount'])))
    if plan:
        view['reconciliation'].update({key: plan[key] for key in PLAN_FIELDS if key != 'price_confirmed'})
        effective_plan = plan
        if 'historical_risk' in plan:
            _, observed_input, observed_calls = _observed_floor(records, journals)
            effective_plan = {**plan, 'input_tokens': max(plan['input_tokens'], observed_input),
                              'calls': (plan['calls'] if 'managed_stop_mode' in plan['conditions']
                                        else max(plan['calls'], observed_calls))}
        live, response, delayed_live, delayed_responses = _delayed_components(effective_plan)
        live_seconds = plan.get('conditions', {}).get('usage', CONVERSATION_USAGE_SECONDS)
        view.update(next_live_estimate_usd=float(live), next_live_60s_estimate_usd=float(live) if live_seconds == 60 else None,
                    next_responses_estimate_usd=float(response),
                    unreflected_reserve_usd=None)
    if pending:
        view['reason'] = 'pending'
        return view
    covered = _included_ids(item)
    risk_plan = aggregate and plan and 'historical_risk' in plan
    if {r['id'] for r in records} != covered and not (risk_plan and covered <= {r['id'] for r in records}):
        # A newer attempt may have unreported or incomplete usage. A projection
        # made before it started cannot establish that its charge is included.
        view.update(reason='unreflected_unknown', unreflected_reserve_usd=None)
        return view
    start, end, observed = (_utc(item[k]) for k in ('period_start', 'period_end', 'observed_at'))
    if (start > _utc(HISTORY_EARLIEST) or end < _utc(HISTORY_LATEST) or observed > _now()):
        view['reason'] = 'period_inadequate'
        return view
    if aggregate:
        if not _aggregate_attempts_ok([r for r in records if r['id'] in covered], data.get('times', {}), start, end, observed_before=observed, allow_unconfirmed=True):
            view['reason'] = 'termination_unconfirmed'
            return view
        if risk_plan and not _aggregate_attempts_ok(records, data.get('times', {}), start, _now(), allow_unconfirmed=True):
            view['reason'] = 'termination_unconfirmed'
            return view
    else:
        for record in records:
            result, times = record['result'], data.get('times', {}).get(record['id'])
            if (result['finalization'] not in ('closed', 'not-started') or
                    (result['finalization'] == 'not-started' and result['connection_attempts'] != 0)):
                view['reason'] = 'termination_unconfirmed'
                return view
            if times:
                ref = next(ref for ref in item['records'] if ref['id'] == record['id'])
                if not (start <= _utc(times['started']) <= _utc(ref['when']) <= end and
                        _utc(times['finished']) <= end):
                    view['reason'] = 'period_inadequate'
                    return view
    if _now() - observed > timedelta(hours=24):
        view['reason'] = 'stale'
        return view
    actual = Decimal(str(item['amount']))
    observed_live, observed_input, observed_calls = _observed_floor(
        [r for r in records if r['id'] in covered] if risk_plan else records, journals)
    if actual < observed_live:
        view['reason'] = 'observed_conflict'
        return view
    if plan is None or (aggregate and (_now() - _utc(plan['captured_at']) > timedelta(hours=24) or
                         ('historical_risk' not in plan and
                          (plan['input_tokens'] < observed_input or plan['calls'] < observed_calls)))):
        view.update(reason='plan_unconfirmed', actual_total_usd=float(actual),
                    next_responses_estimate_usd=None, unreflected_reserve_usd=None)
        return view
    if 'historical_risk' not in plan and (plan['input_tokens'] < observed_input or plan['calls'] < observed_calls):
        view['reason'] = 'observed_conflict'
        return view
    if 'historical_risk' in plan:
        if any(_private_uncertain(journals.get(r['id']), r['result']['responses']) for r in records):
            # A generic historic stress assumption does not prove an in-flight
            # or unreceipted additional request has finished or is bounded.
            view.update(reason='termination_unconfirmed', unreflected_reserve_usd=None)
            return view
        expected = plan['historical_risk']['observation']
        if (not aggregate or any((Decimal(str(expected[key])) != Decimal(str(item[key])) if key == 'amount'
                                  else expected[key] != item[key]) for key in OBSERVATION_FIELDS)):
            view['reason'] = 'plan_unconfirmed'
            return view
        if 'successor' in plan:
            try:
                historic_live, historic_responses, effective, previous_live, previous_responses = _successor_exposure(plan, data)
            except (KeyError, TypeError, ValueError):
                view['reason'] = 'plan_unconfirmed'
                return view
            extra_live, extra_responses = historic_live + previous_live, historic_responses + previous_responses
            view.update(previous_exposure_live_usd=float(previous_live),
                        previous_exposure_responses_usd=float(previous_responses))
        else:
            if (_risk_plan_identities(plan) & set(data.get('consumed_risk_plans', [])) or
                    _boundary_identity(plan['record_ids']) in data.get('consumed_risk_plans', [])):
                view['reason'] = 'plan_unconfirmed'
                return view
            historic_live, historic_responses, effective = _historical_risk(plan, records, journals)
            extra_live, extra_responses = historic_live, historic_responses
        exposure = extra_live, extra_responses
        view.update(historical_risk={'classification': 'assumption_not_bound',
                                     'source_ref': plan['historical_risk']['source_ref'],
                                     'source_sha256': plan['historical_risk']['source_sha256'],
                                     'basis': plan['historical_risk']['basis'],
                                     'assumed': {key: plan['historical_risk'][key] for key in
                                                 ('live_seconds', 'response_calls', 'response_input_tokens', 'response_output_tokens', 'stop_observed_responses')},
                                     'effective': effective,
                                     'next_input_tokens': effective_plan['input_tokens'], 'next_calls': effective_plan['calls']},
                    historical_risk_live_usd=float(historic_live), historical_risk_responses_usd=float(historic_responses),
                    stop_margin_usd=float(delayed_live + delayed_responses))
    else:
        exposure = _unconfirmed_reserves(plan, records, data.get('times', {}), _now(), journals)
    if exposure is None:
        view.update(reason='termination_unconfirmed', unreflected_reserve_usd=None)
        return view
    extra_live, extra_responses = exposure
    reserved_live, reserved_responses = delayed_live + extra_live, delayed_responses + extra_responses
    view.update(unreflected_live_usd=float(reserved_live), unreflected_responses_usd=float(reserved_responses),
                 unreflected_reserve_usd=float(reserved_live + reserved_responses),
                 unconfirmed_bounds=plan.get('unconfirmed_bounds', []),
                 **decide(actual + reserved_live + reserved_responses, live + response))
    if 'historical_risk' in plan:
        total = actual + reserved_live + reserved_responses + live + response + RESERVE
        view.update(planned_total_usd=float(total), planned_headroom_usd=float(LIMIT - total))
    return view


def snapshot():
    return BudgetLedger().snapshot()
