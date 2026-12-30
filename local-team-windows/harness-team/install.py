"""Install the official Windows SDK and connect Local Team to Codex."""

from pathlib import Path
import json, os, sys, subprocess, tomllib, time, uuid, shutil, hashlib

HERE = Path(__file__).resolve().parent
HOME = Path.home()
DEST = HOME / ".codex/harness-team"
CONFIG = HOME / ".codex/config.toml"
SKILL = HOME / ".agents/skills/local-team-windows/scripts/harness.py"
VERSION = "0.3.0rc2"
TESTS = [
    ("只输出 17×23 的积", "391"),
    ("将 ABC 转为小写，只输出结果", "abc"),
    ("将 9、2、5 升序排列，只输出用空格分隔的数字", "2 5 9"),
]


def check(ok, why):
    if not ok:
        raise RuntimeError(why)


def toml_config(old, dest):
    servers = tomllib.loads(old.decode("utf-8-sig")).get("mcp_servers", {})
    command = str(dest / ".venv/Scripts/python.exe")
    args = ["-I", "-B", "-X", "utf8", str(dest / "server.py"), "--mcp"]
    if "harness_team" in servers:
        previous = servers["harness_team"]
        check(
            previous.get("command") == command
            and previous.get("args") == args
            and previous.get("enabled", True),
            "发现其他 harness_team 配置，已保留原配置。",
        )
        return old
    line = "\n[mcp_servers.harness_team]\ncommand = " + json.dumps(command, ensure_ascii=False)
    line += (
        "\nargs = "
        + json.dumps(args, ensure_ascii=False)
        + "\nstartup_timeout_sec = 30\ntool_timeout_sec = 180\n"
    )
    data = old + line.encode("utf-8")
    check(
        tomllib.loads(data.decode("utf-8-sig"))["mcp_servers"]["harness_team"]["args"] == args,
        "TOML 校验失败",
    )
    return data


def call(tool, obj):
    result = subprocess.run(
        [sys.executable, "-I", "-B", "-X", "utf8", str(SKILL), tool],
        input=json.dumps(obj).encode(),
        capture_output=True,
        timeout=140,
    )
    if result.returncode:
        try:
            desc = json.loads(result.stdout)["error"]
        except Exception:
            desc = "请检查个人 Skill 和 CLI 路径"
        raise RuntimeError(tool + " 调用失败。" + desc)
    return json.loads(result.stdout)


def smoke():
    ids = []
    passed = 0
    try:
        jobs = call("agent_batch", {"jobs": [{"task": t, "depth": 0} for t, _ in TESTS]})["jobs"]
        ids = [j["id"] for j in jobs]
        deadline = time.monotonic() + 300
        for uid, (_, expected) in zip(ids, TESTS):
            while True:
                s = call("agent_result", {"id": uid, "wait_seconds": 10})
                if s["status"] not in ("queued", "running") or time.monotonic() >= deadline:
                    break
            valid = (
                s["status"] == "completed"
                and s.get("answer", "").strip() == expected
                and s["usage"].get("reported_model") in ("deepseek-flash", "deepseek-v4.1-flash-1017")
                and s["reasoning_effort"] == "high"
                and s["usage"]["requests"] > 0
            )
            print("  " + ("PASS" if valid else "FAIL"), uid, s["status"], s.get("error", ""), flush=True)
            passed += int(valid)
        print("DGX 验收：%d/3" % passed)
        check(passed == 3, "三路实测未全部通过。请查看任务状态和已脱敏的诊断记录。")
    finally:
        for uid in ids:
            try:
                call("agent_stop", {"id": uid})
            except Exception:
                pass


