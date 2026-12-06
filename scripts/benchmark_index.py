"""Time the local reconciliation and pinned replay CLIs from the repository root."""

import argparse
import hashlib
import json
import statistics
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path


def timed_command(archive, command, *args):
    argv = [sys.executable, "-m", "trading", "--archive", str(archive), command, *args]
    start = time.perf_counter_ns()
    process = subprocess.run(argv, capture_output=True)
    elapsed_ms = (time.perf_counter_ns() - start) / 1_000_000
    if process.returncode:
        raise ValueError(f"{command} exited with code {process.returncode}")
    result = json.loads(process.stdout)
    if result["decision"] != "NO TRADE" or result["entries_enabled"] is not False:
        raise ValueError(f"{command} returned an unexpected trading state")
    canonical = json.dumps(result, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    return result, hashlib.sha256(canonical).hexdigest(), elapsed_ms


def summarize_times(samples):
    first, *repeated = samples
    return dict(first_ms=round(first, 3), repeated_ms=[round(v, 3) for v in repeated],
                repeated_median_ms=round(statistics.median(repeated), 3))


def benchmark_timeline(archive, replay_ids, expected_events_hash, as_of, repeats):
    samples = []
    output_hash = None
    for _ in range(repeats + 1):
        result, checksum, elapsed = timed_command(archive, "replay-catalog-sessions", *replay_ids, "--as-of", as_of)
        events = json.dumps(result["events"], sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
        if (hashlib.sha256(events).hexdigest() != expected_events_hash or result["events_sha256"] != expected_events_hash
                or result["event_count"] != len(result["events"])
                or sorted(s["replay_id"] for s in result["sessions"]) != sorted(replay_ids)):
            raise ValueError("Timeline disagrees with the supplied evidence")
        if output_hash is not None and output_hash != checksum:
            raise ValueError("Timeline output changed between samples")
        output_hash = checksum
        samples.append(elapsed)
    return dict(replay_ids=replay_ids, as_of_utc=result["as_of_utc"], event_count=len(result["events"]),
                events_sha256=expected_events_hash, output_sha256=output_hash, **summarize_times(samples))


def benchmark(archive, replay_id, expected_events_hash, repeats):
    commands = ("reconcile-index-archive", "verify-catalog-replay")
    samples = {command: [] for command in commands}
    digests = {}
    started = datetime.now(timezone.utc)
    for _ in range(repeats + 1):
        for command in commands:
            args = (replay_id,) if command == "verify-catalog-replay" else ()
            result, digest, elapsed = timed_command(archive, command, *args)
            if command == "reconcile-index-archive":
                if not result["catalog_matches_archive"]:
                    raise ValueError("Archive reconciliation failed")
                matched = result["matched"]
            else:
                if result["replay_id"] != replay_id or result["events_sha256"] != expected_events_hash:
                    raise ValueError("Replay disagrees with the supplied evidence")
                if not all(c["capture_id"] in matched for c in result["captures"].values()):
                    raise ValueError("Replay uses a capture outside the reconciled archive")
                event_count = result["event_count"]
            if digests.setdefault(command, digest) != digest:
                raise ValueError(f"{command} output changed between samples")
            samples[command].append(elapsed)

    # Measure the verified receipt files after all timed commands have finished.
    sizes = []
    for capture_id in matched:
        for name in ("manifest.json", "request.json", "response.bin", "candles.parquet"):
            sizes.append((archive / capture_id / name).stat().st_size)
    timings = {}
    for command, observations in samples.items():
        timings[command] = dict(**summarize_times(observations), output_sha256=digests[command])
    return dict(started_utc=started.isoformat(), registered_captures=len(matched),
                receipt_files=len(sizes), receipt_bytes=sum(sizes), replay_id=replay_id,
                event_count=event_count, events_sha256=expected_events_hash, timings=timings)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("replay_id")
    parser.add_argument("expected_events_sha256")
    parser.add_argument("--as-of", help="Time the full chronological replay through an inclusive ISO timestamp")
    parser.add_argument("--also-replay", action="append", default=[], help="Add a session to the timed chronological replay")
    parser.add_argument("--archive", type=Path, default=Path("var/history"))
    parser.add_argument("--repeats", type=int, default=5, help="Additional timed pairs after the initial pair")
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error("--repeats must be positive")
    if args.also_replay and not args.as_of:
        parser.error("--also-replay requires --as-of")
    try:
        if args.as_of:
            report = benchmark_timeline(args.archive, [args.replay_id, *args.also_replay], args.expected_events_sha256,
                                        args.as_of, args.repeats)
        else:
            report = benchmark(args.archive, args.replay_id, args.expected_events_sha256, args.repeats)
    except (OSError, ValueError) as error:
        sys.exit(str(error))
    print(json.dumps(report, indent=2))
