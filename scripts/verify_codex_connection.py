"""Probe the configured server through Codex app-server without creating a chat."""
import argparse
from collections import deque
import json
import queue
import shutil
import subprocess
import threading
import time
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--server", default="gene9660")
    parser.add_argument("--codex-executable")
    parser.add_argument("--timeout", type=int, default=90)
    args = parser.parse_args()
    config_path = Path.home() / ".codex" / "config.toml"
    config = tomllib.loads(config_path.read_text(encoding="utf-8"))
    if args.server not in config.get("mcp_servers", {}):
        raise RuntimeError("MCP server is not registered in Codex")
    command = [args.codex_executable or shutil.which("codex") or "codex", "app-server"]
    # Avoid starting unrelated MCP servers in this isolated verification process.
    for name in config.get("mcp_servers", {}):
        if name != args.server:
            command += ["-c", f"mcp_servers.{name}.enabled=false"]
    process = subprocess.Popen(command, cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, text=True, encoding="utf-8",
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    incoming = queue.Queue()
    def collect():
        for line in process.stdout:
            try:
                incoming.put(json.loads(line))
            except json.JSONDecodeError:
                continue
    threading.Thread(target=collect, daemon=True).start()
    diagnostics = deque(maxlen=6)
    def collect_errors():
        for line in process.stderr:
            diagnostics.append(line.strip())
    threading.Thread(target=collect_errors, daemon=True).start()
    def send(message):
        process.stdin.write(json.dumps(message) + "\n")
        process.stdin.flush()
    def response(identity):
        deadline = time.monotonic() + args.timeout
        while time.monotonic() < deadline:
            try:
                message = incoming.get(timeout=min(2, max(.01, deadline-time.monotonic())))
            except queue.Empty:
                if process.poll() is not None:
                    raise RuntimeError("Codex app-server exited before discovery completed: " + " | ".join(diagnostics))
                continue
            if message.get("id") == identity:
                if "error" in message:
                    raise RuntimeError(json.dumps(message["error"]))
                return message["result"]
        raise TimeoutError("Codex MCP discovery timed out")
    try:
        send({"id": 1, "method": "initialize", "params": {
            "clientInfo": {"name": "pcr_mhs_verifier", "title": "PCR MCP verifier", "version": "0.4.0"},
            "capabilities": {"experimentalApi": True}}})
        response(1)
        send({"method": "initialized", "params": {}})
        send({"id": 2, "method": "mcpServerStatus/list", "params": {"detail": "full", "limit": 100}})
        servers = response(2).get("data", [])
        target = next((s for s in servers if s.get("name") == args.server), None)
        if not target:
            raise RuntimeError("Codex did not discover the registered MCP server")
        tools = target.get("tools", {})
        if not tools:
            raise RuntimeError("Codex connected but did not discover any tools")
        report = {"server": args.server, "codex_connected": True,
                  "tool_names": sorted(tools) if isinstance(tools, dict) else [t.get("name") for t in tools],
                  "resource_count": len(target.get("resources", [])),
                  "hardware_connected": False, "verification": "codex_app_server_discovery"}
        output = ROOT / "runtime" / "codex_connection.json"
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(report, ensure_ascii=False, indent=2))
    finally:
        process.stdin.close()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.terminate()
            process.wait(timeout=5)


if __name__ == "__main__":
    main()
