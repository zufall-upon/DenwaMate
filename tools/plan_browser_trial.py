#!/usr/bin/env python3
"""Legacy plan submission is unavailable in external self-confirmation mode."""
import argparse
from datetime import timedelta
from pathlib import Path

import api_budget

REFUSAL = ('Legacy budget plan registration and reconciliation are unavailable. '
           'Check the cumulative 30 USD externally, including past, unknown, '
           'unreflected and estimated costs; use explicit self-confirmation in '
           'the browser. The app does not calculate or verify your costs. '
           'An expired price deadline still prevents a paid start.')


def _capture_observation(plan, budget):
    """Bind unchanged stress assumptions to the reconciled observation.

    Do not read a private ledger or refresh evidence timestamps. The existing
    exact-match contract remains in force after registration.
    """
    if 'historical_risk' not in plan:
        return
    # Capturing a still-confirmed observation does not validate or register a
    # plan. The public submit entrypoint below is unconditionally unavailable.
    if (not isinstance(budget, dict) or budget.get('ledger_status') != 'ready' or
            budget.get('pending_attempts') != 0 or
            budget.get('reason') not in ('plan_unconfirmed', 'within_plan', 'insufficient') or
            (budget.get('plan_registration') or {}).get('status') == 'unconfirmed'):
        raise ValueError('current provider observation unavailable or unconfirmed')
    try:
        current = {key: budget['reconciliation'][key] for key in api_budget.OBSERVATION_FIELDS}
    except (KeyError, TypeError):
        raise ValueError('current provider observation unavailable or unconfirmed') from None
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


def submit(port, plan, observation=None, *, private_proxy=False, technical_short=False, successor=False, managed_response_stop=False):
    # Do not connect, read observations or mutate a plan under this contract.
    raise ValueError(REFUSAL)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=8765)
    parser.add_argument('--plan', type=Path, required=True, help='developer-reviewed private JSON, without conditions or secrets')
    parser.add_argument('--private-proxy', action='store_true', help='include the additional bounded private Responses assumption')
    parser.add_argument('--technical-short', action='store_true', help='select the separate startup-inclusive 120-second private browser trial')
    parser.add_argument('--successor', action='store_true', help='request the validated one-time successor at the current boundary')
    parser.add_argument('--managed-response-stop', action='store_true', help='capture the reviewed unique-created observation stop for the short trial')
    parser.add_argument('--observation', type=Path, help='existing external aggregate observation JSON; never an API key')
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error('invalid port')
    print(REFUSAL)
    raise SystemExit(1)


if __name__ == '__main__':
    main()
