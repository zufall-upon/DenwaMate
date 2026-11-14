#!/usr/bin/env python3
"""Extract private observations from supported old source; never copy a ledger or start API."""
import argparse
from pathlib import Path

import budget_baseline


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('legacy_tools', type=Path, help='private copy of the previous tools directory')
    parser.add_argument('private_directory', type=Path, help='existing owner-private root, outside the source tree')
    args = parser.parse_args()
    root = args.private_directory
    source = Path(__file__).resolve().parents[1]
    if not root.is_absolute() or root.resolve().is_relative_to(source):
        raise ValueError('private directory must be absolute and outside the source tree')
    data = budget_baseline.from_legacy((args.legacy_tools / 'api_budget.py').read_bytes(),
                                      (args.legacy_tools / 'api_setup.py').read_bytes())
    budget_baseline.save_new(data, root / 'budget-private')
    print('Private baseline preserved; ledger, permits and API state were not changed.')


if __name__ == '__main__':
    main()
