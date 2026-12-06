"""Replay a complete-domain threshold equivalence check on an ASCII AIG."""

import argparse
import json
from pathlib import Path

from explore import compare


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("aag", type=Path)
    parser.add_argument("--order", choices=("natural", "edges"), default="natural")
    args = parser.parse_args()
    try:
        result = compare(args.aag, args.order)
    except (OSError, ValueError, MemoryError, RecursionError) as exc:
        result = {"valid": False, "status": "unverified", "reason": str(exc)}
    print(json.dumps(result, indent=2))
    return 0 if result["valid"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