def wait_for_round(uid, turn):
    end = time.monotonic() + 600
    while time.monotonic() < end:
        result = call("agent_result", {"id": uid, "wait_seconds": 10})
        if result.get("finished_round") == turn and result["status"] == "completed":
            check(
                result["usage"].get("reported_model") in ("deepseek-flash", "deepseek-v4.1-flash-1017"),
                "模型未确认",
            )
            return result
        check(result["status"] not in ("failed", "stopped", "timed_out"), result.get("error", "执行失败"))
    raise RuntimeError("工具验收超时")


def verify_output(folder, name):
    target = folder / name
    check(
        target.is_file()
        and target.resolve().parent == folder.resolve()
        and not (target.lstat().st_file_attributes & 1024)
        and target.stat().st_nlink == 1
        and target.stat().st_size < 4096,
        "未找到预期的独立测试文件 " + name,
    )
    return target.read_text("utf-8-sig").strip()


def verify_tools():
    job = call(
        "agent_spawn",
        {
            "depth": 1,
            "task": "仅在任务目录写 check.py。用 Python 标准库将 17 乘以 23，结果写到 answer.txt。"
            "必须通过 PowerShell 运行 python -I -B check.py，然后用工具读回 answer.txt。禁止联网和改权限。",
        },
    )
    uid = job["id"]
    try:
        first = wait_for_round(uid, 1)
        folder = Path(first["workspace"])
        check(
            first.get("tools", {}).get("pwsh")
            and "check.py" in first["changes"]
            and verify_output(folder, "check.py")
            and verify_output(folder, "answer.txt") == "391",
            "代码或输出文件检查失败",
        )
        print("  PASS  代码文件与计算结果检查通过。")
        turn = call(
            "agent_message",
            {
                "id": uid,
                "message": "调用一个 subagent，让它独立读取 answer.txt 并将数字加 1，把结果写到 child.txt。"
                "等待子代理结束。主代理不要创建 child.txt，不联网。",
            },
        )["round"]
        second = wait_for_round(uid, turn)
        check(
            second.get("session_id") == first.get("session_id")
            and second.get("session_id")
            and verify_output(folder, "child.txt") == "392",
            "子代理文件检查失败",
        )
        check(
            second.get("tools", {}).get("subagent")
            and "completed" in second.get("children", {}).values()
            and not second.get("child_failures"),
            "文件已生成，但没有确认子代理完成事件。",
        )
        print("  PASS  同会话返工和子代理产物检查通过。")
    finally:
        call("agent_stop", {"id": uid})


def verify_bridge():
    label = "Winter-47"
    expected = "LT-" + hashlib.sha256(label.encode()).hexdigest()[:12]
    job = call(
        "agent_spawn",
        {
            "depth": 1,
            "skills": ["local-check"],
            "bridges": ["local-check"],
            "task": "只用 subagent 派一个子代理。要求子代理先调用 skill 工具加载 local-check，再调用 MCP 的 verify_label 工具校验标签 "
            + label
            + "。禁止自行计算。主代理等待后只转述 LT- 开头的返回值。",
        },
    )
    uid = job["id"]
    try:
        result = wait_for_round(uid, 1)
        records = (Path(result["workspace"]).parent / "events.jsonl").read_text("utf-8").splitlines()
        tools = {}
        for line in records:
            row = json.loads(line)
            if row.get("event") == "tool/result" and row.get("ok"):
                tools.setdefault(row["session_id"], set()).add(row["tool"])
        check(
            any(
                status == "completed"
                and {"skill", "mcp__local-check__verify_label"} <= tools.get(sid, set())
                for sid, status in result.get("children", {}).items()
            )
            and expected in result.get("answer", ""),
            "未确认同一个子代理成功调用 Skill 和 MCP，任务 " + uid,
        )
        print("  PASS  子代理实际使用 Skill 和只读 MCP，结果一致。", uid)
    finally:
        call("agent_stop", {"id": uid})


