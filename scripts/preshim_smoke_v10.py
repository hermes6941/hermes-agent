#!/usr/bin/env python3
"""PRESHIM smoke test — run via background terminal process."""
import sys, time, json, os

sys.path.insert(0, "/home/hermes/.hermes/hermes-agent")
from hermes_cli.env_loader import load_hermes_dotenv
load_hermes_dotenv(hermes_home="/home/hermes/.hermes")

from agent.transports.codex_app_server import CodexAppServerClient

os.chdir("/home/hermes/.hermes/hermes-agent")
client = CodexAppServerClient(codex_bin="codex", extra_args=None)
start = time.time()

try:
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

    deadline = time.time() + 600
    notif_count = 0
    while time.time() < deadline:
        notif = client.take_notification(timeout=30.0)
        if notif is None:
            continue
        notif_count += 1
        method = notif.get("method", "")
        if method == "turn/completed":
            elapsed = time.time() - start
            print(f"TURN_COMPLETED:OK:{elapsed:.0f}s")
            params = notif.get("params", {})
            msg = params.get("message", {})
            if isinstance(msg, dict):
                blocks = msg.get("content", [])
                texts = [b.get("text", "") for b in blocks if isinstance(b, dict) and b.get("type") == "output_text"]
                print(f"RESPONSE:{json.dumps(''.join(texts)[:3000])}")
            break
        if notif_count <= 5:
            print(f"NOTIF:{method}:{time.time()-start:.0f}s")

    total = time.time() - start
    print(f"DONE:{total:.0f}s:{notif_count}:{tid}")

except Exception as e:
    print(f"ERROR:{type(e).__name__}:{str(e)[:300]}:{time.time()-start:.0f}s")
finally:
    client.close()
    print(f"CLOSED:{time.time()-start:.0f}s")
