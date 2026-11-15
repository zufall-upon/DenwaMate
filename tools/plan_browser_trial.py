#!/usr/bin/env python3
"""Submit a developer-reviewed budget plan for the local browser-caller route.

The input contains assumptions and evidence, never API keys or SIP passwords.
This operation neither reconciles the user's provider observation nor starts a call.
"""
import argparse
import copy
from datetime import timedelta
import json
from pathlib import Path

from websockets.sync.client import connect

import api_budget


def _capture_observation(plan, budget):
    """Bind unchanged stress assumptions to the saved public observation.

    Do not read a private ledger, refresh evidence timestamps, or reconcile as
    part of registration. The same observation must be re-submitted through
    the public reconciliation action after registration; its actual observer
    and the evidence for its scope must not be misrepresented.
    """
    if 'historical_risk' not in plan:
        return
    if (not isinstance(budget, dict) or budget.get('ledger_status') != 'ready' or
            budget.get('pending_attempts') != 0 or
            budget.get('reason') not in ('plan_unconfirmed', 'within_plan', 'insufficient')):
        raise ValueError('save a current provider observation in the UI first')
    try:
        current = {key: budget['reconciliation'][key] for key in api_budget.OBSERVATION_FIELDS}
    except (KeyError, TypeError):
        raise ValueError('save a current provider observation in the UI first') from None
    original = plan['historical_risk']['observation']
    api_budget._scope(current)
    now = api_budget._now()
    start, end, observed = (api_budget._utc(current[key]) for key in ('period_start', 'period_end', 'observed_at'))
    amount, prior_amount = api_budget._number(current['amount']), api_budget._number(original['amount'])
    if (current['source'] not in ('dashboard', 'csv-view') or
            (current['organization'], current['project']) != (plan['organization'], plan['project']) or
            (current['organization'], current['project']) != (original['organization'], original['project']) or
            not start < end <= observed <= now or now - observed > timedelta(hours=24) or
            observed <= api_budget._utc(original['observed_at']) or
            start > api_budget._utc(original['period_start']) or end < api_budget._utc(original['period_end']) or
            amount is None or prior_amount is None or amount < prior_amount):
        raise ValueError('current observation does not preserve the reviewed cumulative scope')
    plan['historical_risk']['observation'] = current


def submit(port, plan, *, private_proxy=False, technical_short=False, successor=False):
    if not isinstance(plan, dict) or 'conditions' in plan:
        raise ValueError('developer plan must omit conditions')
    captured = copy.deepcopy(plan)
    captured['conditions'] = api_budget.developer_plan_conditions('browser', private_proxy=private_proxy, technical_short=technical_short)
    origin = f'http://127.0.0.1:{port}'
    with connect(f'ws://127.0.0.1:{port}/setup', origin=origin, proxy=None, open_timeout=3, close_timeout=1) as ws:
        ready = json.loads(ws.recv(timeout=5))
        if ready.get('type') != 'ready' or not isinstance(ready.get('token'), str):
            raise ValueError('setup connection unavailable')
        _capture_observation(captured, ready.get('budget'))
        if successor:
            offer = (ready.get('budget') or {}).get('successor_context')
            if 'successor' in captured or not isinstance(offer, dict):
                raise ValueError('successor evidence unavailable')
            captured['successor'] = copy.deepcopy(offer)
        ws.send(json.dumps({'action': 'register-budget-plan', 'token': ready['token'], 'settings': captured}))
        result = json.loads(ws.recv(timeout=5))
        if result.get('action') != 'register-budget-plan' or result.get('ok') is not True:
            raise ValueError('plan rejected')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=8765)
    parser.add_argument('--plan', type=Path, required=True, help='developer-reviewed private JSON, without conditions or secrets')
    parser.add_argument('--private-proxy', action='store_true', help='include the additional bounded private Responses assumption')
    parser.add_argument('--technical-short', action='store_true', help='select the separate startup-inclusive 120-second private browser trial')
    parser.add_argument('--successor', action='store_true', help='request the validated one-time successor at the current boundary')
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error('invalid port')
    try:
        if args.plan.stat().st_size > 1_000_000:
            raise ValueError('plan too large')
        with args.plan.open(encoding='utf-8') as source:
            plan = json.load(source)
        submit(args.port, plan, private_proxy=args.private_proxy, technical_short=args.technical_short,
               successor=args.successor)
    except Exception:
        print('Plan not registered. Save a current provider observation in the UI; verify reviewed assumptions, scope, prices and server state.')
        raise SystemExit(1) from None
    print('Plan registered for this source and browser route. Re-submit the same saved observation through public reconciliation; admission is still required.')


if __name__ == '__main__':
    main()
