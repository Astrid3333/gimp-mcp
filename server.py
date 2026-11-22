"""Servidor MCP de GIMP sobre stdio.

Permite operar GIMP desde línea de comandos mediante JSON-RPC (protocolo MCP).
Está pensado para automatizar el flujo de creación de fuentes tipográficas:
el usuario dibuja las letras en la interfaz gráfica de GIMP y este servidor
se encarga de exportarlas a PNG y gestionar los archivos intermedios.

Cada imagen se guarda como XCF temporal en el workspace para poder encadenar
operaciones entre llamadas.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

WORKSPACE = Path(
    os.environ.get("GIMP_MCP_WORKSPACE", str(Path.home() / "gimp-mcp-workspace"))
)
WORKSPACE.mkdir(parents=True, exist_ok=True)

_GIMP_ENV = dict(os.environ)


# ---------------------------------------------------------------------------
# Script-Fu helpers
# ---------------------------------------------------------------------------

def _scheme_string(s: str) -> str:
    """Escapa una cadena para usarla como literal string en Scheme."""
    escaped = s.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _new_image_script(name: str, width: int, height: int) -> str:
    return f"""
(define (gimp-mcp-new-image)
  (let* (
    (image (car (gimp-image-new {width} {height} 0)))
    (layer (car (gimp-layer-new image {width} {height} 1 "background" 100 0)))
  )
    (gimp-image-add-layer image layer 0)
    (gimp-xcf-save 1 image layer {_scheme_string(str(WORKSPACE / (name + ".xcf")))} {_scheme_string(str(WORKSPACE / (name + ".xcf")))})
    (gimp-image-delete image)
    "ok"))
(gimp-mcp-new-image)
(gimp-quit 0)
"""


def _import_png_script(png_path: str, name: str) -> str:
    return f"""
(define (gimp-mcp-import-png)
  (let* (
    (image (car (gimp-file-png-load 1 {_scheme_string(png_path)} {_scheme_string(png_path)})))
    (layer (car (gimp-image-get-active-layer image)))
  )
    (gimp-xcf-save 1 image layer {_scheme_string(str(WORKSPACE / (name + ".xcf")))} {_scheme_string(str(WORKSPACE / (name + ".xcf")))})
    (gimp-image-delete image)
    "ok"))
(gimp-mcp-import-png)
(gimp-quit 0)
"""


def _export_png_script(xcf_path: str, png_path: str) -> str:
    return f"""
(define (gimp-mcp-export-png)
  (let* (
    (image (car (gimp-xcf-load 1 {_scheme_string(xcf_path)} {_scheme_string(xcf_path)})))
    (layer (car (gimp-image-get-active-layer image)))
  )
    (gimp-file-save 1 image layer {_scheme_string(png_path)} {_scheme_string(png_path)})
    (gimp-image-delete image)
    "ok"))
