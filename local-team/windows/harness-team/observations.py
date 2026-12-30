"""Record SDK notifications by identity, never store tool arguments or output in diagnostics."""

import json
import re
import time


def safe_label(value):
    return value if isinstance(value, str) and re.fullmatch(r"[\w./:-]{1,150}", value) else "unknown"


def observer(folder, state, save):
    calls = {}
    children = state.setdefault("children", {})
    tree = state.setdefault("tree", {})
    totals = state.setdefault("tools", {})
    state.setdefault("tool_calls_observed", 0)

    def observed(notification):
        p = notification.payload
        method = notification.method
        sid = p.get("sessionId")
        event = p.get("event") or {}
        kind = event.get("type")
        data = event.get("data") or {}
        row = {"at": time.time(), "round": state["round"]}
        if method in ("subagent.started", "subagent.finished"):
            sid = p["childSessionId"]
            node = tree.setdefault(sid, {})
            node["parent"] = p["parentSessionId"]
            if method == "subagent.started":
                children[sid] = "running"
            else:
                node["agent_id"] = safe_label(p.get("agentId"))
                if children.get(sid) in (None, "running", "unknown"):
                    children[sid] = safe_label(p.get("status"))
            row.update(event=method, parent=node["parent"], status=children[sid])
        elif method == "session.event" and sid:
            row.update(event=kind, seq=event.get("seq"))
            if kind == "subagent/catalog":
                tree.setdefault(data["childId"], {}).update(parent=sid, name=safe_label(data.get("name")))
            elif kind == "tool/call":
                call = safe_label(data.get("callId"))
                name = safe_label(data.get("name"))
                calls[(sid, call)] = name
                row.update(tool=name, call=call)
                totals[name] = totals.get(name, 0) + 1
                state["tool_calls_observed"] += 1
                if name == "pwsh":
                    args = data.get("arguments")
                    if isinstance(args, str):
                        try:
                            args = json.loads(args)
                        except ValueError:
                            args = {}
                    if not isinstance(args, dict):
                        args = {}
                    command = str(args.get("command", ""))
                    row["programs"] = [
                        x
                        for x in [
                            "python",
                            "node",
                            "npm",
                            "pnpm",
                            "git",
                            "Get-Location",
                            "PSVersionTable",
                            "unittest",
                        ]
                        if re.search(r"\b" + x + r"\b", command, re.I)
                    ]
                    row["background"] = bool(args.get("run_in_background"))
            elif kind == "tool/result":
                message = data.get("message", {})
                call = safe_label(message.get("toolCallId"))
                name = calls.get((sid, call), "unknown")
                row.update(tool=name, call=call, ok=not message.get("isError", False))
                if name == "pwsh":
                    output = "\n".join(
                        str(v.get("text", "")) for v in message.get("content", []) if isinstance(v, dict)
                    )
                    row["versions"] = re.findall(
                        r"(?im)^(?:Python |git version |v)\d+\.\d+\.\d+(?:\.windows\.\d+)?(?=\s|$)", output
                    )[:6]
                    row["cwd_seen"] = str(folder / "work").lower() in output.lower()
                    row["tests_ok"] = bool(
                        re.search(r"(?m)^OK\s*$", output) and re.search(r"Ran \d+ tests?", output)
                    )
                if not row["ok"]:
                    state["tool_errors"] = state.get("tool_errors", 0) + 1
            elif kind in ("turn/start", "turn/end"):
                status = (
                    "running"
                    if kind == "turn/start"
                    else safe_label((data.get("reason") or {}).get("kind"))
                )
                if sid != state["session_id"]:
                    children[sid] = status
                row["status"] = status
            elif kind == "job/registered" or kind == "job/settled":
                row.update(
                    job=safe_label(data.get("jobId")), status=safe_label(data.get("status", "running"))
                )
            elif kind in ("model/selection", "request/context"):
                row.update(provider=safe_label(data.get("provider")), model=safe_label(data.get("model")))
                if "reasoningEffort" in data:
                    row.update(effort=safe_label(data["reasoningEffort"]))
            elif kind == "sandbox/mode":
                row["mode"] = safe_label(data.get("mode"))
            else:
                return
        else:
            return
        row.update(session_id=sid)
        if sid != state["session_id"]:
            node = tree.setdefault(sid, {})
            node["status"] = children.get(sid, "unknown")
            if kind == "tool/call":
                node["calls"] = node.get("calls", 0) + 1
        state["child_failures"] = sum(s not in ("completed", "running") for s in children.values())
        with (folder / "events.jsonl").open("a", encoding="utf-8") as out:
            out.write(json.dumps(row, ensure_ascii=False) + "\n")
        save()

    return observed
