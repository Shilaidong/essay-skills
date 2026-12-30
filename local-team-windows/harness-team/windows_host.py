"""OS resources for one worker. No callers may supply executables via tool arguments."""

import ctypes as ct
from ctypes import wintypes as wt
import json
import os
from pathlib import Path
import re
import socket
import sysconfig

BASE = Path(__file__).resolve().parent
kernel = ct.WinDLL("kernel32", use_last_error=True)


def win(name, result, *args):
    fn = getattr(kernel, name)
    fn.argtypes, fn.restype = args, result
    return fn


close = win("CloseHandle", wt.BOOL, wt.HANDLE)


def running(pid):
    handle = win("OpenProcess", wt.HANDLE, wt.DWORD, wt.BOOL, wt.DWORD)(0x100000, False, pid)
    if not handle:
        return ct.get_last_error() == 5
    try:
        return win("WaitForSingleObject", wt.DWORD, wt.HANDLE, wt.DWORD)(handle, 0) == 258
    finally:
        close(handle)


def confine_worker():
    """Nest the worker itself, dsh, MCP and all future descendants in a kill-on-close job."""

    class Limits(ct.Structure):
        _fields_ = [
            ("per_process", ct.c_longlong),
            ("per_job", ct.c_longlong),
            ("flags", wt.DWORD),
            ("min_ws", ct.c_size_t),
            ("max_ws", ct.c_size_t),
            ("active", wt.DWORD),
            ("affinity", ct.c_size_t),
            ("priority", wt.DWORD),
            ("scheduling", wt.DWORD),
        ]

    class Extended(ct.Structure):
        _fields_ = [("basic", Limits), ("io", ct.c_ulonglong * 6), ("memory", ct.c_size_t * 4)]

    create = win("CreateJobObjectW", wt.HANDLE, wt.LPVOID, wt.LPCWSTR)
    apply = win("SetInformationJobObject", wt.BOOL, wt.HANDLE, ct.c_int, wt.LPVOID, wt.DWORD)
    assign = win("AssignProcessToJobObject", wt.BOOL, wt.HANDLE, wt.HANDLE)
    obj = create(None, None)
    info = Extended()
    info.basic.flags = 0x2000
    if not obj or not apply(obj, 9, ct.byref(info), ct.sizeof(info)) or not assign(obj, wt.HANDLE(-1)):
        raise ct.WinError(ct.get_last_error())
    # The handle must live until kernel process teardown, including os._exit.
    return obj


def architecture():
    if not os.environ.get("PROCESSOR_ARCHITECTURE") and sysconfig.get_platform() == "win-amd64":
        os.environ["PROCESSOR_ARCHITECTURE"] = "AMD64"
    return os.environ.get("PROCESSOR_ARCHITECTURE", "unknown")


def reserve(stack, lock, count):
    ports = []
    for _ in range(60):
        if len(ports) == count:
            return ports
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
            if port in ports:
                continue
            try:
                stack.enter_context(lock("port-%d-" % port, seconds=0))
            except ValueError:
                continue
            ports.append(port)
    raise ValueError("No free local port")


def names(items):
    if (
        not isinstance(items, list)
        or len(items) > 32
        or not all(
            isinstance(s, str)
            and re.fullmatch("[a-zA-Z0-9][a-zA-Z0-9_.-]{0,79}", s)
            and not s.endswith(".")
            for s in items
        )
    ):
        raise ValueError("Expected a list of authorized names")
    return list(dict.fromkeys(items))


