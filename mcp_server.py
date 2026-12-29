"""Thin zero-dependency stdio MCP server for MHW EFX Studio.

Exposes MHW EFX Studio's 17 deterministic Python VFX tools over MCP JSON-RPC 2.0
(stdin/stdout) so Antigravity, Claude Code, OpenCode, or any MCP client can
inspect, author, convert, preview, and validate MHW VFX without shell quoting
or throwaway scripts.

Run (works from both tools/mhw_efx_studio/ and installed Blender efx_editor/ folders):
  python tools/mhw_efx_studio/mcp_server.py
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
from studio.asset_index import (
    add_source,
    ensure_preview,
    get_stats,
    index_sources,
    list_sources,
    remove_source,
    render_contact_sheet,
    search_assets,
)
from studio.bone_catalog import MHW_BONE_PRESETS
from studio.catalog_inspector import EFX_ENTRY_RECIPES, PTBEHAVIOR_GOTCHAS, SHADER_GOTCHAS, inspect_mrl3, inspect_ptbehavior
from studio.dual_preview import render_fast_dual_preview
from studio.eevee_preview import render_eevee_dual_preview
from studio.inspectors import diff_efx, inspect_efx, inspect_epv3
from studio.patchers import patch_efx, patch_epv3, patch_mrl3, recolor_efx
from studio.tex_builder import BUILD_TEX_FORMATS, build_tex
from studio.timl_presets import CURVE_PRESETS, TIML_TRACKS, apply_preset_to_efx_file
from studio.uvs_builder import build_uvs
from studio.validator import validate_vfx_target

TOOLS = [
    {
        "name": "search_assets",
        "description": "Search indexed MHW VFX assets (.tex, .uvs, .mod3, .mrl3, .efx, .epv3, .img) with metadata filters and optional PNG contact sheet. Compact mode is on by default to save context tokens.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "kind": {"type": "string", "enum": ["tex", "img", "uvs", "mod3", "mrl3", "efx", "epv3"]},
                "source": {"type": "string"},
                "tag": {"type": "string", "enum": ["vanilla", "custom", "source", "reference"]},
                "query": {"type": "string"},
                "min_alpha": {"type": "number"},
                "max_alpha": {"type": "number"},
                "white_mask": {"type": "boolean"},
                "uv2_only": {"type": "boolean"},
                "shader": {"type": "string"},
                "has_attr": {"type": "string"},
                "limit": {"type": "integer", "default": 20},
                "offset": {"type": "integer", "default": 0},
                "compact": {"type": "boolean", "default": True},
                "contact_sheet": {"type": "string", "description": "Optional output PNG path for a visual contact sheet."},
                "cols": {"type": "integer", "default": 6},
            },
        },
    },
    {
        "name": "manage_index",
        "description": "Inspect index stats, list/add/remove asset source folders, run incremental re-index, or generate an on-demand preview thumbnail.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["stats", "list_sources", "add_source", "remove_source", "index", "preview"]},
                "name": {"type": "string"},
                "path": {"type": "string"},
                "tag": {"type": "string", "enum": ["vanilla", "custom", "source", "reference"], "default": "custom"},
                "mode": {"type": "string", "enum": ["folder", "chunk_vfx"], "default": "folder"},
                "include_images": {"type": "boolean", "default": True},
                "source_names": {"type": "array", "items": {"type": "string"}},
                "force": {"type": "boolean", "default": False},
                "asset_id": {"type": "integer"},
            },
            "required": ["action"],
        },
    },
    {
        "name": "list_presets",
        "description": "List curated MHW bone IDs, TIML track names, Hermite curve presets, and supported build_tex formats.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "validate_vfx",
        "description": "Run Cross-Asset VFX Validator on a .zip, nativePC/ folder, or single VFX file (checks MOD3 32B/UV2 & MRL3 pairing, UVS flags, TIML integrity, TEX PoT/mips/premul/sRGB, EFX/EPV3 paths, EPVSP).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "target": {"type": "string"},
                "strict": {"type": "boolean", "default": False},
                "chunk_root": {"type": "string"},
                "mod_root": {"type": "string"},
                "check_additive_premul": {"type": "boolean", "default": True},
            },
            "required": ["target"],
        },
    },
    {
        "name": "inspect_efx",
        "description": "Decode an .efx file into structured JSON: header, actions, entries (bones, blend mode, lifetimes, colors, paths, TIML curves). Compact overview by default; pass entries=[0,1] or include_fields=true for full fields.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "entries": {"type": "array", "items": {"type": "integer"}},
                "include_fields": {"type": "boolean", "default": False},
                "include_timl": {"type": "boolean", "default": True},
            },
            "required": ["path"],
        },
    },
    {
        "name": "inspect_epv3",
        "description": "Decode an .epv3 call table into groups, records (recordID, boneID, paths, transforms, colors), and trail links.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "group_id": {"type": "integer"},
            },
            "required": ["path"],
        },
    },
    {
        "name": "diff_efx",
        "description": "Compute a semantic field-by-field and TIML diff between two .efx files.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path_a": {"type": "string"},
                "path_b": {"type": "string"},
            },
            "required": ["path_a", "path_b"],
        },
    },
    {
        "name": "inspect_mrl3",
        "description": "Decode .mrl3 shaders, CB floats, alphaCoef, textures, and curated MHW VFX gotchas.",
        "inputSchema": {
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
        },
    },
    {
        "name": "inspect_ptbehavior",
        "description": "Decode PTBEHAVIOR blocks in an .efx file with named parameters and curated gotchas.",
        "inputSchema": {
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
        },
    },
    {
        "name": "patch_efx",
        "description": "Declaratively patch .efx attribute fields and/or remap internal asset paths (for cloning vanilla effects into private mod folders) with doubleBuffer recalculation and round-trip verification.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "efx_path": {"type": "string"},
                "out_path": {"type": "string"},
                "patches": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "entry": {},
                            "attr": {"type": "string"},
                            "set": {"type": "object"},
                        },
                        "required": ["attr", "set"],
                    },
                },
                "path_replacements": {"type": "object", "additionalProperties": {"type": "string"}},
            },
            "required": ["efx_path", "out_path"],
        },
    },
    {
        "name": "recolor_efx",
        "description": "Batch-recolor RGBA color fields across an .efx (luminance-preserving tint by default), optionally scaling brightness floats and clearing EPV color slot overrides.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "efx_path": {"type": "string"},
                "out_path": {"type": "string"},
                "target_rgb": {"type": "array", "items": {"type": "integer"}, "minItems": 3, "maxItems": 3},
                "preserve_alpha": {"type": "boolean", "default": True},
                "preserve_luma": {"type": "boolean", "default": True},
                "brightness_scale": {"type": "number", "default": 1.0},
                "entries": {"type": "array", "items": {"type": "integer"}},
                "clear_epv_slots": {"type": "boolean", "default": False},
            },
            "required": ["efx_path", "out_path", "target_rgb"],
        },
    },
    {
        "name": "patch_mrl3",
        "description": "In-place patch .mrl3 CB float/bool/uint parameters (e.g. fEmissiveMapFactor) and/or texture slot strings with round-trip verification.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "mrl3_path": {"type": "string"},
                "out_path": {"type": "string"},
                "params": {"type": "object"},
                "textures": {"type": "object", "additionalProperties": {"type": "string"}},
                "material_index": {"type": "integer"},
            },
            "required": ["mrl3_path", "out_path"],
        },
    },
    {
        "name": "patch_epv3",
        "description": "Declaratively update .epv3 records (paths, bone_id, position, rotation) and/or remap .efx path substrings with round-trip verification.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "epv_path": {"type": "string"},
                "out_path": {"type": "string"},
                "updates": {"type": "array", "items": {"type": "object"}},
                "path_replacements": {"type": "object", "additionalProperties": {"type": "string"}},
            },
            "required": ["epv_path", "out_path"],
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
        "name": "build_tex",
        "description": "Convert PNG/TGA/JPG into a verified MHW .tex with full mip chain, exact header flags, and optional alpha premultiplication for additive VFX.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "input_image": {"type": "string"},
                "out_tex": {"type": "string"},
                "format": {"type": "string", "enum": sorted(BUILD_TEX_FORMATS), "default": "BC7_SRGB"},
                "premul_alpha": {"type": "boolean", "default": False},
                "resize_pot": {"type": "boolean", "default": False},
                "mips": {"type": "integer", "default": 0},
                "verify_decode": {"type": "boolean", "default": True},
            },
            "required": ["input_image", "out_tex"],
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
        "description": "Render Daylight + Dark preview PNG (mode='fast' for .efx or 'eevee' for .mod3; eevee supports angles=3 Front/Side/Top turntable).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "target": {"type": "string"},
                "out_png": {"type": "string"},
                "mode": {"type": "string", "enum": ["fast", "eevee"], "default": "fast"},
                "frames": {"type": "integer", "default": 48},
                "angles": {"type": "integer", "enum": [1, 3], "default": 1},
                "mod_root": {"type": "string"},
                "chunk_root": {"type": "string"},
            },
            "required": ["target", "out_png"],
        },
    },
]


def dispatch_tool(name: str, args: dict[str, Any]) -> Any:
    if name == "search_assets":
        res = search_assets(
            kind=args.get("kind"),
            source=args.get("source"),
            tag=args.get("tag"),
            query=args.get("query"),
            min_alpha=args.get("min_alpha"),
            max_alpha=args.get("max_alpha"),
            white_mask=args.get("white_mask"),
            uv2_only=bool(args.get("uv2_only", False)),
            shader=args.get("shader"),
            has_attr=args.get("has_attr"),
            limit=int(args.get("limit", 20)),
            offset=int(args.get("offset", 0)),
        )
        if args.get("contact_sheet"):
            out = render_contact_sheet(
                res["items"],
                args["contact_sheet"],
                cols=int(args.get("cols", 6)),
                title=f"MHW EFX Studio - {args.get('kind') or 'ALL'} {args.get('query') or ''}".strip(),
            )
            res["contact_sheet"] = str(out.resolve())
        if args.get("compact", True):
            res["items"] = [
                {
                    "id": it["id"],
                    "kind": it["kind"],
                    "tag": it["tag"],
                    "source": it["source"],
                    "name": it["name"],
                    "game_path": it["game_path"],
                    "summary": it.get("summary", ""),
                    "thumb_path": it.get("thumb_path", ""),
                }
                for it in res["items"]
            ]
        return res

    if name == "manage_index":
        act = args["action"]
        if act == "stats":
            return get_stats()
        if act == "list_sources":
            return {"sources": list_sources()}
        if act == "add_source":
            return add_source(
                args["name"],
                args["path"],
                tag=args.get("tag", "custom"),
                mode=args.get("mode", "folder"),
                include_images=bool(args.get("include_images", True)),
            )
        if act == "remove_source":
            return remove_source(args["name"])
        if act == "index":
            return index_sources(
                source_names=args.get("source_names"),
                force=bool(args.get("force", False)),
            )
        if act == "preview":
            aid = int(args["asset_id"])
            return {"asset_id": aid, "thumb_path": ensure_preview(aid)}
        raise ValueError(f"Unknown manage_index action: {act!r}")

    if name == "list_presets":
        return {
            "bones": [{"jointNo": bid, "label": lbl, "description": desc} for bid, lbl, desc in MHW_BONE_PRESETS],
            "timl_tracks": sorted(TIML_TRACKS),
            "curve_presets": {k: {"label": v["label"], "description": v["description"]} for k, v in CURVE_PRESETS.items()},
            "tex_formats": sorted(BUILD_TEX_FORMATS),
            "entry_recipes": EFX_ENTRY_RECIPES,
            "shader_recipes": SHADER_GOTCHAS,
            "ptbehavior_recipes": PTBEHAVIOR_GOTCHAS,
        }

    if name == "validate_vfx":
        return validate_vfx_target(
            args["target"],
            strict=bool(args.get("strict", False)),
            chunk_root=args.get("chunk_root"),
            mod_root=args.get("mod_root"),
            check_additive_premul=bool(args.get("check_additive_premul", True)),
        )

    if name == "inspect_efx":
        return inspect_efx(
            args["path"],
            entries=args.get("entries"),
            include_fields=bool(args.get("include_fields", False)),
            include_timl=bool(args.get("include_timl", True)),
        )

    if name == "inspect_epv3":
        return inspect_epv3(args["path"], group_id=args.get("group_id"))

    if name == "diff_efx":
        return diff_efx(args["path_a"], args["path_b"])

    if name == "inspect_mrl3":
        return inspect_mrl3(args["path"])

    if name == "inspect_ptbehavior":
        return inspect_ptbehavior(args["path"])

    if name == "patch_efx":
        return patch_efx(
            args["efx_path"],
            args["out_path"],
            patches=args.get("patches"),
            path_replacements=args.get("path_replacements"),
        )

    if name == "recolor_efx":
        return recolor_efx(
            args["efx_path"],
            args["out_path"],
            target_rgb=args["target_rgb"],
            preserve_alpha=bool(args.get("preserve_alpha", True)),
            preserve_luma=bool(args.get("preserve_luma", True)),
            brightness_scale=float(args.get("brightness_scale", 1.0)),
            entries=args.get("entries"),
            clear_epv_slots=bool(args.get("clear_epv_slots", False)),
        )

    if name == "patch_mrl3":
        return patch_mrl3(
            args["mrl3_path"],
            args["out_path"],
            params=args.get("params"),
            textures=args.get("textures"),
            material_index=args.get("material_index"),
        )

    if name == "patch_epv3":
        return patch_epv3(
            args["epv_path"],
            args["out_path"],
            updates=args.get("updates"),
            path_replacements=args.get("path_replacements"),
        )

    if name == "build_uvs":
        return build_uvs(
            args["out_path"],
            tex_path=args["tex_path"],
            cols=int(args.get("cols", 1)),
            rows=int(args.get("rows", 1)),
            frame_count=args.get("frame_count"),
            inset=float(args.get("inset", 0.0)),
        )

    if name == "build_tex":
        return build_tex(
            args["input_image"],
            args["out_tex"],
            fmt=str(args.get("format", "BC7_SRGB")),
            premul_alpha=bool(args.get("premul_alpha", False)),
            resize_pot=bool(args.get("resize_pot", False)),
            mips=int(args.get("mips", 0)),
            verify_decode=bool(args.get("verify_decode", True)),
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
            return render_eevee_dual_preview(
                args["target"],
                args["out_png"],
                mod_root=args.get("mod_root"),
                chunk_root=args.get("chunk_root"),
                angles=int(args.get("angles", 1)),
            )
        return render_fast_dual_preview(
            args["target"],
            args["out_png"],
            frames=int(args.get("frames", 48)),
            mod_root=args.get("mod_root"),
            chunk_root=args.get("chunk_root"),
        )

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
