#!/usr/bin/env python3
"""Replay buzz-acp's request shapes against a claude-agent-acp build.

Sends what buzz-acp sends on a turn: initialize, session/new, the model
switch if the model is offered, and one session/prompt. Exits 0 only when
the prompt ends with stopReason end_turn.

    acp-replay.py <adapter dist/index.js> [--model M] [--protocol-version N]

The adapter's stderr goes to /tmp/acp-replay.stderr.
"""
import argparse, json, select, subprocess, sys, time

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
    end, updates = time.time() + timeout, 0
    while time.time() < end:
        if not select.select([proc.stdout], [], [], 1)[0]:
            continue
        line = proc.stdout.readline()
        if not line:
            sys.exit("adapter closed stdout")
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
    sys.exit("FAIL: request %d timed out" % req_id)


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
res = wait(send("session/prompt", {"sessionId": sid,
                                   "prompt": [{"type": "text", "text": "Reply with exactly the word: pong"}]}))
proc.terminate()
if res.get("stopReason") != "end_turn":
    sys.exit(f"FAIL: stopReason {res.get('stopReason')!r}")
print("PASS: stopReason end_turn")