(gimp-mcp-export-png)
(gimp-quit 0)
"""


def _run_gimp(script: str) -> dict[str, Any]:
    """Ejecuta un script Script-Fu en GIMP batch mode mediante xvfb-run."""
    with tempfile.NamedTemporaryFile(
        mode="w", suffix=".scm", delete=False, dir=str(WORKSPACE)
    ) as fh:
        fh.write(script)
        tmp_path = fh.name
    try:
        load_cmd = f'(load "{tmp_path}")'
        bash_cmd = f"xvfb-run -a gimp -i --no-splash -b '{load_cmd}'"
        proc = subprocess.run(
            ["bash", "-c", bash_cmd],
            capture_output=True,
            env=_GIMP_ENV,
            timeout=120,
        )
        return {
            "returncode": proc.returncode,
            "stdout": proc.stdout.decode("utf-8", "replace"),
            "stderr": proc.stderr.decode("utf-8", "replace"),
            "ok": proc.returncode == 0,
        }
    finally:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass


# ---------------------------------------------------------------------------
# MCP server
# ---------------------------------------------------------------------------

TOOLS = [
    {
        "name": "gimp_new_image",
        "description": "Crea una imagen nueva en blanco y la guarda como XCF temporal.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Nombre/handle de la imagen."},
                "width": {"type": "integer", "description": "Ancho en píxeles.", "default": 800},
                "height": {"type": "integer", "description": "Alto en píxeles.", "default": 600},
            },
            "required": ["name"],
        },
    },
    {
        "name": "gimp_import_png",
        "description": "Importa un PNG existente como imagen GIMP (guarda como XCF temporal).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Nombre/handle para la imagen importada."},
                "path": {"type": "string", "description": "Ruta del archivo PNG de entrada."},
            },
            "required": ["name", "path"],
        },
    },
    {
        "name": "gimp_export_png",
        "description": "Exporta una imagen GIMP (por handle) a archivo PNG.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Handle de la imagen."},
                "path": {"type": "string", "description": "Ruta de salida PNG."},
            },
            "required": ["name", "path"],
        },
    },
    {
        "name": "gimp_list_procedures",
        "description": "Lista los procedimientos disponibles en GIMP (útil para explorar la API).",
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
]


def _handle_initialize(params: dict) -> dict:
    return {
        "protocolVersion": "2024-11-05",
        "capabilities": {"tools": {}},
        "serverInfo": {"name": "gimp-mcp", "version": "1.0.0"},
    }


def _handle_list_tools() -> dict:
    return {"tools": TOOLS}


def _handle_call_tool(name: str, args: dict) -> dict:
    if name == "gimp_new_image":
        img_name = args["name"]
        width = int(args.get("width", 800))
        height = int(args.get("height", 600))
        result = _run_gimp(_new_image_script(img_name, width, height))
        return {
            "text": json.dumps(
                {"name": img_name, "width": width, "height": height, "gimp": result},
                ensure_ascii=False,
            )
        }

    if name == "gimp_import_png":
        img_name = args["name"]
        png_path = args["path"]
        if not os.path.exists(png_path):
            return {"text": json.dumps({"error": f"PNG no encontrado: {png_path}"}, ensure_ascii=False)}
        result = _run_gimp(_import_png_script(png_path, img_name))
        return {
            "text": json.dumps(
                {"name": img_name, "source": png_path, "gimp": result},
                ensure_ascii=False,
            )
        }

    if name == "gimp_export_png":
        img_name = args["name"]
        xcf_path = WORKSPACE / (img_name + ".xcf")
        if not xcf_path.exists():
            return {"text": json.dumps({"error": f"imagen no encontrada: {img_name}"}, ensure_ascii=False)}
        png_path = args["path"]
        result = _run_gimp(_export_png_script(str(xcf_path), png_path))
        return {
            "text": json.dumps(
                {"name": img_name, "path": png_path, "gimp": result},
                ensure_ascii=False,
            )
        }

    if name == "gimp_list_procedures":
        # gimp-procedural-db-query en GIMP 2.10 tiene firma compleja;
        # devolvemos un mensaje informativo en su lugar.
        return {
            "text": json.dumps(
                {
                    "note": "gimp-procedural-db-query tiene firma compleja en GIMP 2.10. Use la consola de Script-Fu de GIMP para explorar procedimientos.",
                    "tools_available": [t["name"] for t in TOOLS],
                },
                ensure_ascii=False,
            )
        }

    return {"text": json.dumps({"error": f"herramienta desconocida: {name}"}, ensure_ascii=False)}


def _read_line() -> str | None:
    line = sys.stdin.readline()
    if not line:
        return None
    return line.strip()


def main() -> None:
    while True:
        line = _read_line()
        if line is None:
            break
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue

        method = msg.get("method")
        params = msg.get("params", {}) or {}
        msg_id = msg.get("id")

        if method == "initialize":
            response = {"jsonrpc": "2.0", "id": msg_id, "result": _handle_initialize(params)}
        elif method == "notifications/initialized":
            continue
        elif method == "tools/list":
            response = {"jsonrpc": "2.0", "id": msg_id, "result": _handle_list_tools()}
        elif method == "tools/call":
            tool_name = params.get("name")
            tool_args = params.get("arguments", {}) or {}
            result = _handle_call_tool(tool_name, tool_args)
            response = {"jsonrpc": "2.0", "id": msg_id, "result": result}
        else:
            response = {
                "jsonrpc": "2.0",
                "id": msg_id,
                "error": {"code": -32601, "message": f"método no encontrado: {method}"},
            }

        sys.stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
