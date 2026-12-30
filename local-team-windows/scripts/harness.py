"""UTF-8 stdio adapter for the user's existing Harness CLI."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

TOOLS = ("agent_spawn", "agent_batch", "agent_status", "agent_result",
         "agent_message", "agent_stop", "agent_usage")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tool", choices=TOOLS, nargs="?")
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    if args.check == bool(args.tool):
        parser.error("choose --check or one tool")
    server = Path(os.environ.get("HARNESS_TEAM_SERVER") or
                  Path.home() / ".codex" / "harness-team" / "server.py")
    if not server.is_absolute() or not server.is_file() or server.suffix.lower() != ".py":
        parser.error("Harness CLI missing. Set HARNESS_TEAM_SERVER to a trusted absolute server.py path.")
    if args.check:
        print(json.dumps({"cli_file": str(server), "service_tested": False}))
        return 0
    try:
        request = json.loads(sys.stdin.buffer.read().decode("utf-8-sig"))
        if not isinstance(request, dict):
            parser.error("expected one JSON object")
        if args.tool == "agent_batch":
            jobs = request.get("jobs")
            if (not isinstance(jobs, list) or not 1 <= len(jobs) <= 8
                    or not all(isinstance(job, dict) for job in jobs)):
                parser.error("expected 1 to 8 jobs")
        payload = json.dumps(request, allow_nan=False).encode("ascii") + b"\n"
    except (ValueError, RecursionError):
        parser.error("invalid UTF-8 JSON request")
    return subprocess.run([sys.executable, "-I", "-B", "-X", "utf8",
                           str(server), args.tool], input=payload, shell=False).returncode


if __name__ == "__main__":
    sys.exit(main())
