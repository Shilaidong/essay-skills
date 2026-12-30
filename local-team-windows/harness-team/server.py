"""Local Team Windows bridge: one JSON request on stdin, or --mcp."""

import contextlib, http.client, json, msvcrt, os, re, secrets, shutil
import subprocess, sys, threading, time, uuid
from pathlib import Path
from ipaddress import IPv4Address, IPv4Network
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))
import windows_host as host
from observations import observer
from projects import copy_inputs, snapshot

PY = BASE / ".venv/Scripts/python.exe"
ROOT = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "LocalTeam" / "runs"
LAN_RANGES = tuple(IPv4Network(cidr) for cidr in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
MODEL = "deepseek-flash"
EFFORT = "high"
ALIASES = {MODEL, "deepseek-v4.1-flash-1017"}
TOOLS = [
    "agent_spawn",
    "agent_batch",
    "agent_status",
    "agent_result",
    "agent_message",
    "agent_stop",
    "agent_usage",
]


def require(ok, message):
    if not ok:
        raise ValueError(message)


def select_gateway(rules):
    """Use only one matching ZCode rule. Never forward a key to another origin."""
    matches = []
    for rule in rules:
        cfg = rule.get("config", {})
        if not any(
            isinstance(cfg.get(k), list) and MODEL in cfg[k] for k in ("personalModelIds", "modelOrder")
        ):
            continue
        url = (cfg.get("api") or {}).get("baseUrl")
        match = re.fullmatch(r"http://([0-9.]+)/v1/?", url) if isinstance(url, str) else None
        if not match:
            continue
        try:
            ip = IPv4Address(match.group(1))
        except ValueError:
            continue
        if not any(ip in network for network in LAN_RANGES):
            continue
        key = (cfg.get("access") or {}).get("apiKey")
        if isinstance(key, str) and key.strip():
            matches.append((str(ip), key.strip()))
    require(len(matches) == 1, "需要一个唯一的 ZCode 局域网 deepseek-flash 配置。")
    return matches[0]


def gateway():
    f = Path.home() / ".zcode/v2/provider_config.json"
    data = json.loads(f.read_text("utf-8-sig"))
    return select_gateway(data["config"]["providerConfigRules"]["providerRules"])


def dump(path, obj):
    tmp = path.with_suffix("." + uuid.uuid4().hex + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
    for i in range(20):
        try:
            tmp.replace(path)
            return
        except PermissionError:
            time.sleep(0.03)
    tmp.replace(path)


def load(path):
    return json.loads(path.read_text("utf-8"))


def directory(uid):
    require(isinstance(uid, str) and re.fullmatch("[a-f0-9]{32}", uid), "Invalid task id")
    d = ROOT / uid
    require(d.is_dir() and d.resolve().parent == ROOT.resolve(), "Unknown task id")
    return d


@contextlib.contextmanager
def lock(label, count=1, seconds=10, cancel=None):
    until = time.monotonic() + seconds
    while True:
        if cancel and cancel.exists():
            raise ValueError("Stopped")
        for n in range(count):
            f = (ROOT / (label + str(n) + ".lock")).open("a+b")
            try:
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                f.close()
                continue
            try:
                yield
            finally:
                f.close()
            return
        require(time.monotonic() < until, "Busy: timed out waiting for " + label)
        time.sleep(0.1)


def problem(raw, key):
    """Keep protocol reasons only. Never persist raw bodies, inputs or headers."""
    try:
        err = json.loads(raw).get("error", {})
        msg = err.get("message", "") if isinstance(err, dict) else str(err)
        param = err.get("param") if isinstance(err, dict) else None
        if param and re.fullmatch(r"body\.[a-z_.0-9]{1,80}", str(param)) and "Field required" in msg:
            return str(param) + ": Field required"
    except Exception:
        return "Non-JSON response (body withheld)"
    msg = msg.replace(key, "[redacted]")[:350]
    msg = re.split(r"[\r\n{}]|(?:received|provided|got|value)\s*[:=]", msg, flags=re.I)[0]
    msg = re.sub(
        r"(?i)(?:bearer|api[-_ ]?key|authorization|password|token)\s*[:= ]\s*\S+|https?://\S+|[a-zA-Z0-9/+_=.-]{32,}",
        "[redacted]",
        msg,
    )
    if re.fullmatch(r"[\w. ]{1,50} (?:is |are )?(?:required|not supported|invalid|missing)", msg, re.ASCII):
        return msg
    for label in (
        "validation error",
        "context length",
        "rate limit",
        "unauthorized",
        "invalid model",
        "overloaded",
        "timeout",
        "not supported",
        "not found",
        "bad request",
    ):
        if label in msg.lower():
            return label
    return "Gateway rejected the request (body withheld)"


def normalize(obj):
    require(obj.get("model") == MODEL, "Unexpected model")
    # The gateway validates Anthropic enabled thinking before reading effort.
    limit = obj.get("max_tokens")
    require(type(limit) == int and limit > 1024, "Insufficient token limit for high effort")
    obj["thinking"] = {"type": "enabled", "budget_tokens": min(8000, limit - 1)}
    obj["reasoning_effort"] = EFFORT
    obj.setdefault("output_config", {})["effort"] = EFFORT
    obj.pop("dsh_plugin_packages", None)
    return obj


def gate(d, token, endpoint, usage):
    address, key = endpoint
    tally = threading.Lock()

    def record(row):
        with tally, (d / "requests.jsonl").open("a", encoding="utf-8") as output:
            output.write(json.dumps(row, ensure_ascii=False) + "\n")

    class Relay(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            if self.path != "/v1/messages" or not any(
                secrets.compare_digest(token, v)
                for v in (
                    self.headers.get("x-api-key", ""),
                    self.headers.get("Authorization", "").removeprefix("Bearer "),
                )
            ):
                return self.send_error(403)
            conn = None
            sent = False
            counts = {}
            row = dict(request_id=uuid.uuid4().hex, queued_at=time.time(), path=self.path)
            receipt = d / ("active-" + row["request_id"] + ".json")
            try:
                self.connection.settimeout(300)
                size = int(self.headers.get("Content-Length", "0"))
                require(0 < size <= 64 * 1024**2, "Body size")
                obj = json.loads(self.rfile.read(size))
                row.update(fields=sorted(k for k in obj if re.fullmatch("[a-z_]{1,40}", k)))
                normalize(obj)
                row.update(
                    effort=obj["reasoning_effort"],
                    budget=obj["thinking"]["budget_tokens"],
                    tools=len(obj.get("tools", [])),
                    stream=bool(obj.get("stream")),
                )
                dump(receipt, row)
                hdr = {
                    "Authorization": "Bearer " + key,
                    "x-api-key": key,
                    "Content-Type": "application/json",
                    "anthropic-version": "2023-06-01",
                    "Accept-Encoding": "identity",
                }
                with lock("inference", 8, 86400, d / "stop"):
                    row["started_at"] = time.time()
                    dump(receipt, row)
                    with tally:
                        usage["attempted"] = usage.get("attempted", 0) + 1
                    conn = http.client.HTTPConnection(address, 80, timeout=900)
                    conn.request("POST", self.path, json.dumps(obj, ensure_ascii=False).encode(), hdr)
                    resp = conn.getresponse()
                    row.update(
                        http=resp.status,
                        response_type=resp.headers.get_content_type(),
                        headers_at=time.time(),
                    )
                    if resp.status != 200:
                        reason = problem(resp.read(8192), key)
                        row["error"] = "DGX HTTP %d: %s" % (resp.status, reason)
                        self.send_error(resp.status, "DGX request rejected")
                        return
                    require(
                        row["response_type"] in ("application/json", "text/event-stream"),
                        "Invalid DGX content type",
                    )

                    def event(payload):
                        kind = payload.get("type")
                        require(kind != "error", "DGX stream error")
                        msg = payload.get("message") or payload
                        model = msg.get("model")
                        if model:
                            require(model in ALIASES, "DGX model mismatch")
                            row["model"] = model
                        if kind == "content_block_delta":
                            row.setdefault("first_delta_at", time.time())
                            if payload.get("delta", {}).get("type") == "thinking_delta":
                                row["thinking_observed"] = True
                            if time.time() - row.get("last_delta_at", 0) > 10:
                                row["last_delta_at"] = time.time()
                                dump(receipt, row)
                        if kind == "message_stop":
                            row["complete"] = True
                        stop = (payload.get("delta") or msg).get("stop_reason")
                        if stop in (
                            "max_tokens",
                            "end_turn",
                            "stop_sequence",
                            "tool_use",
                            "pause_turn",
                            "refusal",
                        ):
                            row["stop_reason"] = stop
                        for k, v in (msg.get("usage") or {}).items():
                            if (
                                k
                                in (
                                    "input_tokens",
                                    "output_tokens",
                                    "cache_read_input_tokens",
                                    "cache_creation_input_tokens",
                                )
                                and type(v) == int
                            ):
                                if k == "output_tokens" and kind == "message_start":
                                    continue
                                counts[k] = v

                    self.send_response(200)
                    self.send_header("Content-Type", row["response_type"])
                    self.send_header("Connection", "close")
                    self.end_headers()
                    sent = True
                    if row["response_type"] == "text/event-stream":
                        for line in resp:
                            if line.startswith(b"data:") and line[5:].strip().startswith(b"{"):
                                event(json.loads(line[5:]))
                            self.wfile.write(line)
                            self.wfile.flush()
                        require(row.get("complete"), "Incomplete DGX stream")
                    else:
                        raw = resp.read()
                        event(json.loads(raw))
                        self.wfile.write(raw)
                    require(row.get("model") in ALIASES, "DGX model not reported")
                    row["ended_at"] = time.time()
                    row["usage"] = counts
                    with tally:
                        usage["requests"] += 1
                        usage["reported_model"] = row["model"]
                        usage["sent_effort"] = row["effort"]
                        if row.get("thinking_observed"):
                            usage["thinking_observed"] = True
                        if "input_tokens" in counts and "output_tokens" in counts:
                            usage["covered"] += 1
                        for k, v in counts.items():
                            usage[k] = usage.get(k, 0) + v
                        usage["total_tokens"] = sum(
                            usage.get(k, 0)
                            for k in (
                                "input_tokens",
                                "output_tokens",
                                "cache_read_input_tokens",
                                "cache_creation_input_tokens",
                            )
                        )
                        usage.pop("error", None)
            except Exception as exc:
                row["error"] = (
                    str(exc)
                    if type(exc) is ValueError
                    and str(exc).startswith(
                        (
                            "DGX ",
                            "Invalid DGX",
                            "Incomplete DGX",
                            "Unexpected model",
                            "Insufficient token",
                            "Stopped",
                        )
                    )
                    else "DGX relay: " + type(exc).__name__
                )
                if not sent:
                    self.send_error(502, "Relay error")
            finally:
                if conn:
                    conn.close()
                row.setdefault("ended_at", time.time())
                if row.get("error"):
                    usage["error"] = row["error"]
                    dump(d / "diagnostic.json", row)
                record(row)
                receipt.unlink(missing_ok=True)

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Relay)
    httpd.handle_error = lambda *args: None
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd


def patch(config, d, bridges):
    depth = config["depth"]
    entries = [
        {"id": n, "disabled": True}
        for n in (
            "tool-web",
            "tool-plugin-manager",
            "tool-schedule",
            "tool-ask-user",
            "upstream-skills",
            "llm-deepseek-account",
        )
    ]
    entries += [
        {"id": "session-log-deepseek", "config": {"enabled": False}},
        {
            "id": "skill-filesystem",
            "config": {"includeDefaultRoots": False, "customSkillDirs": [str(d / "skills")]},
        },
        {"id": "subagent", "config": {"maxDepth": depth, "maxActiveSubagents": 8}},
        {
            "id": "pwsh-sandbox",
            "config": {"timeoutMs": min(600000, config.get("timeout_seconds", 7200) * 1000)},
        },
    ]
    if bridges:
        entries.append({"id": "mcp-manager", "config": {"servers": bridges}})
    return json.dumps(entries, ensure_ascii=False)


def instructions(config, ports):
    parts = [
        "Use only this Windows task workspace, including for children. Work directly and concisely. "
        "No system changes, credential access, privilege changes, destructive operations or publication. "
        "Use pwsh with native commands directly, not piped or captured, e.g. python -B -m unittest -v. "
        "Use npm.cmd and pnpm.cmd. For background services use pwsh run_in_background=true."
    ]
    parts.append(
        "Use external network only as explicitly requested for this task."
        if config.get("network")
        else "No external network access. Only use the assigned loopback ports, if any."
    )
    if ports:
        parts.append("Allocated 127.0.0.1 ports: " + ",".join(map(str, ports)) + "; first is $env:PORT.")
    if not config["depth"]:
        parts.append("Do not delegate.")
    return "\n".join(parts) + "\n"


def worker(uid):
    d = directory(uid)
    out = d / "state.json"
    state = load(out)
    usage = state["usage"]
    relay = None
    finished = threading.Event()
    timeout = threading.Event()
    guard = threading.Lock()
    deadline = None

    def save():
        with guard:
            dump(out, state)

    def terminal():
        if timeout.is_set():
            state.update(status="timed_out", error="Turn timeout")
        elif (d / "stop").exists():
            state.update(status="stopped")
            state.pop("error", None)
        state.update(closed=True, closed_at=time.time())
        save()

    try:
        state.update(
            pid=os.getpid(),
            worker_at=time.time(),
            session_id="local-" + uid,
            runtime={
                "arch": host.architecture(),
                "tools": {
                    n: bool(shutil.which(n)) for n in ["python", "node", "git", "pwsh", "npm", "pnpm"]
                },
            },
        )
        _job_handle = host.confine_worker()
        from deepseek_harness import DeepSeekHarness

        config = load(d / "job.json")
        workspace = d / "work"
        token = secrets.token_hex(32)
        skills, bridges = host.grants(config)
        (d / "skills").mkdir(exist_ok=True)
        for name, src in skills.items():
            dest = d / "skills" / name
            dest.mkdir()
            files = ["SKILL.md"] if name == "local-check" else ["."]
            copy_inputs({"source": str(src), "include": files}, dest, skill=True)
        relay = gate(d, token, gateway(), usage)
        policy = d / "local.patch.yml"
        policy.write_text(patch(config, d, bridges), "utf-8")
        with contextlib.ExitStack() as stack:
            ports = host.reserve(stack, lock, config.get("ports", 0))
            state.update(
                ports=ports,
                relay_port=relay.server_port,
                depth=config["depth"],
                network=config.get("network", False),
                skills=list(skills),
                bridges=list(bridges),
            )
            save()
            with DeepSeekHarness(
                cwd=str(workspace),
                dsh_home=str(d / "home"),
                profile="sdk",
                patches=(str(policy),),
                model=MODEL,
                provider="deepseek-official",
                reasoning_effort=EFFORT,
                base_url="http://127.0.0.1:%d/v1" % relay.server_port,
                api_key=token,
                env=host.environment(d, config, ports),
                initialize_timeout_seconds=120,
                request_timeout_seconds=config.get("timeout_seconds", 7200),
            ) as harness:

                def cancel():
                    while not finished.wait(0.2):
                        if deadline is not None and time.monotonic() >= deadline:
                            timeout.set()
                        if timeout.is_set() or (d / "stop").exists():
                            threading.Thread(target=harness.close, daemon=True).start()
                            if not finished.wait(5):
                                terminal()
                                os._exit(1)
                            return

                threading.Thread(target=cancel, daemon=True).start()
                session = None
                observe = observer(d, state, save)
                idle = time.monotonic()
                while not (d / "stop").exists() and not timeout.is_set():
                    turn = state["finished_round"] + 1
                    req = d / ("turn-%d.json" % turn)
                    if not req.exists():
                        if time.monotonic() - idle > 900:
                            with lock(uid):
                                if req.exists():
                                    continue
                                state.update(closed=True, close_reason="idle")
                                save()
                                break
                        time.sleep(0.2)
                        continue
                    state.update(status="queued", round=turn)
                    for key in ("answer", "error", "changes", "more_changes"):
                        state.pop(key, None)
                    save()
                    with lock("primary", 8, 86400, d / "stop"):
                        deadline = time.monotonic() + config.get("timeout_seconds", 7200)
                        state.update(status="running", started_at=time.time())
                        save()
                        if session is None:
                            session = harness.start_session(state["session_id"])
                        task = load(req)["message"]
                        before = snapshot(workspace)
                        usage.pop("error", None)
                        prior = usage["requests"]
                        result = session.run(instructions(config, ports) + task, on_notification=observe)
                        deadline = None
                        after = snapshot(workspace)
                        diff = sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))
                        if result.finish_reason == "completed" and usage["requests"] == prior:
                            for _ in range(20):
                                if usage["requests"] > prior:
                                    break
                                time.sleep(0.025)
                        error = usage.get("error")
                        if not error and result.finish_reason != "completed":
                            error = "Harness: " + str(result.finish_reason)
                        if not error and usage["requests"] == prior:
                            error = "No DGX response observed"
                        if not error and result.session_id != state["session_id"]:
                            error = "Session mismatch"
                        if error:
                            state["error"] = error
                        state["child_failures"] = sum(
                            x != "completed" for x in state.get("children", {}).values()
                        )
                        state.update(
                            status="failed" if error else "completed",
                            finished_round=turn,
                            ended_at=time.time(),
                            answer=(result.final_response or "").replace(token, "[redacted]"),
                            changes=diff[:150],
                            more_changes=len(diff) > 150,
                        )
                        dump(d / ("result-%d.json" % turn), state)
                        save()
                        idle = time.monotonic()
    except Exception as exc:
        import traceback

        state["failure_site"] = [
            Path(f.filename).name + ":" + str(f.lineno)
            for f in traceback.extract_tb(exc.__traceback__)[-4:]
        ]
        state.update(status="failed", error=usage.get("error") or diagnostic(exc))
    finally:
        if relay:
            relay.shutdown()
            relay.server_close()
        terminal()
        finished.set()


