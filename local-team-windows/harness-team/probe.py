"""Reproducible gateway tests. Only synthetic inputs, never save prompts or headers."""

import http.client, json, sys, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from server import MODEL, gateway, problem


def request(path, obj=None):
    address, key = gateway()
    hdr = {
        "Authorization": "Bearer " + key,
        "Content-Type": "application/json",
        "Accept-Encoding": "identity",
    }
    if path == "messages":
        hdr.update({"x-api-key": key, "anthropic-version": "2023-06-01"})
    c = http.client.HTTPConnection(address, 80, timeout=120)
    stamp = time.monotonic()
    try:
        c.request("POST" if obj else "GET", "/v1/" + path, json.dumps(obj).encode() if obj else None, hdr)
        r = c.getresponse()
        kind = r.headers.get_content_type()
        raw = r.read()
        print(
            path,
            sorted(obj or {}),
            "stream=",
            (obj or {}).get("stream"),
            r.status,
            kind,
            round(time.monotonic() - stamp, 2),
            flush=True,
        )
        if r.status != 200:
            print("  ", problem(raw, key), flush=True)
            return None
        if kind == "text/event-stream":
            events = [
                json.loads(s[5:])
                for s in raw.splitlines()
                if s.startswith(b"data:") and s[5:].lstrip().startswith(b"{")
            ]
            print(
                "  ",
                sorted(set(x.get("type", "chunk") for x in events)),
                sorted(set((x.get("delta") or {}).get("type", "") for x in events)),
                sorted(set((x.get("message") or x).get("model", "") for x in events)),
                [
                    x.get("usage") or x.get("message", {}).get("usage")
                    for x in events
                    if x.get("usage") or x.get("message", {}).get("usage")
                ][-2:],
                [
                    (x.get("delta") or {}).get("stop_reason")
                    for x in events
                    if (x.get("delta") or {}).get("stop_reason")
                ],
            )
            return events
        v = json.loads(raw)
        if path == "models":
            print([z["id"] for z in v["data"]])
        else:
            print(
                "  ",
                v.get("model"),
                v.get("usage"),
                v.get("stop_reason"),
                [list(b) for b in v.get("content", [])],
                [(x.get("finish_reason"), list(x["message"])) for x in v.get("choices", [])],
            )
        return v
    finally:
        c.close()


def payload(content="Only reply OK.", stream=False):
    return dict(model=MODEL, max_tokens=512, messages=[dict(role="user", content=content)], stream=stream)


def tools_test(path):
    anth = path == "messages"
    schema = dict(type="object", properties={"x": {"type": "integer"}}, required=["x"])
    tool = dict(name="get_tag", description="Look up the assigned tag for a number")
    obj = payload("Call get_tag once with x=7 and then only return the tag from the tool.")
    obj.update(
        reasoning_effort="high",
        tools=[
            dict(**tool, input_schema=schema)
            if anth
            else dict(type="function", function=dict(**tool, parameters=schema))
        ],
    )
    v = request(path, obj)
    if not v:
        return False
    if anth:
        block = next((b for b in v["content"] if b["type"] == "tool_use"), None)
        if not block or block["name"] != "get_tag" or block["input"] != {"x": 7}:
            return False
        obj["messages"].extend(
            [
                dict(role="assistant", content=v["content"]),
                dict(
                    role="user",
                    content=[dict(type="tool_result", tool_use_id=block["id"], content="GREEN47")],
                ),
            ]
        )
    else:
        msg = v["choices"][0]["message"]
        block = (msg.get("tool_calls") or [None])[0]
        if (
            not block
            or block["function"]["name"] != "get_tag"
            or json.loads(block["function"]["arguments"]) != {"x": 7}
        ):
            return False
        obj["messages"].extend([msg, dict(role="tool", tool_call_id=block["id"], content="GREEN47")])
    r = request(path, obj)
    if not r:
        return False
    answer = (
        "".join(b.get("text", "") for b in r["content"]) if anth else r["choices"][0]["message"]["content"]
    )
    return "GREEN47" in answer


if __name__ == "__main__":
    phase = sys.argv[1] if len(sys.argv) > 1 else "basic"
    if phase in ("basic", "models"):
        v = request("models")
        if not v or MODEL not in [item["id"] for item in v.get("data", [])]:
            raise SystemExit(1)
    if phase == "basic":
        for path in ("chat/completions", "messages"):
            for stream in (False, True):
                request(path, payload(stream=stream))
    if phase == "tools":
        for path in ("chat/completions", "messages"):
            print(path, "real tool roundtrip", tools_test(path))
