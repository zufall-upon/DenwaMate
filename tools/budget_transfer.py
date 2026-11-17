#!/usr/bin/env python3
"""Transfer selected campaign observations, not keys, audio, or a paid-start grant.

The transfer is a point-in-time cutover, not synchronization between computers.
The original ledger and its supporting evidence must remain on the source.
"""
import argparse
import copy
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys

sys.dont_write_bytecode = True
import api_budget


FORMAT = 'denwamate-budget-observations-v1'
MAX_TRANSFER_BYTES = 4 * api_budget.MAX_BYTES
EVIDENCE_NOTE = ('Imported prior aggregate observation; original coverage evidence remains on the source. '
                 'This import is not a new provider verification.')
OBSERVATION_FIELDS = (*api_budget.OBSERVATION_FIELDS, 'kind', 'history_included',
                      'account_confirmed', 'records')
PLAN_NUMBERS = ('input_tokens', 'calls', 'delay_seconds', 'delay_calls', 'captured_at')
RISK_NUMBERS = ('live_seconds', 'response_calls', 'response_input_tokens',
                'response_output_tokens', 'stop_observed_responses')
CONDITION_FIELDS = ('model', 'voice', 'backend', 'backend_model', 'media', 'source',
                    'managed_audio', 'incoming_technology', 'incoming_wait', 'elapsed', 'usage',
                    'output_tokens', 'retry', 'live_usd_per_minute', 'input_usd_per_million',
                    'output_usd_per_million', 'input_multiplier', 'output_multiplier', 'live_multiplier',
                    'runtime_sha256', *api_budget.PRIVATE_RESPONSE_CONDITIONS)


def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=True, sort_keys=True,
                                     separators=(',', ':')).encode('ascii')).hexdigest()


def _plan_summary(plan):
    """Numbers and one-way evidence references, never the prose or profile paths."""
    if not isinstance(plan, dict):
        return None
    result = {'original_sha256': _digest(plan),
              'numbers': {key: plan[key] for key in PLAN_NUMBERS if key in plan}}
    conditions = plan.get('conditions')
    if isinstance(conditions, dict):
        result['conditions'] = {key: conditions[key] for key in CONDITION_FIELDS if key in conditions}
    risk = plan.get('historical_risk')
    if isinstance(risk, dict):
        result['historical_risk'] = {key: risk[key] for key in RISK_NUMBERS if key in risk}
        result['historical_risk']['evidence_sha256'] = _digest(risk)
    bounds = plan.get('unconfirmed_bounds')
    if isinstance(bounds, list):
        result['unconfirmed_bounds'] = [
            {'attempt_id': item['attempt_id'], 'live_max_seconds': item['live_max_seconds'],
             'responses_max_calls': item['responses_max_calls'],
             'responses_max_input_tokens': item['responses_max_input_tokens'],
             'responses_max_output_tokens': item['responses_max_output_tokens'],
             'evidence_sha256': _digest(item)} for item in bounds]
    return result


def _observation(item):
    # Legacy line-item attestations cannot be converted into an aggregate claim.
    if not isinstance(item, dict) or item.get('kind') != 'aggregate-v1':
        raise ValueError('legacy observation requires manual review; source remains unchanged')
    selected = {key: copy.deepcopy(item[key]) for key in OBSERVATION_FIELDS}
    selected.update(coverage_evidence=EVIDENCE_NOTE, plan=None)
    return selected


def build_transfer(ledger):
    """Project a locked ledger into an observation-only, non-authorizing transfer."""
    def project(directory, data, active):
        if directory is None:
            raise ValueError('source ledger missing')
        try:
            fd = ledger._file(directory, 'ledger.json', os.O_RDONLY)
        except FileNotFoundError:
            raise ValueError('source ledger missing') from None
        else:
            os.close(fd)
        if (active is not None or ledger._plan_dirty(directory) or ledger._reconciliation_dirty(directory) or
                any(record['status'] == 'pending' for record in data['attempts'])):
            raise ValueError('source has an unresolved journal or active intent')
        if data.get('reconciliation') is None:
            raise ValueError('source has no prior cumulative observation')
        history = data.get('reconciliation_history', [])
        observations = [*history, data['reconciliation']]
        # The v1 portable format discards reconciled plans. Dropping a
        # successor's predecessor and boundary evidence could renew a spent
        # right, so this older format must not transfer that state.
        if (isinstance(data.get('developer_plan'), dict) and 'successor' in data['developer_plan'] or
                any(isinstance(item.get('plan'), dict) and 'successor' in item['plan'] for item in observations)):
            raise ValueError('successor history requires the source ledger')
        converted = [_observation(item) for item in observations]
        portable = {'version': data['version'] if data['version'] in (6, 7) else 5, 'attempts': copy.deepcopy(data['attempts']),
                    'times': copy.deepcopy(data.get('times', {})),
                    'reconciliation': converted[-1], 'developer_plan': None,
                    'reconciliation_history': converted[:-1],
                    'consumed_risk_plans': copy.deepcopy(data.get('consumed_risk_plans', []))}
        if data['version'] in (6, 7):
            portable['private_journals'] = copy.deepcopy(data['private_journals'])
        api_budget._validate(portable)
        metadata = [{'coverage_evidence_sha256': _digest(item['coverage_evidence']),
                     'plan': _plan_summary(item.get('plan'))} for item in observations]
        return {'format': FORMAT, 'ledger': portable, 'observation_metadata': metadata,
                'registered_plan': _plan_summary(data.get('developer_plan'))}
    return ledger._locked(False, project)


