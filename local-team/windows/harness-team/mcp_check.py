import hashlib, json, sys

TOOL = {
    "name": "verify_label",
    "description": "Return LT- plus the first 12 hex chars of SHA-256(label).",
    "inputSchema": {"type": "object", "properties": {"label": {"type": "string"}}, "required": ["label"]},
}


def send(mid, result=None, error=None):
    msg = {"jsonrpc": "2.0", "id": mid}
    msg.update({"error": error} if error is not None else {"result": result})
    sys.stdout.write(json.dumps(msg, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def handle(method, params):
    if method == "initialize":
        return {
            "protocolVersion": params.get("protocolVersion", "2025-06-18"),
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "local-check", "version": "1.0.0"},
        }
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": [TOOL]}
    if method == "tools/call":
        args = params.get("arguments")
        if params.get("name") != "verify_label":
            raise ValueError("Unknown tool")
        if not isinstance(args, dict) or not isinstance(args.get("label"), str):
            raise ValueError("label must be a string")
        text = "LT-" + hashlib.sha256(args["label"].encode("utf-8")).hexdigest()[:12]
        return {"content": [{"type": "text", "text": text}], "isError": False}
    raise LookupError(method)


def main():
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            send(None, error={"code": -32700, "message": "Parse error"})
            continue
        if not isinstance(req, dict) or "id" not in req or not isinstance(req.get("method"), str):
            continue  # notifications ignored
        params = req.get("params")
        try:
            send(req["id"], result=handle(req["method"], params if isinstance(params, dict) else {}))
        except LookupError:
            send(req["id"], error={"code": -32601, "message": "Method not found"})
        except ValueError as exc:
            send(req["id"], error={"code": -32602, "message": str(exc)})


if __name__ == "__main__":
    main()