FILES = [
    "server.py",
    "windows_host.py",
    "observations.py",
    "projects.py",
    "mcp_check.py",
    "skills/local-check/SKILL.md",
    "probe.py",
]
SKILL_FILES = ["SKILL.md", "agents/openai.yaml", "scripts/harness.py"]
SKILL_DEST = SKILL.parents[1]
# Only migrate an unchanged entry previously managed by this Windows installer.
LEGACY_ENTRY = """---
name: local-team
description: 兼容 Windows 上已有的 $local-team 命令。日常开发请使用 local-team-windows。
---

# Local Team 兼容入口

读取同级的 [Windows 版](../local-team-windows/SKILL.md)，按其授权和验收流程执行一次。
""".encode("utf-8")
BACKUPS = Path(os.environ["LOCALAPPDATA"]) / "LocalTeam/backups"
MANIFEST = DEST / ".local-team-managed.json"
MARKER = DEST / ".local-team-win"
PY = DEST / ".venv/Scripts/python.exe"


def digest(data):
    return hashlib.sha256(data).hexdigest() if data is not None else None


def existing(path):
    return path.read_bytes() if path.is_file() else None


def atomic(path, data):
    path.parent.mkdir(exist_ok=True, parents=True)
    if data is None:
        if path.is_file():
            path.unlink()
        return
    temp = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        temp.write_bytes(data)
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def targets():
    return {
        **{"service/" + n: DEST / n for n in FILES},
        # Old backup records must still restore the original paths.
        **{"skill/" + n: SKILL_DEST.with_name("local-team") / n for n in SKILL_FILES},
        **{"windows/" + n: SKILL_DEST / n for n in SKILL_FILES},
        "config": CONFIG,
        "manifest": MANIFEST,
        "marker": MARKER,
    }


def synchronize(skill_only=False):
    destinations = targets()
    owned = json.loads(MANIFEST.read_text("utf-8")) if MANIFEST.is_file() else {}
    payload = {"windows/" + n: (HERE.parent / n).read_bytes() for n in SKILL_FILES}
    legacy = "skill/SKILL.md"
    if legacy in owned and digest(existing(destinations[legacy])) == owned[legacy]:
        payload[legacy] = LEGACY_ENTRY
    if not skill_only:
        for n in FILES:
            source = n + ".in" if n == "skills/local-check/SKILL.md" else n
            payload["service/" + n] = (HERE / source).read_bytes()
        payload["marker"] = digest(payload["service/server.py"]).encode()
        payload["config"] = toml_config(existing(CONFIG) or b"", DEST)
    if not skill_only and MARKER.exists() and (DEST / "server.py").exists():
        check(
            digest(existing(DEST / "server.py")) == MARKER.read_text().strip(),
            "检测到安装目录 server.py 手工改动，保留现状。",
        )
    for key, val in payload.items():
        path = destinations[key]
        check(not path.is_symlink() and path.resolve() == path.absolute(), "安装路径含链接，已停止。")
        if key not in ("marker", "config"):
            prev = existing(path)
            if key.startswith("windows/") and key not in owned and prev is not None:
                check(prev == val, "保留未受管理的同名 Windows Skill 文件 " + path.name)
            if key in owned and prev is not None and prev != val:
                check(digest(prev) == owned[key], "发现安装后的本地改动，已保留 " + path.name)
            owned[key] = digest(val)
    if not skill_only or MANIFEST.is_file():
        payload["manifest"] = json.dumps(owned, sort_keys=True, indent=2).encode()
    return commit(destinations, payload)