def prepare(req):
    require(
        isinstance(req, dict) and isinstance(req.get("task"), str) and req["task"].strip(), "Missing task"
    )
    require(
        not set(req)
        - {
            "task",
            "source",
            "include",
            "network",
            "ports",
            "skills",
            "bridges",
            "depth",
            "timeout_seconds",
        },
        "Unsupported arguments",
    )
    depth = req.get("depth", 3)
    require(type(depth) == int and 0 <= depth <= 3, "depth must be 0..3")
    n = req.get("ports", 0)
    require(type(n) == int and 0 <= n <= 16, "ports must be 0..16")
    require(type(req.get("network", False)) == bool, "network must be boolean")
    t = req.get("timeout_seconds", 7200)
    require(type(t) == int and 1 <= t <= 604800, "timeout_seconds must be 1..604800")
    host.grants(req)
    uid = uuid.uuid4().hex
    d = ROOT / uid
    workspace = d / "work"
    workspace.mkdir(parents=True)
    try:
        copied = copy_inputs(req, workspace)
        config = dict(
            depth=depth,
            timeout_seconds=t,
            ports=n,
            network=req.get("network", False),
            skills=host.names(req.get("skills", [])),
            bridges=host.names(req.get("bridges", [])),
        )
        dump(d / "job.json", config)
        dump(d / "turn-1.json", {"message": req["task"]})
        state = dict(
            id=uid,
            model=MODEL,
            reasoning_effort=EFFORT,
            status="queued",
            round=1,
            queued_at=time.time(),
            finished_round=0,
            closed=False,
            workspace=str(workspace),
            inputs=copied,
            usage=dict(requests=0, covered=0),
        )
        dump(d / "state.json", state)
        return state
    except Exception:
        if (
            d.resolve().parent == ROOT.resolve()
            and d.resolve().name == uid
            and re.fullmatch("[a-f0-9]{32}", uid)
        ):
            shutil.rmtree(d)
        raise


