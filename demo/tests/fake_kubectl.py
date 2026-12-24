#!/usr/bin/env python3
"""Stateful fake `kubectl` for the sandbox tests (no cluster needed).

State lives in the JSON file named by FAKE_KUBE_STATE. Every call is appended to
state["calls"]. The simulated HPA scales up by one replica per `get` while the
file named in state["load_flag"] exists, and down by one replica per `get` once
state["cooldown_polls"] idle polls have passed.
"""
import fcntl
import json
import os
import sys

path = os.environ["FAKE_KUBE_STATE"]
lock = open(path + ".lock", "a+")
fcntl.flock(lock, fcntl.LOCK_EX)
st = json.load(open(path))
args = sys.argv[1:]
st["calls"].append(args)


def save():
    tmp = path + ".tmp"
    json.dump(st, open(tmp, "w"))
    os.replace(tmp, path)


def out(text="", code=0):
    save()
    sys.stdout.write(text)
    sys.exit(code)


def err(msg, code=1):
    save()
    sys.stderr.write(msg + "\n")
    sys.exit(code)


h = st["hpa"]
if args[:2] == ["config", "current-context"]:
    out(st.get("context", "minikube") + "\n")

if args and args[0] == "get" and any(a.startswith("hpa/") for a in args):
    if st.get("fail_get"):
        err("The connection to the server was refused")
    flag = st.get("load_flag") and os.path.exists(st["load_flag"])
    if flag:
        st["idle"] = 0
        h["desired"] = min(h["max"], h["desired"] + 1)
    else:
        st["idle"] = st.get("idle", 0) + 1
        if st["idle"] >= st.get("cooldown_polls", 3) and not st.get("stuck"):
            h["desired"] = max(h["min"], h["desired"] - 1)
    h["desired"] = min(h["desired"], h["max"])
    # current and ready lag desired by one poll, like a real rollout of new pods
    prev_current = h["current"]
    h["current"] = st.get("prev_desired", h["desired"])
    st["prev_desired"] = h["desired"]
    st["ready"] = min(prev_current, h["current"]) if h["current"] > prev_current else h["current"]
    hpa = {
        "kind": "HorizontalPodAutoscaler",
        "spec": {"minReplicas": h["min"], "maxReplicas": h["max"], "metrics": [
            {"type": "Resource", "resource": {"name": "cpu", "target": {"type": "Utilization", "averageUtilization": h["target"]}}}]},
        "status": {"desiredReplicas": h["desired"], "currentReplicas": h["current"], "currentMetrics": [
            {"type": "Resource", "resource": {"name": "cpu", "current": {"averageUtilization": 80 if flag else 2}}}]},
    }
    dep = {"kind": "Deployment", "spec": {"replicas": h["current"]},
           "status": {"readyReplicas": st["ready"], "availableReplicas": st["ready"]}}
    out(json.dumps({"kind": "List", "items": [hpa, dep]}))

if args and args[0] == "patch" and args[1].startswith("hpa/"):
    if st.get("fail_patch"):
        err("patch refused")
    ops = json.loads(args[args.index("-p") + 1])
    for op in ops:
        if op["op"] == "replace" and op["path"] == "/spec/minReplicas":
            h["min"] = op["value"]
        elif op["op"] == "replace" and op["path"] == "/spec/maxReplicas":
            h["max"] = op["value"]
        elif op["op"] == "replace" and op["path"].endswith("averageUtilization"):
            h["target"] = op["value"]
    out("horizontalpodautoscaler.autoscaling/netscope-web-hpa patched\n")

err("fake kubectl: unsupported command: " + " ".join(args), 2)
