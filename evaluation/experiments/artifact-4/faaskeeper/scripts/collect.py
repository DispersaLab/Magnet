"""Post-run concurrency check from CloudWatch."""

import argparse
import datetime
import json
import os
import sys

import boto3

# CloudWatch publishes on a delay; query a window wider than the run on both sides.
WINDOW_MARGIN_S = 120


def concurrent_executions(
    function_name: str, start_ts: float, end_ts: float, region: str, period: int = 60
) -> dict:
    cloudwatch = boto3.client("cloudwatch", region_name=region)
    start = datetime.datetime.fromtimestamp(
        start_ts - WINDOW_MARGIN_S, datetime.timezone.utc
    )
    end = datetime.datetime.fromtimestamp(
        end_ts + WINDOW_MARGIN_S, datetime.timezone.utc
    )

    response = cloudwatch.get_metric_statistics(
        Namespace="AWS/Lambda",
        MetricName="ConcurrentExecutions",
        Dimensions=[{"Name": "FunctionName", "Value": function_name}],
        StartTime=start,
        EndTime=end,
        Period=period,
        Statistics=["Maximum"],
    )
    points = sorted(response["Datapoints"], key=lambda d: d["Timestamp"])
    maximum = max((p["Maximum"] for p in points), default=0.0)
    return {
        "function_name": function_name,
        "datapoints": len(points),
        "max_concurrent": maximum,
        "series": [
            {"timestamp": p["Timestamp"].isoformat(), "maximum": p["Maximum"]}
            for p in points
        ],
    }


def collect(
    function_names: list,
    start_ts: float,
    end_ts: float,
    region: str,
) -> dict:
    per_function = [
        concurrent_executions(name, start_ts, end_ts, region) for name in function_names
    ]
    missing = [f["function_name"] for f in per_function if f["datapoints"] == 0]
    over = [f["function_name"] for f in per_function if f["max_concurrent"] > 1]

    if missing:
        verdict = "UNKNOWN"
    elif over:
        verdict = "FAIL"
    else:
        verdict = "PASS"

    return {
        "region": region,
        "window": {"start_ts": start_ts, "end_ts": end_ts},
        "functions": per_function,
        "max_concurrent": max((f["max_concurrent"] for f in per_function), default=0.0),
        "functions_over_limit": over,
        "functions_without_datapoints": missing,
        "concurrency_verdict": verdict,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Post-run CloudWatch check: invocation concurrency"
    )
    parser.add_argument(
        "--summary",
        default=None,
        help="summary.json from the run; supplies the window and the run directory",
    )
    parser.add_argument("--function-name", action="append", default=[])
    parser.add_argument("--deployment-name", default="dev")
    parser.add_argument("--start-ts", type=float, default=None)
    parser.add_argument("--end-ts", type=float, default=None)
    parser.add_argument("--region", default="us-east-1")
    parser.add_argument("--out", default=None)
    args = parser.parse_args(argv)

    summary = None
    if args.summary:
        with open(args.summary) as f:
            summary = json.load(f)

    start_ts = args.start_ts if args.start_ts is not None else (summary or {}).get("run_start_ts")
    end_ts = args.end_ts if args.end_ts is not None else (summary or {}).get("run_end_ts")
    if start_ts is None or end_ts is None:
        parser.error("need --summary or both --start-ts and --end-ts")

    function_names = args.function_name
    if not function_names:
        if not summary:
            parser.error("need --function-name or --summary")
        function_names = [f"faaskeeper-{args.deployment_name}-{summary['function']}"]

    region = args.region
    if summary and summary.get("region"):
        region = summary["region"]

    result = collect(function_names, start_ts, end_ts, region)

    out_path = args.out
    if out_path is None:
        base = os.path.dirname(args.summary) if args.summary else "."
        out_path = os.path.join(base, "concurrency.json")
    with open(out_path, "w") as f:
        json.dump(result, f, indent=2)

    for f_result in result["functions"]:
        print(
            f"{f_result['function_name']}: max_concurrent="
            f"{f_result['max_concurrent']:g} ({f_result['datapoints']} datapoint(s))"
        )
    print(f"concurrency_verdict  {result['concurrency_verdict']}")
    if result["concurrency_verdict"] == "UNKNOWN":
        print(
            "  no datapoints yet -- CloudWatch lags a little; re-run in a minute",
            file=sys.stderr,
        )
    print(f"  {out_path}")
    return 0 if result["concurrency_verdict"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
