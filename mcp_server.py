"""Thin zero-dependency stdio MCP server for MHW EFX Studio.

Exposes MHW EFX Studio's deterministic Python tools over MCP JSON-RPC 2.0
(stdin/stdout) so Antigravity, Claude Code, or any MCP client can invoke them.

Run:
  PYTHONPATH=tools python tools/mhw_efx_studio/mcp_server.py
"""

from __future__ import annotations

import json
import pathlib
import sys
from typing import Any

_STUDIO_DIR = str(pathlib.Path(__file__).resolve().parent)
if _STUDIO_DIR not in sys.path:
    sys.path.insert(0, _STUDIO_DIR)

from studio import __version__
from studio.asset_index import search_assets
from studio.catalog_inspector import inspect_mrl3, inspect_ptbehavior
from studio.dual_preview import render_fast_dual_preview
from studio.eevee_preview import render_eevee_dual_preview
from studio.timl_presets import apply_preset_to_efx_file
from studio.uvs_builder import build_uvs
from studio.validator import validate_vfx_target

TOOLS = [
    {
        "name": "search_assets",
        "description": "Search indexed MHW VFX assets (.tex, .uvs, .mod3, .mrl3, .efx, .epv3) with metadata filters.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "kind": {"type": "string", "enum": ["tex", "img", "uvs", "mod3", "mrl3", "efx", "epv3"]},
                "tag": {"type": "string", "enum": ["vanilla", "custom", "source", "reference"]},
                "query": {"type": "string"},
                "white_mask": {"type": "boolean"},
                "uv2_only": {"type": "boolean"},
                "shader": {"type": "string"},
                "has_attr": {"type": "string"},
                "limit": {"type": "integer", "default": 20},
            },
        },
    },
    {
        "name": "validate_vfx",
        "description": "Run Cross-Asset VFX Validator on a .zip, nativePC/ folder, or single VFX file.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "target": {"type": "string"},
                "strict": {"type": "boolean", "default": False},
            },
            "required": ["target"],
        },
    },
    {
        "name": "inspect_mrl3",
        "description": "Decode .mrl3 shaders, CB floats, alphaCoef, and curated MHW VFX gotchas.",
        "inputSchema": {
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
        },
    },
    {
        "name": "inspect_ptbehavior",
        "description": "Decode PTBEHAVIOR blocks in an .efx file with named parameters and gotchas.",
        "inputSchema": {
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
        },
    },
    {
        "name": "build_uvs",
        "description": "Build a verified .uvs flipbook/still with UVSString.type=1 and UVSGroup.dynamic=4.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "out_path": {"type": "string"},
                "tex_path": {"type": "string"},
                "cols": {"type": "integer", "default": 1},
                "rows": {"type": "integer", "default": 1},
                "frame_count": {"type": "integer"},
                "inset": {"type": "number", "default": 0.0},
            },
            "required": ["out_path", "tex_path"],
        },
    },
    {
        "name": "apply_timl_preset",
        "description": "Apply a named Hermite TIML curve preset to an .efx entry.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "efx_path": {"type": "string"},
                "out_path": {"type": "string"},
                "entry_index": {"type": "integer"},
                "track_name": {"type": "string"},
                "preset_name": {"type": "string"},
                "duration": {"type": "number", "default": 30.0},
                "scale": {"type": "number", "default": 1.0},
                "slot": {"type": "integer", "default": 1},
            },
            "required": ["efx_path", "out_path", "entry_index", "track_name", "preset_name"],
        },
    },
    {
        "name": "render_dual_preview",
        "description": "Render side-by-side Daylight + Dark preview PNG (mode='fast' for .efx or 'eevee' for .mod3).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "target": {"type": "string"},
                "out_png": {"type": "string"},
                "mode": {"type": "string", "enum": ["fast", "eevee"], "default": "fast"},
                "mod_root": {"type": "string"},
            },
            "required": ["target", "out_png"],
        },
    },
]


def dispatch_tool(name: str, args: dict[str, Any]) -> Any:
    if name == "search_assets":
        return search_assets(
            kind=args.get("kind"),
            tag=args.get("tag"),
            query=args.get("query"),
            white_mask=args.get("white_mask"),
            uv2_only=bool(args.get("uv2_only", False)),
            shader=args.get("shader"),
            has_attr=args.get("has_attr"),
            limit=int(args.get("limit", 20)),
        )
    if name == "validate_vfx":
        return validate_vfx_target(args["target"], strict=bool(args.get("strict", False)))
    if name == "inspect_mrl3":
        return inspect_mrl3(args["path"])
    if name == "inspect_ptbehavior":
        return inspect_ptbehavior(args["path"])
    if name == "build_uvs":
        return build_uvs(
            args["out_path"],
            tex_path=args["tex_path"],
            cols=int(args.get("cols", 1)),
            rows=int(args.get("rows", 1)),
            frame_count=args.get("frame_count"),
            inset=float(args.get("inset", 0.0)),
        )
    if name == "apply_timl_preset":
        return apply_preset_to_efx_file(
            args["efx_path"],
            args["out_path"],
            entry_index=int(args["entry_index"]),
            track_name=args["track_name"],
            preset_name=args["preset_name"],
            duration=float(args.get("duration", 30.0)),
            scale=float(args.get("scale", 1.0)),
            slot=int(args.get("slot", 1)),
        )
    if name == "render_dual_preview":
        mode = args.get("mode", "fast")
        if mode == "eevee":
            return render_eevee_dual_preview(args["target"], args["out_png"], mod_root=args.get("mod_root"))
        return render_fast_dual_preview(args["target"], args["out_png"], mod_root=args.get("mod_root"))
    raise ValueError(f"Unknown tool: {name}")


def handle_request(req: dict[str, Any]) -> dict[str, Any] | None:
    method = str(req.get("method") or "")
    has_id = "id" in req
    req_id = req.get("id")
    # Per JSON-RPC 2.0 / MCP spec, notifications never receive a response
    if not has_id or method.startswith("notifications/"):
        return None
    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}
    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "mhw-efx-studio", "version": __version__},
            },
        }
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}}
    if method == "tools/call":
        params = req.get("params") or {}
        tname = params.get("name", "")
        targs = params.get("arguments") or {}
        try:
            res = dispatch_tool(tname, targs)
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(res, ensure_ascii=False)}],
                    "isError": False,
                },
            }
        except Exception as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": f"{type(exc).__name__}: {exc}"}],
                    "isError": True,
                },
            }
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def main() -> int:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            continue
        resp = handle_request(req)
        if resp is not None:
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