def commit(destinations, payload):
    before = {k: existing(destinations[k]) for k in payload}
    changes = [k for k in payload if payload[k] != before[k]]
    if not changes:
        print("文件和配置已是当前版本。")
        return None
    backup = BACKUPS / (time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:8])
    backup.mkdir(parents=True)
    record = {}
    for i, k in enumerate(changes):
        record[k] = {"file": str(i) + ".bak", "before": digest(before[k]), "after": digest(payload[k])}
        if before[k] is not None:
            (backup / record[k]["file"]).write_bytes(before[k])
    (backup / "changes.json").write_text(json.dumps(record, indent=2), "utf-8")
    changed = []
    try:
        for k in changes:
            path = destinations[k]
            check(existing(path) == before[k], "安装时文件已变化，已停止。")
            atomic(path, payload[k])
            changed.append(k)
            check(existing(path) == payload[k], "文件写入检查失败。")
        (backup / "installed").touch()
    except Exception:
        for k in reversed(changed):
            if existing(destinations[k]) == payload[k]:
                atomic(destinations[k], before[k])
        raise
    print("已备份并校验 " + str(backup))
    return backup


def rollback(folder=None):
    if not folder:
        options = [p.parent for p in BACKUPS.glob("*/installed") if not (p.parent / "restored").exists()]
        check(options, "没有可回滚的变更。")
        folder = max(options, key=lambda x: (x / "installed").stat().st_mtime_ns)
    destinations = targets()
    check(folder.resolve().parent == BACKUPS.resolve(), "备份目录异常")
    record = json.loads((folder / "changes.json").read_text("utf-8"))
    payload = {}
    for k, row in record.items():
        path = destinations[k]
        check(
            path.resolve() == path.absolute() and digest(existing(path)) == row["after"],
            "安装后文件已有变化，未覆盖 " + path.name,
        )
        src = folder / row["file"]
        check(src.resolve().parent == folder.resolve(), "备份路径异常")
        payload[k] = existing(src)
        check(digest(payload[k]) == row["before"], "备份校验失败")
    for k, val in reversed(list(payload.items())):
        atomic(destinations[k], val)
    (folder / "restored").touch()
    print("已恢复本次安装前的文件和配置。既有任务目录和 Python 环境保留。")


def runtime():
    if not PY.is_file():
        subprocess.run([sys.executable, "-I", "-m", "venv", str(DEST / ".venv")], check=True)
    script = (
        "import importlib.metadata as m,deepseek_harness,deepseek_harness_runtime as r; r.bundled_runtime_path(); assert all(m.version(n)=='"
        + VERSION
        + "' for n in ['deepseek-harness-sdk','deepseek-harness-runtime-bin'])"
    )
    valid = subprocess.run([str(PY), "-I", "-c", script], capture_output=True)
    if valid.returncode or not (PY.parent / "dsh.exe").is_file():
        subprocess.run(
            [
                str(PY),
                "-I",
                "-m",
                "pip",
                "--isolated",
                "install",
                "--disable-pip-version-check",
                "--force-reinstall",
                "--only-binary=:all:",
                "--index-url",
                "https://pypi.org/simple",
                "--timeout",
                "100",
                "deepseek-harness-sdk==" + VERSION,
                "deepseek-harness-runtime-bin==" + VERSION,
            ],
            check=True,
        )
    subprocess.run([str(PY), "-I", "-B", "-c", script], check=True)


