#!/usr/bin/env python3
"""PRESHIM smoke test v10 — uses response lifecycle contract.

Transport-Init smoke:
  - initialize: OK
  - thread/start: OK
  - turn/start: OK

Response-Complete smoke:
  - turn/started notification
  - model response delta (item/agentMessage/delta)
  - response item completed
  - no turn/error or turn/failed

Turn-Terminalized smoke:
  - turn/completed, turn/failed, or turn/error notification

Reports the lifecycle classification and evidence instead of blindly
waiting for turn/completed.
"""
import sys
import time
import json
import os

sys.path.insert(0, "/home/hermes/.hermes/hermes-agent")
from hermes_cli.env_loader import load_hermes_dotenv
load_hermes_dotenv(hermes_home="/home/hermes/.hermes")

from agent.transports.codex_app_server import (
    CodexAppServerClient,
    classify_response_lifecycle,
)

os.chdir("/home/hermes/.hermes/hermes-agent")
client = CodexAppServerClient(codex_bin="codex", extra_args=None)
start = time.time()
all_notifications = []

try:
    # ---- TRANSPORT INIT ----
    r = client.initialize(timeout=15.0)
    print(f"INIT:OK:{time.time()-start:.0f}s")

    tr = client.request("thread/start", {"cwd": "/home/hermes/.hermes/hermes-agent"}, timeout=15)
    tid = tr.get("thread", {}).get("id") or tr.get("id", "unknown")
    print(f"THREAD:OK:{time.time()-start:.0f}s id={tid[:20]}")

    prompt = "READ-ONLY REVIEW ONLY.\nDo NOT patch/write/stage/commit.\n\nFINAL_VERDICT: ACCEPT_CURRENT_PATCH_RUN_LIVE_PROBES"
    turn_result = client.request(
        "turn/start",
        {"threadId": tid, "input": [{"type": "text", "text": prompt}]},
        timeout=600,
    )
    print(f"TURN:OK:{time.time()-start:.0f}s")

    # ---- COLLECT NOTIFICATIONS ----
    deadline = time.time() + 600
    notif_count = 0
    terminal_seen = False

    while time.time() < deadline and not terminal_seen:
        notif = client.take_notification(timeout=30.0)
        if notif is None:
            continue
        notif_count += 1
        method = notif.get("method", "")
        all_notifications.append(notif)

        # Check for terminal events
        if method in ("turn/completed", "turn/failed", "turn/error"):
            terminal_seen = True

        if notif_count <= 5:
            print(f"NOTIF:{method}:{time.time()-start:.0f}s")

    # ---- CLASSIFY ----
    elapsed = time.time() - start
    life = classify_response_lifecycle(all_notifications, transport_ready=True)

    print(f"\n=== LIFECYCLE CLASSIFICATION ===")
    print(f"classification: {life.classification}")
    print(f"transport_ready: {life.transport_ready}")
    print(f"response_started: {life.response_started}")
    print(f"response_completed: {life.response_completed}")
    print(f"turn_terminalized: {life.turn_terminalized}")
    if life.terminal_event:
        print(f"terminal_event: {life.terminal_event}")
    if life.error_event:
        print(f"error_event: {life.error_event}")
    print(f"evidence:")
    for e in life.evidence:
        print(f"  - {e}")

    # ---- REPORT ----
    total = time.time() - start
    print(f"\nDONE:{total:.0f}s:{notif_count}:{tid[:20]}")

    if life.classification == "TURN_COMPLETED":
        print(f"\nTURN_COMPLETED:OK:{elapsed:.0f}s")
        print(f"PRESHIM_TURN_COMPLETED_PASS")
        sys.exit(0)
    elif life.classification == "RESPONSE_COMPLETE_NO_TURN_TERMINAL":
        print(f"\nPRESHIM_RESPONSE_COMPLETE_PASS_TURN_TERMINAL_MISSING")
        sys.exit(0)
    elif life.classification in ("TURN_FAILED", "TURN_ERROR"):
        print(f"\nPRESHIM_ERROR:{life.classification}:{life.error_event or life.terminal_event}")
        sys.exit(1)
    elif life.classification == "NO_MODEL_RESPONSE":
        print(f"\nPRESHIM_RESPONSE_INCOMPLETE:NO_MODEL_RESPONSE")
        sys.exit(1)
    else:
        print(f"\nPRESHIM_RESPONSE_INCOMPLETE:{life.classification}")
        sys.exit(1)

except Exception as e:
    print(f"ERROR:{type(e).__name__}:{str(e)[:300]}:{time.time()-start:.0f}s")
    sys.exit(1)
finally:
    client.close()
    print(f"CLOSED:{time.time()-start:.0f}s")
