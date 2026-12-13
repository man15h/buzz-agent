#!/usr/bin/env python3
"""Replay buzz-acp's request shapes against a claude-agent-acp build.

Sends what buzz-acp sends on a turn: initialize, session/new, the model
switch if the model is offered, the permission mode (bypassPermissions,
buzz-acp's default), and one session/prompt. Exits 0 only when the mode is
applied and the prompt ends with stopReason end_turn. Run it as a non-root
user: as root the adapter does not offer bypassPermissions.

    acp-replay.py <adapter dist/index.js> [--model M] [--protocol-version N]

The adapter's stderr goes to /tmp/acp-replay.stderr.
"""
import argparse, json, subprocess, sys, threading

ap = argparse.ArgumentParser()
ap.add_argument("entry")
ap.add_argument("--model", default="default")
ap.add_argument("--protocol-version", type=int, default=1)
args = ap.parse_args()

proc = subprocess.Popen(["node", args.entry], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                        stderr=open("/tmp/acp-replay.stderr", "w"), cwd="/tmp", text=True)
next_id = 0


def short(obj, n=400):
    s = json.dumps(obj)
    return s if len(s) <= n else s[:n] + f"…(+{len(s) - n})"


def send(method, params):
    global next_id
    msg = {"jsonrpc": "2.0", "id": next_id, "method": method, "params": params}
    next_id += 1
    print("→", short(msg))
    proc.stdin.write(json.dumps(msg) + "\n")
    proc.stdin.flush()
    return msg["id"]


def wait(req_id, timeout=240):
    # Blocking readline; the timer kills the adapter, which ends the read with EOF.
    timed_out = threading.Event()
    timer = threading.Timer(timeout, lambda: (timed_out.set(), proc.kill()))
    timer.start()
    updates = 0
    try:
        while True:
            line = proc.stdout.readline()
            if not line:
                sys.exit("FAIL: request %d timed out" % req_id if timed_out.is_set()
                         else "FAIL: adapter closed stdout")
            msg = json.loads(line)
            if msg.get("id") == req_id and "method" not in msg:
                if updates:
                    print(f"  ({updates} session/update notifications)")
                print("←", short(msg, 600))
                if "error" in msg:
                    sys.exit("FAIL: request %d returned an error" % req_id)
                return msg["result"]
            if "method" in msg and "id" in msg:
                # Agent→client request (permissions, fs): refuse, the test needs none.
                print("← request", short(msg, 200))
                proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": msg["id"],
                                             "error": {"code": -32601, "message": "not supported"}}) + "\n")
                proc.stdin.flush()
            elif msg.get("method") == "session/update":
                updates += 1
                update = msg["params"]["update"]
                if update.get("sessionUpdate") == "agent_message_chunk":
                    print("  chunk:", short(update.get("content"), 200))
            else:
                print("← notification", short(msg, 200))
    finally:
        timer.cancel()


caps = {"auth": {"terminal": True},
        "_meta": {"goose": {"customNotifications": True}, "terminal-auth": True}}
wait(send("initialize", {"protocolVersion": args.protocol_version, "clientCapabilities": caps,
                         "clientInfo": {"name": "buzz-acp", "version": "replay"}}))
res = wait(send("session/new", {"cwd": "/tmp", "mcpServers": [], "_meta": {
    "systemPrompt": {"append": "You are a replay test."}, "sessionTitle": "replay",
    "claudeCode": {"options": {"extraArgs": {"thinking-display": "summarized"}}}}}))
sid = res["sessionId"]
for opt in res.get("configOptions") or []:
    if opt.get("category") == "model" and any(o.get("value") == args.model for o in opt.get("options") or []):
        wait(send("session/set_config_option", {"sessionId": sid,
                  "configId": opt.get("configId") or opt.get("id"), "value": args.model}))
        break
else:
    print(f"model switch: {args.model!r} not offered, adapter default kept")
modes = res.get("modes") or {}
mode_ids = [m.get("id") for m in modes.get("availableModes") or []]
print(f"modes: current {modes.get('currentModeId')!r}, available {mode_ids}")
if "bypassPermissions" not in mode_ids:
    sys.exit("FAIL: bypassPermissions not offered, buzz-acp would leave the session in "
             f"{modes.get('currentModeId')!r} (running as root?)")
res = wait(send("session/set_config_option", {"sessionId": sid, "configId": "mode", "value": "bypassPermissions"}))
mode_now = next((o.get("currentValue") for o in res.get("configOptions") or [] if o.get("id") == "mode"), None)
print(f"mode after set: {mode_now!r}")
if mode_now != "bypassPermissions":
    sys.exit("FAIL: mode not applied")
res = wait(send("session/prompt", {"sessionId": sid,
                                   "prompt": [{"type": "text", "text": "Reply with exactly the word: pong"}]}))
proc.terminate()
if res.get("stopReason") != "end_turn":
    sys.exit(f"FAIL: stopReason {res.get('stopReason')!r}")
print("PASS: stopReason end_turn")
