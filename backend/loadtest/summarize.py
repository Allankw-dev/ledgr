"""One line per step of a locustfile.py run: parents online, requests a second, typical and slow response times,
failures. Reads results/load-<label>_stats_history.csv (written by locust --csv).

    python loadtest/summarize.py C-starter-frankfurt        (STEP_SECONDS as in the run, default 120)
"""

import csv
import os
import sys
from pathlib import Path

RESULTS = Path(__file__).resolve().parent / "results"
STEP_SECONDS = int(os.environ.get("STEP_SECONDS", "120"))


def main(label: str) -> None:
    rows = [r for r in csv.DictReader((RESULTS / f"load-{label}_stats_history.csv").open()) if r["Name"] == "Aggregated"]
    start = int(rows[0]["Timestamp"])
    steps: dict[int, list[dict]] = {}
    for r in rows:
        steps.setdefault((int(r["Timestamp"]) - start) // STEP_SECONDS, []).append(r)
    print("| Parents online (end of step) | Requests/s | Typical (median) | Slowest 5% over | Failed |")
    print("|---:|---:|---:|---:|---:|")
    prev_total = prev_fail = 0
    for _step, group in sorted(steps.items()):
        last = group[-1]
        total, fails = int(last["Total Request Count"]), int(last["Total Failure Count"])
        done, failed = total - prev_total, fails - prev_fail
        seconds = max(1, int(last["Timestamp"]) - int(group[0]["Timestamp"]))
        # Locust's percentiles here cover the last few seconds of the step: how it felt by the end of it.
        share = f"{failed / done:.1%}" if done else "-"
        print(f"| {int(last['User Count']) - 3} | {done / seconds:.1f} | {last['50%']} ms | {last['95%']} ms "
              f"| {failed} of {done} ({share}) |")
        prev_total, prev_fail = total, fails


if __name__ == "__main__":
    main(sys.argv[1])