def diagnose():
    print("检查 Python / Node / npm / pnpm / Git / PowerShell / SDK / dsh / MCP / DGX。", flush=True)
    for program, args in [
        ("python", ["--version"]),
        ("node", ["--version"]),
        ("npm.cmd", ["--version"]),
        ("pnpm.cmd", ["--version"]),
        ("git", ["--version"]),
        ("pwsh", ["-NoProfile", "-Command", "$PSVersionTable.PSVersion.ToString()"]),
    ]:
        cmd = shutil.which(program)
        check(cmd, "PATH 缺少 " + program)
        print(program, subprocess.check_output([cmd, *args], timeout=30).decode("utf-8", "replace").strip())
    check(PY.is_file(), "缺少虚拟环境")
    env = {**os.environ, "DSH_HOME": str(DEST / "cli-home"), "DSH_TELEMETRY_MODE": "DISABLED"}
    print(
        "dsh",
        subprocess.check_output([str(PY.parent / "dsh.exe"), "--version"], env=env, timeout=90)
        .decode()
        .strip(),
    )
    subprocess.run(
        [
            str(PY),
            "-I",
            "-B",
            "-c",
            "import importlib.metadata as m; print('SDK',m.version('deepseek-harness-sdk')); import deepseek_harness_runtime as r;r.bundled_runtime_path()",
        ],
        check=True,
    )
    old = CONFIG.read_bytes()
    check(toml_config(old, DEST) == old, "Codex 尚未注册到当前安装")
    subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", str(SKILL), "--check"], check=True)
    subprocess.run([str(PY), "-I", "-B", "-X", "utf8", str(DEST / "server.py"), "--check"], check=True)
    registered = tomllib.loads(old.decode("utf-8-sig"))["mcp_servers"]["harness_team"]
    requests = [
        dict(jsonrpc="2.0", id=1, method="initialize", params={"protocolVersion": "2025-06-18"}),
        dict(jsonrpc="2.0", method="notifications/initialized"),
        dict(jsonrpc="2.0", id=2, method="tools/list"),
    ]
    response = subprocess.run(
        [registered["command"], *registered["args"]],
        input="".join(json.dumps(q) + "\n" for q in requests).encode(),
        stdout=subprocess.PIPE,
        check=True,
        timeout=30,
    )
    tools = json.loads(response.stdout.splitlines()[-1])["result"]["tools"]
    check(len(tools) == 7 and "bridges" in tools[0]["inputSchema"]["properties"], "MCP 服务版本或工具不符")
    print("已验证 " + str(len(tools)) + " 个 MCP 工具。")
    subprocess.run(
        [str(PY), "-I", "-B", "-X", "utf8", str(DEST / "probe.py"), "models"], check=True, timeout=135
    )


def install():
    check(
        not os.environ.get("HARNESS_TEAM_SERVER")
        or Path(os.environ["HARNESS_TEAM_SERVER"]) == DEST / "server.py",
        "已有其他 HARNESS_TEAM_SERVER 配置，未更改。",
    )
    toml_config(existing(CONFIG) or b"", DEST)
    print("[1/5] 验证已授权的 DGX 配置。", flush=True)
    check_result = subprocess.run(
        [sys.executable, "-I", "-B", "-X", "utf8", str(HERE / "server.py"), "--check"],
        capture_output=True,
        timeout=30,
    )
    check(check_result.returncode == 0, "请核对 ZCode 中是否存在唯一的局域网 deepseek-flash 授权配置。")
    check(not DEST.exists() or MARKER.is_file() or not any(DEST.iterdir()), "安装目录含不受管理的文件。")
    DEST.mkdir(parents=True, exist_ok=True)
    if not MARKER.exists():
        MARKER.touch()
    print("[2/5] 核对官方 Windows SDK 与 dsh。", flush=True)
    runtime()
    print("[3/5] 安装并校验 Skill、服务及 Codex 配置。", flush=True)
    backup = synchronize()
    try:
        diagnose()
    except Exception:
        if backup:
            rollback(backup)
        raise
    print("[4/5] 通过已安装的 Local Team 测试 DGX 三路并发。", flush=True)
    smoke()
    print("[5/5] 验证代码、终端、子代理和同会话返工。", flush=True)
    verify_tools()
    print("已通过安装验收。新对话可直接使用 $local-team-windows 测试子代理。")


if __name__ == "__main__":
    try:
        op = sys.argv[1] if len(sys.argv) > 1 else "install"
        if op == "--skill-only":
            synchronize(True)
        elif op == "--rollback":
            rollback()
        elif op in ("--diagnose", "--test"):
            diagnose()
            if op == "--test":
                smoke()
                verify_tools()
                verify_bridge()
        elif op == "install":
            install()
        else:
            raise RuntimeError("Unknown command")
    except Exception as exc:
        print("未完成。", str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__)
        sys.exit(1)
