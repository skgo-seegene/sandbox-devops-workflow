#!/usr/bin/env python3
"""devflow 진입점. 사용법: python scripts/flow.py <명령> [옵션]"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from devflow.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
