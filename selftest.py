"""Selftest del servidor MCP de GIMP."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

SERVER = Path(__file__).resolve().parent / "server.py"
PYTHON = sys.executable


class MCPError(RuntimeError):
    pass


class GimpClient:
    def __init__(self) -> None:
        env = dict(os.environ)
        env["GIMP_MCP_WORKSPACE"] = str(Path.home() / "gimp-mcp-workspace")
        self._proc = subprocess.Popen(
            [PYTHON, str(SERVER)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            bufsize=0,
        )
        self._next_id = 0

    def _next(self) -> int:
        self._next_id += 1
        return self._next_id

    def _send(self, payload: dict) -> None:
        assert self._proc.stdin
        self._proc.stdin.write((json.dumps(payload) + "\n").encode("utf-8"))
        self._proc.stdin.flush()

    def _recv(self) -> dict:
        assert self._proc.stdout
        line = self._proc.stdout.readline()
        if not line:
            raise MCPError("servidor cerró la conexión")
        return json.loads(line.decode("utf-8"))

    def call(self, method: str, params: dict | None = None, expect_id: bool = True) -> dict:
        pid = self._next() if expect_id else None
        self._send({"jsonrpc": "2.0", "method": method, "params": params or {}, "id": pid})
        resp = self._recv()
        if expect_id and resp.get("id") != pid:
            raise MCPError(f"id mismatch: esperaba {pid}, obtuvo {resp.get('id')}")
        if "error" in resp:
            raise MCPError(json.dumps(resp["error"]))
        return resp.get("result", {})

    def close(self) -> None:
        if self._proc.stdin:
            self._proc.stdin.close()
        try:
            self._proc.wait(timeout=10)
        except Exception:
            self._proc.kill()


def main() -> None:
    client = GimpClient()
    passed = 0
    failed = 0

    def check(name: str, cond: bool, detail: str = "") -> None:
        nonlocal passed, failed
        status = "ok" if cond else "FAIL"
        print(f"  {status}  {name}" + (f" — {detail}" if detail else ""))
        if cond:
            passed += 1
        else:
            failed += 1

    try:
        r = client.call("initialize", {
            "protocolVersion": "2024-11-05",
            "capabilities": {},
            "clientInfo": {"name": "gimp-selftest", "version": "1"},
        })
        check("initialize", isinstance(r, dict) and "protocolVersion" in r, str(r)[:80])

        r = client.call("tools/list")
        tools = r.get("tools", []) if isinstance(r, dict) else []
        names = [t["name"] for t in tools] if isinstance(tools, list) else []
        check("tools/list exposes tools", len(tools) > 0, str(names))
        check("gimp_new_image exposed", "gimp_new_image" in names, str(names))
        check("gimp_import_png exposed", "gimp_import_png" in names, str(names))
        check("gimp_export_png exposed", "gimp_export_png" in names, str(names))

        # Crear imagen nueva
        r = client.call("tools/call", {
            "name": "gimp_new_image",
            "arguments": {"name": "selftest", "width": 400, "height": 300},
        })
        check("gimp_new_image ok", isinstance(r, dict), str(r)[:120])

        # Exportar a PNG
        out_png = str(Path.home() / "gimp-mcp-workspace" / "selftest.png")
        r = client.call("tools/call", {
            "name": "gimp_export_png",
            "arguments": {"name": "selftest", "path": out_png},
        })
        check("gimp_export_png ok", isinstance(r, dict), str(r)[:120])
        check("PNG generado", Path(out_png).exists(), out_png)

    except MCPError as exc:
        print("MCPError:", exc)
        failed += 1
    finally:
        client.close()

    print(f"\npassed: {passed}  failed: {failed}")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
