"""Minimal hand-written ACP stdio peer, independent of the ACP SDK."""
import json
import sys


def send(message):
    print(json.dumps(message), flush=True)


authenticated = False
for line in sys.stdin:
    request = json.loads(line)
    method = request.get("method")
    params = request.get("params", {})
    if method == "initialize":
        if "malformed" in sys.argv:
            print("{not-json", flush=True)
            continue
        version = 999 if "mismatch" in sys.argv else 1
        result = {"protocolVersion": version, "agentCapabilities": {"loadSession": "auth" in sys.argv}}
    elif method == "authenticate" and params.get("methodId") == "synthetic":
        authenticated = True
        result = {}
    elif method == "session/new":
        if "auth" in sys.argv and not authenticated:
            send({"jsonrpc": "2.0", "id": request["id"], "error": {"code": -32000, "message": "Authentication required"}})
            continue
        result = {"sessionId": "wire-session"}
    elif method == "session/load" and "auth" in sys.argv and authenticated and params.get("sessionId") == "wire-session":
        result = {}
    elif method == "session/prompt":
        send({"jsonrpc": "2.0", "method": "session/update", "params": {
            "sessionId": params["sessionId"],
            "update": {"sessionUpdate": "agent_message_chunk", "content": params["prompt"][0]},
        }})
        result = {"stopReason": "end_turn"}
    elif "id" in request:
        send({"jsonrpc": "2.0", "id": request["id"], "error": {"code": -32601, "message": "Method not found"}})
        continue
    else:
        continue
    send({"jsonrpc": "2.0", "id": request["id"], "result": result})