def launch(reqs):
    require(isinstance(reqs, list) and 1 <= len(reqs) <= 8, "Expected 1..8 jobs")
    require(PY.is_file(), "Missing local virtual environment")
    require((PY.parent / "dsh.exe").exists(), "Missing dsh. Run Install-Harness-Team.cmd first.")
    gateway()
    prepared = []
    try:
        for req in reqs:
            prepared.append(prepare(req))
    except Exception:
        for s in prepared:
            d = directory(s["id"])
            dump(d / "state.json", dict(s, status="cancelled", closed=True))
        raise
    allowed = {
        "PATH",
        "SYSTEMROOT",
        "WINDIR",
        "PATHEXT",
        "USERPROFILE",
        "APPDATA",
        "LOCALAPPDATA",
        "PROGRAMDATA",
        "PROGRAMFILES",
        "PROGRAMFILES(X86)",
        "TEMP",
        "TMP",
        "COMSPEC",
        "HOMEDRIVE",
        "HOMEPATH",
        "USERNAME",
        "USERDOMAIN",
        "OS",
        "PROCESSOR_ARCHITECTURE",
    }
    env = {k: v for k, v in os.environ.items() if k.upper() in allowed}
    for s in prepared:
        try:
            subprocess.Popen(
                [str(PY), "-I", "-B", "-X", "utf8", str(BASE / "server.py"), "--worker", s["id"]],
                env=env,
                cwd=BASE,
                creationflags=subprocess.CREATE_NO_WINDOW,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except OSError as exc:
            s.update(status="failed", closed=True, error=type(exc).__name__)
            dump(directory(s["id"]) / "state.json", s)
    return prepared


def current(d):
    s = load(d / "state.json")
    if not s.get("closed") and s.get("pid") and not host.running(s["pid"]):
        s = load(d / "state.json")
        if not s.get("closed"):
            s.update(closed=True, status="failed", error="Worker exited unexpectedly")
    if not s["closed"]:
        active = []
        for receipt in d.glob("active-*.json"):
            try:
                info = load(receipt)
                active.append(
                    {
                        k: info[k]
                        for k in (
                            "request_id",
                            "queued_at",
                            "started_at",
                            "last_delta_at",
                            "thinking_observed",
                        )
                        if k in info
                    }
                )
            except (OSError, ValueError):
                continue
        s["active_requests"] = active
    if (
        not s["closed"]
        and s["status"] in ("completed", "failed")
        and (d / ("turn-%d.json" % (s["finished_round"] + 1))).exists()
    ):
        s.update(status="queued", round=s["finished_round"] + 1)
        for key in ("answer", "error", "changes", "more_changes"):
            s.pop(key, None)
    return s


def session_totals(d, state):
    """Cross-check the relay against the runtime. Never add these to relay totals."""
    out = {}
    for sid in [state.get("session_id"), *state.get("children", {})]:
        if not sid or not re.fullmatch("[a-zA-Z0-9-]{1,80}", sid):
            continue
        cache = d / "home/storages/session_projcache/sessions" / (sid + ".json")
        try:
            totals = load(cache)["record"]["rows"]["tokenUsage"]["val"]["totals"]
            counts = {
                k: totals[k]
                for k in ("uncachedInputTokens", "outputTokens", "cacheReadTokens", "cacheWriteTokens")
                if type(totals[k]) == int
            }
            out[sid] = dict(counts, total_tokens=sum(counts.values()))
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return out


def report(ids):
    totals = {}
    roots = []
    nodes = {}
    for uid in ids:
        if re.fullmatch("[a-f0-9]{32}", uid):
            s = current(directory(uid))
            roots.append(uid)
            nodes.update({sid: uid for sid in [s.get("session_id"), *s.get("children", {})] if sid})
    for sid in set(ids) - set(roots):
        if sid not in nodes:
            require(re.fullmatch(r"(local-[0-9a-f]{32}|[a-f0-9-]{36})", sid), "Invalid session ID")
            for folder in ROOT.iterdir():
                if not re.fullmatch("[a-f0-9]{32}", folder.name) or not (folder / "state.json").exists():
                    continue
                s = load(directory(folder.name) / "state.json")
                if sid == s.get("session_id") or sid in s.get("children", {}):
                    nodes[sid] = folder.name
                    break
        require(sid in nodes, "Unknown session ID")
        roots.append(nodes[sid])
    roots = list(dict.fromkeys(roots))
    by_root = {}
    sessions = {}
    for uid in roots:
        s = current(directory(uid))
        by_root[uid] = s["usage"]
        sessions.update(session_totals(directory(uid), s))
        for k, v in s["usage"].items():
            if type(v) == int:
                totals[k] = totals.get(k, 0) + v
    totals["total_tokens"] = sum(
        totals.get(k, 0)
        for k in ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
    )
    return {
        "ids": roots,
        "dgx": totals,
        "by_root": by_root,
        "session_breakdown": sessions,
        "includes_descendants": True,
        "codex": None,
    }


def dispatch(tool, req):
    require(tool in TOOLS and isinstance(req, dict), "Invalid tool or arguments")
    ROOT.mkdir(parents=True, exist_ok=True)
    if tool == "agent_spawn":
        return launch([req])[0]
    if tool == "agent_batch":
        return {"jobs": launch(req.get("jobs"))}
    if tool == "agent_usage" or "ids" in req:
        ids = req.get("ids")
        require(isinstance(ids, list) and ids and all(isinstance(i, str) for i in ids), "Expected ids")
        require("id" not in req, "Pass id or ids")
        ids = list(dict.fromkeys(ids))
        if tool == "agent_usage":
            return report(ids)
        require(tool in ("agent_status", "agent_result", "agent_stop"), "Single id required")
        end = time.monotonic() + max(0, min(float(req.get("wait_seconds", 0)), 120))
        jobs = []
        for uid in ids:
            jobs.append(dispatch(tool, {"id": uid, "wait_seconds": max(0, end - time.monotonic())}))
        return {"jobs": jobs}
    d = directory(req.get("id"))
    if tool == "agent_stop":
        (d / "stop").touch()
        end = time.monotonic() + 8
        while time.monotonic() < end:
            s = current(d)
            if s["closed"] and (not s.get("pid") or not host.running(s["pid"])):
                break
            time.sleep(0.1)
        return {
            "id": d.name,
            "stop_requested": True,
            "closed": s["closed"],
            "status": s["status"],
            "released": s["closed"] and (not s.get("pid") or not host.running(s["pid"])),
        }
    if tool == "agent_message":
        with lock(d.name):
            prev = current(d)
            require(
                prev["status"] in ("completed", "failed")
                and not prev["closed"]
                and not (d / "stop").exists(),
                "Session unavailable",
            )
            message = req.get("message")
            require(isinstance(message, str) and message.strip(), "Missing message")
            turn = prev["finished_round"] + 1
            target = d / ("turn-%d.json" % turn)
            require(not target.exists(), "Previous follow-up pending")
            dump(target, {"message": message})
            return {"id": d.name, "round": turn, "session_id": prev.get("session_id")}
    wait = max(0, min(float(req.get("wait_seconds", 0)), 120)) if tool == "agent_result" else 0
    until = time.monotonic() + wait
    while True:
        s = current(d)
        if s["closed"] or s["status"] not in ("queued", "running") or time.monotonic() >= until:
            if tool == "agent_status":
                s.pop("answer", None)
            return s
        time.sleep(0.2)


def catalog():
    string = {"type": "string"}
    strings = {"type": "array", "items": string}
    job = {
        "type": "object",
        "required": ["task"],
        "properties": {
            "task": string,
            "source": string,
            "include": strings,
            "network": {
                "type": "boolean",
                "description": "Allow task-approved external dependencies. Windows ACL does not block sockets.",
            },
            "ports": {"type": "integer", "minimum": 0, "maximum": 16},
            "skills": strings,
            "bridges": strings,
            "timeout_seconds": {"type": "integer", "minimum": 1, "maximum": 604800},
            "depth": {"type": "integer", "minimum": 0, "maximum": 3},
        },
        "additionalProperties": False,
    }
    query = {"id": string, "ids": strings}
    specs = [
        ("Start a DGX task in its own copy. Only include authorized files or directories.", job),
        ("Start 1-8 DGX jobs.", {"jobs": {"type": "array", "items": job, "minItems": 1, "maxItems": 8}}),
        ("Check id or ids, workspace, ports, tool counts and child sessions.", query),
        (
            "Wait for id or ids with one shared deadline.",
            dict(query, wait_seconds={"type": "number", "minimum": 0, "maximum": 120}),
        ),
        ("Continue a finished turn within 15 minutes.", {"id": string, "message": string}),
        ("Stop id or ids, including background processes.", query),
        ("Aggregate measured DGX usage once per task tree.", {"ids": strings}),
    ]
    out = []
    for name, (desc, schema) in zip(TOOLS, specs):
        if schema is not job:
            schema = {
                "type": "object",
                "properties": schema,
                "required": [] if "id" in schema and "ids" in schema else list(schema),
                "additionalProperties": False,
            }
        out.append({"name": name, "description": desc, "inputSchema": schema})
    return out


def mcp():
    for line in sys.stdin.buffer:
        try:
            q = json.loads(line)
            if "id" not in q:
                continue
            method = q["method"]
            p = q.get("params", {})
            response = {"jsonrpc": "2.0", "id": q["id"]}
            if method == "initialize":
                result = {
                    "protocolVersion": p.get("protocolVersion", "2025-06-18"),
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "harness_team", "version": "2.0.0"},
                }
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": catalog()}
            elif method == "tools/call":
                try:
                    result = {
                        "content": [
                            {
                                "type": "text",
                                "text": json.dumps(
                                    dispatch(p["name"], p.get("arguments", {})), ensure_ascii=False
                                ),
                            }
                        ]
                    }
                except Exception as exc:
                    result = {"isError": True, "content": [{"type": "text", "text": diagnostic(exc)}]}
            else:
                response["error"] = {"code": -32601, "message": "Unknown method"}
            if "error" not in response:
                response["result"] = result
        except Exception:
            response = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32600, "message": "Invalid request"},
            }
        print(json.dumps(response), flush=True)


def diagnostic(exc):
    if type(exc) is ValueError:
        return str(exc)[:270]
    if isinstance(exc, OSError):
        return type(exc).__name__ + " (Windows " + str(getattr(exc, "winerror", None)) + ")"
    return type(exc).__name__ + " (check local configuration and SDK)"


if __name__ == "__main__":
    try:
        cmd = sys.argv[1]
        if cmd == "--worker":
            worker(sys.argv[2])
        elif cmd == "--mcp":
            mcp()
        elif cmd == "--check":
            gateway()
            print(
                json.dumps(
                    {
                        "model": MODEL,
                        "reasoning_effort": EFFORT,
                        "credential": True,
                        "venv": PY.exists(),
                        "dsh": (PY.parent / "dsh.exe").exists(),
                    }
                )
            )
        else:
            print(
                json.dumps(
                    dispatch(cmd, json.loads(sys.stdin.buffer.read().decode("utf-8-sig"))),
                    ensure_ascii=False,
                )
            )
    except Exception as exc:
        print(json.dumps({"error": diagnostic(exc)}))
        sys.exit(1)
