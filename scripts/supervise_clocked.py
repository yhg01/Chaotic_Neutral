"""Keep one clocked run going through crashes and outages. Makes no model calls itself.

It starts scripts/run_clocked.py, finds the saved manifest, and resumes after a failure or a
temporary pause, with a pause between tries. It stops when the run completes, when the budget
is used up, or after the retry limit. Run it outside the app session, under caffeinate.
"""

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def stamp() -> str:
    return datetime.now(UTC).strftime("%H:%M:%S")


def fresh_report(manifest: Path, attempt_id: str | None) -> dict:
    report = json.loads((manifest.parent / "report.json").read_text())
    run_id = json.loads(manifest.read_text())["run_id"]
    if (
        not run_id
        or report["run_id"] != run_id
        or not attempt_id
        or report["attempt_id"] != attempt_id
    ):
        raise ValueError("The report does not belong to this run and attempt.")
    if not isinstance(report.get("status"), str) or not isinstance(
        report.get("result") or {}, dict
    ):
        raise ValueError("The report has no valid clock state.")
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--name", required=True)
    parser.add_argument("--retries", type=int, default=40)
    parser.add_argument("--delay", type=float, default=120.0)
    args, passed = parser.parse_known_args()
    folder = ROOT / ".local/overnight"
    folder.mkdir(parents=True, exist_ok=True)
    log = folder / f"{args.name}.log"
    state = folder / f"{args.name}.json"
    manifest = json.loads(state.read_text()).get("resume") if state.exists() else None
    env = {**os.environ, "PYTHONUNBUFFERED": "1"}
    for attempt in range(args.retries + 1):
        attempt_id = None
        command = [sys.executable, "scripts/run_clocked.py"]
        command += ["--resume", manifest] if manifest else passed
        with log.open("a") as out:
            out.write(f"\n=== {stamp()} attempt {attempt}: {' '.join(command[1:4])}\n")
            out.flush()
            process = subprocess.Popen(
                command,
                cwd=ROOT,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
            )
            for line in process.stdout:
                out.write(line)
                out.flush()
                if line.startswith("Attempt: "):
                    attempt_id = line.removeprefix("Attempt: ").strip()
                if line.startswith("Resume: ") and not manifest:
                    manifest = line.split(" ", 1)[1].strip()
                    state.write_text(json.dumps({"resume": manifest}))
            code = process.wait()
        with log.open("a") as out:
            if manifest is None:
                out.write("=== no manifest was saved, so there is nothing to resume\n")
                return 1
            try:
                saved = fresh_report(Path(manifest), attempt_id)
            except FileNotFoundError:
                out.write(f"=== exit {code}; report or manifest missing\n")
                if code == 0:
                    return 1
            except (KeyError, OSError, TypeError, ValueError):
                out.write(f"=== exit {code}; stale, unreadable or mismatched attempt report\n")
                return 1
            else:
                status = saved["status"]
                reason = (saved.get("result") or {}).get("reason")
                out.write(f"=== {stamp()} exit {code}, status {status}, reason {reason}\n")
                if saved.get("environment_healthy") is not True or status in {
                    "invalid",
                    "incomplete",
                }:
                    return 1
                if status == "completed":
                    return 0 if code == 0 else 1
                if status == "paused":
                    if reason == "budget":
                        return 0 if code == 3 else 1
                    if reason in {"advance_limit", "operator_pause"}:
                        return 0 if code == 0 else 1
        if attempt < args.retries:
            time.sleep(args.delay)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