def grants(req):
    cfg = BASE / "access.json"
    trusted = json.loads(cfg.read_text("utf-8-sig")) if cfg.is_file() else {}
    skills = {}
    for name in names(req.get("skills", [])):
        paths = [
            root / name
            for root in (BASE / "skills", Path.home() / ".agents/skills", Path.home() / ".codex/skills")
        ]
        if name in trusted.get("skills", {}):
            paths.insert(0, Path(trusted["skills"][name]))
        src = next((p for p in paths if p.is_absolute() and (p / "SKILL.md").is_file()), None)
        if not src:
            raise ValueError("Skill not installed: " + name)
        skills[name] = src
    bridges = {}
    for name in names(req.get("bridges", [])):
        if name == "local-check":
            item = {
                "transport": "stdio",
                "command": str(BASE / ".venv/Scripts/python.exe"),
                "args": ["-I", "-B", "-X", "utf8", str(BASE / "mcp_check.py")],
            }
            if not (BASE / "mcp_check.py").is_file():
                raise ValueError("Missing self-check MCP")
        else:
            item = trusted.get("bridges", {}).get(name)
            if not item or not isinstance(item, dict) or item.get("enabled", True) is not True:
                raise ValueError("Bridge not authorized: " + name)
            if item.get("transport") == "stdio":
                command = Path(item["command"])
                if not command.is_absolute() or not command.is_file():
                    raise ValueError("Invalid trusted bridge program")
            elif item.get("transport") == "streamable-http":
                from urllib.parse import urlsplit

                url = urlsplit(item.get("url", ""))
                if (
                    url.username
                    or url.query
                    or not url.hostname
                    or not (
                        url.scheme == "https"
                        or (url.scheme == "http" and url.hostname in ("localhost", "127.0.0.1", "::1"))
                    )
                ):
                    raise ValueError("Use HTTPS or a local bridge")
            else:
                raise ValueError("Unsupported bridge transport")
            # Do not persist credentials or private environment variables in generated patches.
            if set(item) - {
                "transport",
                "url",
                "command",
                "args",
                "enabled",
                "startupTimeoutMs",
                "toolCallTimeoutMs",
                "toolLoading",
            }:
                raise ValueError("Use a trusted credential-free MCP configuration")
        bridges[name] = item
    return skills, bridges


def environment(d, config, ports):
    arch = architecture()
    workspace = d / "work"
    private = d / "profile"
    scratch = private / "temp"
    local = private / "Local"
    roaming = private / "Roaming"
    for path in (scratch, local, roaming):
        path.mkdir(parents=True, exist_ok=True)
    cache = workspace / ".local-team-cache"
    env = dict(
        DSH_TELEMETRY_MODE="DISABLED",
        DSH_MAX_TOKENS_AS_SUCCESS="false",
        DSH_PERMISSION_MODE="workspace-write",
        DSH_PRIMARY_RUNTIME="",
        PROCESSOR_ARCHITECTURE=arch,
        USERPROFILE=str(private),
        HOME=str(private),
        HOMEDRIVE=private.drive,
        HOMEPATH=str(private)[len(private.drive) :],
        APPDATA=str(roaming),
        LOCALAPPDATA=str(local),
        TEMP=str(scratch),
        TMP=str(scratch),
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_TERMINAL_PROMPT="0",
        GCM_INTERACTIVE="Never",
        NPM_CONFIG_USERCONFIG=os.devnull,
        NPM_CONFIG_CACHE=str(cache / "npm"),
        PIP_CONFIG_FILE=os.devnull,
        PIP_CACHE_DIR=str(cache / "pip"),
        PIP_DISABLE_PIP_VERSION_CHECK="1",
        PYTHONNOUSERSITE="1",
        PYTHONUTF8="1",
        PYTHONDONTWRITEBYTECODE="1",
        POWERSHELL_TELEMETRY_OPTOUT="1",
        DOTNET_CLI_TELEMETRY_OPTOUT="1",
    )
    if not config.get("network"):
        env.update(PIP_NO_INDEX="1", NPM_CONFIG_OFFLINE="true", GIT_ALLOW_PROTOCOL="file")
    if ports:
        env.update(PORT=str(ports[0]), PORTS=",".join(map(str, ports)))
        env.update({"PORT_" + str(i): str(port) for i, port in enumerate(ports, 1)})
    return env
