#!/usr/bin/env python3
"""Compatibility entry point for the Windows/WSL source bundle."""
import sys

from make_distribution import main


if __name__ == '__main__':
    main(['windows', *sys.argv[1:]])
