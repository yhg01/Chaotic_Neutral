"""Check a single exported receipt, offline."""

import argparse
import json
from pathlib import Path

from agentrpg.ack_receipt import check_acknowledgement


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", choices=("clock", "bold-example"))
    parser.add_argument("file", type=Path)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--owner-id", required=True)
    parser.add_argument("--message-id", required=True)
    args = parser.parse_args()
    try:
        report = check_acknowledgement(
            args.source,
            json.loads(args.file.read_text()),
            run_id=args.run_id,
            owner_id=args.owner_id,
            message_id=args.message_id,
        )
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps(report, indent=2))
    return {"observed": 0, "mismatch": 1, "unobservable": 2}[report["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