def _validate_transfer(item):
    if (not isinstance(item, dict) or set(item) != {'format', 'ledger', 'observation_metadata', 'registered_plan'}
            or item['format'] != FORMAT):
        raise ValueError('invalid transfer format')
    data = item['ledger']
    api_budget._validate(data)
    if (data['version'] not in (5, 6, 7) or data['developer_plan'] is not None or data['reconciliation'] is None or
            any(record['status'] != 'finished' for record in data['attempts'])):
        raise ValueError('invalid transfer state')
    observations = [*data['reconciliation_history'], data['reconciliation']]
    if (not isinstance(item['observation_metadata'], list) or
            len(item['observation_metadata']) != len(observations)):
        raise ValueError('invalid transfer observation metadata')
    for observation, meta in zip(observations, item['observation_metadata']):
        if (observation.get('kind') != 'aggregate-v1' or observation.get('plan') is not None or
                observation.get('coverage_evidence') != EVIDENCE_NOTE or
                not isinstance(meta, dict) or set(meta) != {'coverage_evidence_sha256', 'plan'} or
                not isinstance(meta['coverage_evidence_sha256'], str) or
                not re.fullmatch(r'[0-9a-f]{64}', meta['coverage_evidence_sha256'])):
            raise ValueError('invalid transferred observation')
    return data


def export_transfer(ledger, output):
    item = build_transfer(ledger)
    encoded = json.dumps(item, ensure_ascii=True, sort_keys=True, separators=(',', ':')).encode('ascii')
    if len(encoded) > MAX_TRANSFER_BYTES:
        raise ValueError('transfer too large')
    fd = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        os.fchmod(fd, 0o600)
        remaining = memoryview(encoded)
        while remaining:
            written = os.write(fd, remaining)
            if written <= 0:
                raise OSError('transfer write failed')
            remaining = remaining[written:]
        os.fsync(fd)
    finally:
        os.close(fd)
    return hashlib.sha256(encoded).hexdigest(), len(item['ledger']['attempts'])


def import_transfer(ledger, source, expected_sha256):
    if not isinstance(expected_sha256, str) or not re.fullmatch(r'[0-9a-f]{64}', expected_sha256):
        raise ValueError('expected transfer SHA-256 required')
    fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_TRANSFER_BYTES:
            raise ValueError('unsafe transfer file')
        with os.fdopen(fd, 'rb') as stream:
            fd = None
            encoded = stream.read(MAX_TRANSFER_BYTES + 1)
    finally:
        if fd is not None:
            os.close(fd)
    if len(encoded) > MAX_TRANSFER_BYTES or hashlib.sha256(encoded).hexdigest() != expected_sha256:
        raise ValueError('transfer SHA-256 mismatch')
    def unique_object(pairs):
        obj = {}
        for key, value in pairs:
            if key in obj:
                raise ValueError('duplicate transfer field')
            obj[key] = value
        return obj
    item = json.loads(encoded, object_pairs_hook=unique_object)
    data = _validate_transfer(item)
    def install(directory, _existing, active):
        if active is not None:
            raise ValueError('target already has an active journal')
        # Never overwrite even an empty, invalid, or interrupted target ledger.
        for name in ('ledger.json', 'active', 'plan-pending', 'reconciliation-pending'):
            try:
                os.stat(name, dir_fd=directory, follow_symlinks=False)
            except FileNotFoundError:
                continue
            raise ValueError('target budget history already exists or is unresolved')
        ledger._write(directory, copy.deepcopy(data))
    ledger._locked(True, install)
    return len(data['attempts'])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation', choices=('export', 'import'))
    parser.add_argument('transfer_file', type=Path)
    parser.add_argument('--sha256', help='SHA-256 shown by export; required for import')
    args = parser.parse_args(argv)
    # Explicit directory allows initialization only through the guarded import.
    ledger = api_budget.BudgetLedger(api_budget.DEFAULT_DIRECTORY)
    try:
        if args.operation == 'export':
            if args.sha256 is not None:
                raise ValueError('SHA-256 is only used for import')
            digest, count = export_transfer(ledger, args.transfer_file)
            print(f'Observation transfer created: {count} additional attempts; SHA-256 {digest}')
        else:
            count = import_transfer(ledger, args.transfer_file, args.sha256)
            print(f'Imported {count} additional attempts. Paid start still requires a current plan and reconciliation.')
    except (OSError, ValueError, TypeError, KeyError, UnicodeError, RecursionError) as error:
        print(f'Transfer refused ({type(error).__name__}); source and existing target are not replaced.', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
