#!/usr/bin/env python3
"""NetScope autoscaling Demo Control Panel.

Serves a small browser UI on http://127.0.0.1:8765 that configures and runs the
Locust load test, applies the selected HPA limits, watches the HPA scale up and
back down, and restores the original HPA settings.

Normally started by ../demo.sh. It can also run on its own:

    python3 demo/control_panel.py --app-url http://$(minikube ip):<nodeport>
    python3 demo/control_panel.py --recover      # restore HPA settings left by a killed demo
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from netscope_demo.kube import Kubectl, KubectlError  # noqa: E402
from netscope_demo.runner import DemoRunner  # noqa: E402
from netscope_demo.server import PanelServer  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_PORT = 8765
GRAFANA_URL = (
    "http://localhost:3000/d/netscope-autoscaling/netscope-kubernetes-autoscaling"
    "?from=now-30m&to=now&timezone=browser&refresh=5s"
)


def find_locust(explicit: str | None) -> str | None:
    candidates = [explicit, os.environ.get("NETSCOPE_LOCUST"), str(ROOT / ".venv-locust/bin/locust")]
    for c in candidates:
        if c and os.access(c, os.X_OK):
            return c
    from shutil import which

    return which("locust")


def print_results(results: dict) -> None:
    s = results["settings"]
    rows = [
        ("Configuration", f"{s['users']} users, {s['spawn_rate']}/s, {s['duration']} s, "
                           f"pods {s['min_replicas']}-{s['max_replicas']}, CPU target {s['cpu_target']}%"),
        ("Load duration", f"{results['load_duration_s']} s"
                          + ("  (stopped early)" if results["stopped_early"] else "")),
        ("Total requests", f"{results['total_requests']}"),
        ("Failed requests", f"{results['failed_requests']} ({results['failure_rate_pct']}%)"),
        ("Requests per second", f"average {results['average_rps']}, peak {results['peak_rps']}"),
        ("Peak replicas", f"{results['peak_replicas']}"),
        ("First scale-up", "not observed" if results["first_scale_up_s"] is None
                           else f"{results['first_scale_up_s']} s after load started"),
        ("Scale-down", "n/a" if results["scale_down_s"] is None
                       else f"back to {s['min_replicas']} pod(s) {results['scale_down_s']} s after load stopped"),
        ("Original HPA settings", "restored" if results["hpa_restored"] else "NOT restored"),
    ]
    print("\n==========================================")
    print("          DEMO RESULTS")
    print("==========================================")
    for k, v in rows:
        print(f"  {k:<24}{v}")
    print()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--app-url", help="NetScope URL that Locust loads, e.g. http://192.168.49.2:30080")
    ap.add_argument("--port", type=int, default=int(os.environ.get("NETSCOPE_DEMO_PORT", DEFAULT_PORT)))
    ap.add_argument("--runtime-dir", default=os.environ.get("NETSCOPE_DEMO_RUNTIME", str(ROOT / ".demo-runtime")))
    ap.add_argument("--locust", help="Path to the locust executable")
    ap.add_argument("--locustfile", default=str(ROOT / "load-testing" / "locustfile.py"))
    ap.add_argument("--poll-interval", type=float, default=2.0)
    ap.add_argument("--exit-grace", type=float,
                    default=float(os.environ.get("NETSCOPE_DEMO_EXIT_GRACE", 300)),
                    help="Seconds to keep the panel open after a completed run (0 = never exit)")
    ap.add_argument("--recover", action="store_true",
                    help="Restore HPA settings left by an interrupted demo, then exit")
    ap.add_argument("--netscope-url", help="Link shown in the panel (defaults to --app-url)")
    args = ap.parse_args(argv)

    kube = Kubectl()
    if not kube.available():
        print("ERROR: kubectl not found on PATH.", file=sys.stderr)
        return 1

    if args.recover:
        runner = DemoRunner(kube, args.app_url or "http://127.0.0.1", args.runtime_dir, "locust", args.locustfile)
        try:
            kube.require_context()
            runner.recover()
        except KubectlError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 1
        return 0

    if not args.app_url:
        ap.error("--app-url is required")
    locust = find_locust(args.locust)
    if not locust:
        print("ERROR: Locust not found. Create .venv-locust (see README) or set NETSCOPE_LOCUST.", file=sys.stderr)
        return 1
    if not Path(args.locustfile).is_file():
        print(f"ERROR: Locust file not found: {args.locustfile}", file=sys.stderr)
        return 1

    runner = DemoRunner(
        kube, args.app_url, args.runtime_dir, locust, args.locustfile,
        poll_interval=args.poll_interval, exit_grace=args.exit_grace,
    )
    try:
        server = PanelServer(args.port, runner, {"grafana": GRAFANA_URL, "netscope": args.netscope_url or args.app_url})
    except OSError as exc:
        print(f"ERROR: cannot listen on 127.0.0.1:{args.port}: {exc}. Is another demo running?", file=sys.stderr)
        return 1

    stop = threading.Event()
    received: list[int] = []

    def on_signal(signum, _frame):
        received.append(signum)
        stop.set()

    signal.signal(signal.SIGINT, on_signal)
    signal.signal(signal.SIGTERM, on_signal)

    try:
        runner.recover()
    except Exception as exc:  # noqa: BLE001
        print(f"[panel] WARNING: could not check for leftover HPA settings: {exc}", flush=True)

    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.2}, daemon=True).start()
    print(f"[panel] Demo Control Panel: http://127.0.0.1:{args.port}  (Ctrl+C to stop)", flush=True)

    code = 0
    printed = None
    try:
        while not stop.is_set():
            if runner.status == "Completed" and runner.results is not printed:
                printed = runner.results
                print_results(printed)
            if runner.should_exit():
                break
            time.sleep(0.25)
    finally:
        if received:
            print("\n[panel] Stopping: ending the load test and restoring HPA settings...", flush=True)
        runner.shutdown()
        server.shutdown()
        server.server_close()

    if received:
        code = 128 + received[0]
    elif runner.results is not None and runner.status == "Completed" and runner.results is not printed:
        print_results(runner.results)
    return code


if __name__ == "__main__":
    sys.exit(main())
