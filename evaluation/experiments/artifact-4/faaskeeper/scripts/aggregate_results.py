#!/usr/bin/env python3
"""
Merge every run under logs/ into one CSV.

A run directory is anything containing a summary.json. analysis.json and concurrency.json
are folded in when present, so a row carries both the numbers and the verdicts that say
whether those numbers are trustworthy — a run whose FIFO or pull-gate check failed stays in
the output, flagged, rather than being silently dropped or silently averaged in.
"""

import argparse
import csv
import glob
import json
import os
import sys

FIELDS = [
    "run_dir",
    "variant",
    "function",
    "pull_mode",
    "instances",
    "payload_size",
    "rate_offered",
    "profile",
    "arrivals",
    "amplitude",
    "period",
    "sessions",
    "push_batch_size",
    "push_batch_timeout_ms",
    "requests_planned",
    "requests_completed",
    "requests_success",
    "requests_failed",
    "throughput_rps",
    "latency_p50_ms",
    "latency_p90_ms",
    "latency_p95_ms",
    "latency_p99_ms",
    "latency_mean_ms",
    "window_s",
    "fifo_verdict",
    "fifo_violations",
    "concurrency_verdict",
    "max_concurrent",
    "run_start_ts",
]


def _load(path: str):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _config_int(run_dir: str, key: str):
    """Read an integer from the rendered Magnet config; summary.json does not carry it."""
    prefix = key + ":"
    for name in sorted(glob.glob(os.path.join(run_dir, "magnet-*.yaml"))):
        try:
            with open(name) as f:
                for line in f:
                    if line.startswith(prefix):
                        return int(line.split(":", 1)[1])
        except (OSError, ValueError):
            return None
    return None


def collect_runs(logs_dir: str) -> list:
    rows = []
    for entry in sorted(os.listdir(logs_dir)):
        run_dir = os.path.join(logs_dir, entry)
        summary = _load(os.path.join(run_dir, "summary.json"))
        if summary is None:
            continue

        analysis = _load(os.path.join(run_dir, "analysis.json")) or {}
        concurrency = _load(os.path.join(run_dir, "concurrency.json")) or {}
        latency = analysis.get("latency_ms", {})

        rows.append(
            {
                "run_dir": entry,
                "variant": summary.get("variant"),
                "function": summary.get("function"),
                "pull_mode": summary.get("pull_mode"),
                "instances": summary.get("instances"),
                "payload_size": summary.get("payload_size"),
                "rate_offered": summary.get("rate_offered"),
                "profile": summary.get("profile", "constant"),
                "arrivals": summary.get("arrivals", "deterministic"),
                "amplitude": summary.get("amplitude"),
                "period": summary.get("period"),
                "sessions": summary.get("sessions"),
                "push_batch_size": _config_int(run_dir, "push_batch_size"),
                "push_batch_timeout_ms": _config_int(run_dir, "push_batch_timeout_ms"),
                "requests_planned": summary.get("requests_planned"),
                "requests_completed": summary.get("requests_completed"),
                "requests_success": summary.get("requests_success"),
                "requests_failed": summary.get("requests_failed"),
                "throughput_rps": summary.get("throughput_rps"),
                "latency_p50_ms": latency.get("p50"),
                "latency_p90_ms": latency.get("p90"),
                "latency_p95_ms": latency.get("p95"),
                "latency_p99_ms": latency.get("p99"),
                "latency_mean_ms": latency.get("mean"),
                "window_s": summary.get("window_s"),
                "fifo_verdict": analysis.get("fifo_verdict"),
                "fifo_violations": len(analysis.get("violations", []))
                if "violations" in analysis
                else None,
                "concurrency_verdict": concurrency.get("concurrency_verdict"),
                "max_concurrent": concurrency.get("max_concurrent"),
                "run_start_ts": summary.get("run_start_ts"),
            }
        )

    rows.sort(
        key=lambda r: (
            r["function"] or "",
            r["pull_mode"] or "",
            r["rate_offered"] or 0,
            r["run_start_ts"] or 0,
        )
    )
    return rows


def main(argv=None) -> int:
    exp_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    parser = argparse.ArgumentParser(description="Aggregate all runs into one CSV")
    parser.add_argument("--logs-dir", default=os.path.join(exp_dir, "logs"))
    parser.add_argument("--out", default=None)
    args = parser.parse_args(argv)

    if not os.path.isdir(args.logs_dir):
        args.logs_dir = os.path.join(exp_dir, args.logs_dir)
    if not os.path.isdir(args.logs_dir):
        print(f"no logs directory at {args.logs_dir}", file=sys.stderr)
        return 1

    rows = collect_runs(args.logs_dir)
    if not rows:
        print(f"no runs with a summary.json under {args.logs_dir}", file=sys.stderr)
        return 1

    profiles = {}
    for row in rows:
        profiles[row["profile"]] = profiles.get(row["profile"], 0) + 1
    if len(profiles) > 1:
        detail = ", ".join(f"{n} {p}" for p, n in sorted(profiles.items()))
        print(f"WARNING: {args.logs_dir} mixes load profiles ({detail}). Rows are not "
              f"comparable across profiles.", file=sys.stderr)

    out_path = args.out or os.path.join(args.logs_dir, "aggregate.csv")
    with open(out_path, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(rows)

    suspect = [
        r
        for r in rows
        if r["fifo_verdict"] not in (None, "PASS")
        or r["concurrency_verdict"] not in (None, "PASS")
        or (r["requests_failed"] or 0) > 0
    ]

    print(f"aggregated {len(rows)} run(s) -> {out_path}")
    if suspect:
        print(f"{len(suspect)} run(s) carry a failed check or failed requests:")
        for r in suspect:
            print(
                f"  {r['run_dir']}: fifo={r['fifo_verdict']} "
                f"concurrency={r['concurrency_verdict']} "
                f"failed_requests={r['requests_failed']}"
            )
    return 0


if __name__ == "__main__":
    sys.exit(main())
