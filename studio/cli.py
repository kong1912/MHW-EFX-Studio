"""Deterministic JSON-in / JSON-out CLI for MHW EFX Studio.

Usage:
  PYTHONPATH=tools python -m mhw_efx_studio index [--source NAME] [--force]
  PYTHONPATH=tools python -m mhw_efx_studio sources list|add|remove ...
  PYTHONPATH=tools python -m mhw_efx_studio search [--kind ...] [--query ...] [--compact] [--contact-sheet out.png]
  PYTHONPATH=tools python -m mhw_efx_studio stats
  PYTHONPATH=tools python -m mhw_efx_studio preview <asset_id>
  PYTHONPATH=tools python -m mhw_efx_studio validate <target> [--strict] [--mod-root DIR]
  PYTHONPATH=tools python -m mhw_efx_studio inspect-efx|inspect-epv3|inspect-mrl3|inspect-ptbehavior|diff-efx ...
  PYTHONPATH=tools python -m mhw_efx_studio patch-efx|recolor-efx|patch-mrl3|patch-epv3|build-uvs|build-tex|apply-timl-preset ...
  PYTHONPATH=tools python -m mhw_efx_studio preview-dual <target> <out.png> [--mode fast|eevee] [--angles 1|3]
"""

from __future__ import annotations

import argparse
import json
import pathlib
import sys

from . import __version__
from .asset_index import (
    add_source,
    ensure_preview,
    get_stats,
    index_sources,
    list_sources,
    remove_source,
    render_contact_sheet,
    search_assets,
)
from .bone_catalog import MHW_BONE_PRESETS
from .catalog_inspector import EFX_ENTRY_RECIPES, PTBEHAVIOR_GOTCHAS, SHADER_GOTCHAS, inspect_mrl3, inspect_ptbehavior
from .dual_preview import render_fast_dual_preview
from .eevee_preview import render_eevee_dual_preview
from .inspectors import diff_efx, inspect_efx, inspect_epv3
from .patchers import patch_efx, patch_epv3, patch_mrl3, recolor_efx
from .paths import STUDIO_ROOT
from .tex_builder import BUILD_TEX_FORMATS, build_tex
from .timl_presets import CURVE_PRESETS, TIML_TRACKS, apply_preset_to_efx_file
from .uvs_builder import build_uvs
from .validator import validate_vfx_target


def _dump(obj: object) -> None:
    print(json.dumps(obj, indent=2, ensure_ascii=False))


def _parse_kv_remaps(items: list[str] | None) -> dict[str, str] | None:
    if not items:
        return None
    out: dict[str, str] = {}
    for raw in items:
        if "=" not in raw:
            raise ValueError(f"Expected OLD=NEW remap syntax, got {raw!r}")
        k, v = raw.split("=", 1)
        out[k] = v
    return out


def _parse_int_csv(val: str | None) -> list[int] | None:
    if not val:
        return None
    return [int(x.strip()) for x in val.split(",") if x.strip()]


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="mhw_efx_studio",
        description=f"MHW EFX Studio ({__version__}) — deterministic MHW VFX asset & AI-agent tools.",
    )
    p.add_argument("--db", type=pathlib.Path, default=None, help="Override SQLite index path.")
    sub = p.add_subparsers(dest="cmd", required=True)

    # sources
    ps = sub.add_parser("sources", help="Manage indexed asset roots.")
    ssub = ps.add_subparsers(dest="subcmd", required=True)
    ssub.add_parser("list", help="List registered source roots.")
    pa = ssub.add_parser("add", help="Register a named source root.")
    pa.add_argument("name")
    pa.add_argument("path")
    pa.add_argument("--tag", default="custom", choices=("vanilla", "custom", "source", "reference"))
    pa.add_argument("--mode", default="folder", choices=("folder", "chunk_vfx"))
    pa.add_argument("--no-images", action="store_true", help="Do not index .png/.jpg/.tga files.")
    pr = ssub.add_parser("remove", help="Remove a source root and its indexed assets.")
    pr.add_argument("name")

    # index
    pi = sub.add_parser("index", help="Scan sources into the SQLite index and build thumbnails.")
    pi.add_argument("--source", action="append", default=None, help="Only index named source(s).")
    pi.add_argument("--force", action="store_true", help="Re-index all files ignoring mtime cache.")
    pi.add_argument("--skip-thumbs", action="store_true", help="Skip thumbnail generation.")
    pi.add_argument("--workers", type=int, default=None, help="Parallel workers for .efx parsing.")

    # stats
    sub.add_parser("stats", help="Print index summary counts.")

    # search
    pq = sub.add_parser("search", help="Search indexed MHW VFX assets.")
    pq.add_argument("--kind", choices=("tex", "img", "uvs", "mod3", "mrl3", "efx", "epv3"), default=None)
    pq.add_argument("--source", default=None)
    pq.add_argument("--tag", choices=("vanilla", "custom", "source", "reference"), default=None)
    pq.add_argument("--query", "-q", default=None, help="Space-separated search terms.")
    pq.add_argument("--min-alpha", type=float, default=None)
    pq.add_argument("--max-alpha", type=float, default=None)
    pq.add_argument("--white-mask", action="store_true", default=None)
    pq.add_argument("--uv2-only", action="store_true", default=False)
    pq.add_argument("--shader", default=None, help="Filter .mrl3 by shader name (e.g. VFX_EmissiveFog_Mt).")
    pq.add_argument("--has-attr", default=None, help="Filter .efx by attribute name (e.g. RIBBONBLADE).")
    pq.add_argument("--limit", type=int, default=30)
    pq.add_argument("--offset", type=int, default=0)
    pq.add_argument("--compact", action="store_true", help="Omit bulky meta_json from items (token-friendly).")
    pq.add_argument("--contact-sheet", type=pathlib.Path, default=None, help="Write PNG contact sheet.")
    pq.add_argument("--cols", type=int, default=6)

    # preview
    pp = sub.add_parser("preview", help="Generate/fetch on-demand thumbnail for an asset ID.")
    pp.add_argument("asset_id", type=int)

    # validate
    pv = sub.add_parser("validate", help="Cross-asset VFX validator for a .zip, nativePC dir, or VFX file.")
    pv.add_argument("target", type=pathlib.Path)
    pv.add_argument("--strict", action="store_true", help="Promote context-dependent warnings to FAIL.")
    pv.add_argument("--chunk-root", type=pathlib.Path, default=None, help="Override vanilla chunk_combined root.")
    pv.add_argument("--mod-root", type=pathlib.Path, default=None, help="Optional mod nativePC/ folder when validating a single file.")
    pv.add_argument("--no-premul-check", action="store_true", help="Skip decoding additive .tex for premultiply check.")

    # inspectors & diff
    pm = sub.add_parser("inspect-mrl3", help="Inspect .mrl3 shaders, CB floats, alphaCoef, and VFX gotchas.")
    pm.add_argument("path", type=pathlib.Path)

    pb = sub.add_parser("inspect-ptbehavior", help="Decode PTBEHAVIOR blocks in an .efx with named params and gotchas.")
    pb.add_argument("path", type=pathlib.Path)

    pefx = sub.add_parser("inspect-efx", help="Inspect .efx entries, attributes, colors, bones, paths, and TIML curves.")
    pefx.add_argument("path", type=pathlib.Path)
    pefx.add_argument("--entries", default=None, help="Comma-separated entry indices (e.g. 0,2) to inspect in full.")
    pefx.add_argument("--full", action="store_true", help="Include full decoded fields for all entries.")
    pefx.add_argument("--no-timl", action="store_true", help="Skip decoding TIML tracks.")

    pepv = sub.add_parser("inspect-epv3", help="Inspect .epv3 groups, records, bones, paths, colors, and trails.")
    pepv.add_argument("path", type=pathlib.Path)
    pepv.add_argument("--group", type=int, default=None, help="Only inspect a specific groupID.")

    pdiff = sub.add_parser("diff-efx", help="Semantic field-by-field diff between two .efx files.")
    pdiff.add_argument("path_a", type=pathlib.Path)
    pdiff.add_argument("path_b", type=pathlib.Path)

    # declarative patchers & builders
    ppefx = sub.add_parser("patch-efx", help="Declaratively patch fields and/or remap paths inside an .efx.")
    ppefx.add_argument("efx_path", type=pathlib.Path)
    ppefx.add_argument("out_path", type=pathlib.Path)
    ppefx.add_argument("--patches", default=None, help="JSON list of {entry, attr, set} patch objects.")
    ppefx.add_argument("--remap", action="append", default=None, help="Substring path replacement OLD=NEW (repeatable).")

    prec = sub.add_parser("recolor-efx", help="Batch-recolor RGBA fields and optional brightness/EPV slots in an .efx.")
    prec.add_argument("efx_path", type=pathlib.Path)
    prec.add_argument("out_path", type=pathlib.Path)
    prec.add_argument("--rgb", required=True, help="Target RGB as R,G,B (0..255, e.g. 60,180,255).")
    prec.add_argument("--brightness", type=float, default=1.0, help="Multiplier for brightness/emissive floats.")
    prec.add_argument("--entries", default=None, help="Comma-separated entry indices to recolor (default all).")
    prec.add_argument("--no-luma", action="store_true", help="Flat replace RGB instead of luminance-preserving tint.")
    prec.add_argument("--clear-epv-slots", action="store_true", help="Zero out EPV color slot overrides.")

    ppmrl = sub.add_parser("patch-mrl3", help="Patch CB floats/bools/uints and/or texture strings in an .mrl3.")
    ppmrl.add_argument("mrl3_path", type=pathlib.Path)
    ppmrl.add_argument("out_path", type=pathlib.Path)
    ppmrl.add_argument("--params", default=None, help="JSON dict of {field_name: value} CB patches.")
    ppmrl.add_argument("--textures", default=None, help="JSON dict of {slot_name: new_tex_path}.")
    ppmrl.add_argument("--mat-index", type=int, default=None, help="Only patch one material index.")

    ppepv = sub.add_parser("patch-epv3", help="Declaratively patch .epv3 records and/or remap .efx paths.")
    ppepv.add_argument("epv_path", type=pathlib.Path)
    ppepv.add_argument("out_path", type=pathlib.Path)
    ppepv.add_argument("--updates", default=None, help="JSON list of {group_id, record_id, set} updates.")
    ppepv.add_argument("--remap", action="append", default=None, help="Substring path replacement OLD=NEW (repeatable).")

    pu = sub.add_parser("build-uvs", help="Build a verified .uvs file with UVSString.type=1 and UVSGroup.dynamic=4.")
    pu.add_argument("out_path", type=pathlib.Path)
    pu.add_argument("--tex", required=True, help="MHW game-relative texture path (with or without .tex).")
    pu.add_argument("--cols", type=int, default=1)
    pu.add_argument("--rows", type=int, default=1)
    pu.add_argument("--frames", type=int, default=None, help="Total frames (defaults to cols * rows).")
    pu.add_argument("--inset", type=float, default=0.0, help="Optional UV inset margin per cell (e.g. 0.001).")

    pbtex = sub.add_parser("build-tex", help="Convert PNG/TGA/JPG into a verified MHW .tex with full mip chain.")
    pbtex.add_argument("input_image", type=pathlib.Path)
    pbtex.add_argument("out_tex", type=pathlib.Path)
    pbtex.add_argument("--format", default="BC7_SRGB", choices=sorted(BUILD_TEX_FORMATS))
    pbtex.add_argument("--premul", action="store_true", help="Premultiply RGB by alpha and zero RGB at alpha==0 (additive VFX).")
    pbtex.add_argument("--resize-pot", action="store_true", help="Resize non-PoT inputs to nearest power-of-two.")
    pbtex.add_argument("--mips", type=int, default=0, help="0 = full mip chain, or explicit mip count.")
    pbtex.add_argument("--no-verify", action="store_true", help="Skip post-build decode stats verification.")

    pt = sub.add_parser("apply-timl-preset", help="Apply a Hermite TIML curve preset to an .efx entry.")
    pt.add_argument("efx_path", type=pathlib.Path)
    pt.add_argument("out_path", type=pathlib.Path)
    pt.add_argument("--entry", type=int, required=True, help="Entry index in efx.main.")
    pt.add_argument("--track", required=True, choices=sorted(TIML_TRACKS))
    pt.add_argument("--preset", required=True, choices=sorted(CURVE_PRESETS))
    pt.add_argument("--duration", type=float, default=30.0)
    pt.add_argument("--scale", type=float, default=1.0)
    pt.add_argument("--slot", type=int, default=1, choices=(0, 1))

    # list-presets
    sub.add_parser("list-presets", help="List available bone presets, TIML tracks, curve presets, and .tex formats.")

    # preview-dual
    pd = sub.add_parser("preview-dual", help="Render side-by-side Daylight + Dark VFX preview PNG.")
    pd.add_argument("target", type=pathlib.Path, help="Path to .efx (fast mode) or .mod3 (eevee mode).")
    pd.add_argument("out_png", type=pathlib.Path)
    pd.add_argument("--mode", choices=("fast", "eevee"), default="fast")
    pd.add_argument("--frames", type=int, default=48)
    pd.add_argument("--angles", type=int, default=1, choices=(1, 3), help="EEVEE angles: 1 (3/4) or 3 (Front/Side/Top turntable).")
    pd.add_argument("--mod-root", type=pathlib.Path, default=None)
    pd.add_argument("--chunk-root", type=pathlib.Path, default=None)

    # package-zip
    pz = sub.add_parser("package-zip", help="Build installable Blender extension .zip for MHW EFX Studio.")
    pz.add_argument("--out", type=pathlib.Path, default=None)

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    db = args.db

    if args.cmd == "sources":
        if args.subcmd == "list":
            _dump({"sources": list_sources(db_path=db)})
            return 0
        if args.subcmd == "add":
            res = add_source(
                args.name,
                args.path,
                tag=args.tag,
                mode=args.mode,
                include_images=not args.no_images,
                db_path=db,
            )
            _dump(res)
            return 0
        if args.subcmd == "remove":
            _dump(remove_source(args.name, db_path=db))
            return 0

    if args.cmd == "index":
        res = index_sources(
            source_names=args.source,
            force=args.force,
            skip_thumbs=args.skip_thumbs,
            workers=args.workers,
            db_path=db,
        )
        _dump(res)
        return 0

    if args.cmd == "stats":
        _dump(get_stats(db_path=db))
        return 0

    if args.cmd == "search":
        res = search_assets(
            kind=args.kind,
            source=args.source,
            tag=args.tag,
            query=args.query,
            min_alpha=args.min_alpha,
            max_alpha=args.max_alpha,
            white_mask=args.white_mask,
            uv2_only=args.uv2_only,
            shader=args.shader,
            has_attr=args.has_attr,
            limit=args.limit,
            offset=args.offset,
            db_path=db,
        )
        if args.contact_sheet:
            out = render_contact_sheet(
                res["items"],
                args.contact_sheet,
                cols=args.cols,
                title=f"MHW EFX Studio - {args.kind or 'ALL'} {args.query or ''}".strip(),
                db_path=db,
            )
            res["contact_sheet"] = str(out.resolve())
        if args.compact:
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
        _dump(res)
        return 0

    if args.cmd == "preview":
        p = ensure_preview(args.asset_id, db_path=db)
        _dump({"asset_id": args.asset_id, "thumb_path": p})
        return 0 if p else 1

    if args.cmd == "validate":
        res = validate_vfx_target(
            args.target,
            strict=args.strict,
            chunk_root=args.chunk_root,
            check_additive_premul=not args.no_premul_check,
            mod_root=args.mod_root,
        )
        _dump(res)
        return 0 if res["status"] == "PASS" else 1

    if args.cmd == "inspect-mrl3":
        _dump(inspect_mrl3(args.path))
        return 0

    if args.cmd == "inspect-ptbehavior":
        _dump(inspect_ptbehavior(args.path))
        return 0

    if args.cmd == "inspect-efx":
        _dump(inspect_efx(
            args.path,
            entries=_parse_int_csv(args.entries),
            include_fields=bool(args.full),
            include_timl=not args.no_timl,
        ))
        return 0

    if args.cmd == "inspect-epv3":
        _dump(inspect_epv3(args.path, group_id=args.group))
        return 0

    if args.cmd == "diff-efx":
        _dump(diff_efx(args.path_a, args.path_b))
        return 0

    if args.cmd == "patch-efx":
        patches = json.loads(args.patches) if args.patches else None
        remaps = _parse_kv_remaps(args.remap)
        _dump(patch_efx(args.efx_path, args.out_path, patches=patches, path_replacements=remaps))
        return 0

    if args.cmd == "recolor-efx":
        rgb = _parse_int_csv(args.rgb)
        if not rgb or len(rgb) != 3:
            raise ValueError(f"--rgb must be R,G,B (3 ints), got {args.rgb!r}")
        _dump(recolor_efx(
            args.efx_path,
            args.out_path,
            target_rgb=rgb,
            preserve_luma=not args.no_luma,
            brightness_scale=args.brightness,
            entries=_parse_int_csv(args.entries),
            clear_epv_slots=args.clear_epv_slots,
        ))
        return 0

    if args.cmd == "patch-mrl3":
        params = json.loads(args.params) if args.params else None
        textures = json.loads(args.textures) if args.textures else None
        _dump(patch_mrl3(
            args.mrl3_path,
            args.out_path,
            params=params,
            textures=textures,
            material_index=args.mat_index,
        ))
        return 0

    if args.cmd == "patch-epv3":
        updates = json.loads(args.updates) if args.updates else None
        remaps = _parse_kv_remaps(args.remap)
        _dump(patch_epv3(args.epv_path, args.out_path, updates=updates, path_replacements=remaps))
        return 0

    if args.cmd == "build-uvs":
        res = build_uvs(
            args.out_path,
            tex_path=args.tex,
            cols=args.cols,
            rows=args.rows,
            frame_count=args.frames,
            inset=args.inset,
        )
        _dump(res)
        return 0

    if args.cmd == "build-tex":
        res = build_tex(
            args.input_image,
            args.out_tex,
            fmt=args.format,
            premul_alpha=args.premul,
            resize_pot=args.resize_pot,
            mips=args.mips,
            verify_decode=not args.no_verify,
        )
        _dump(res)
        return 0

    if args.cmd == "apply-timl-preset":
        res = apply_preset_to_efx_file(
            args.efx_path,
            args.out_path,
            entry_index=args.entry,
            track_name=args.track,
            preset_name=args.preset,
            duration=args.duration,
            scale=args.scale,
            slot=args.slot,
        )
        _dump(res)
        return 0

    if args.cmd == "list-presets":
        _dump({
            "bones": [{"jointNo": bid, "label": lbl, "description": desc} for bid, lbl, desc in MHW_BONE_PRESETS],
            "timl_tracks": sorted(TIML_TRACKS),
            "curve_presets": {k: {"label": v["label"], "description": v["description"]} for k, v in CURVE_PRESETS.items()},
            "tex_formats": sorted(BUILD_TEX_FORMATS),
            "entry_recipes": EFX_ENTRY_RECIPES,
            "shader_recipes": SHADER_GOTCHAS,
            "ptbehavior_recipes": PTBEHAVIOR_GOTCHAS,
        })
        return 0

    if args.cmd == "preview-dual":
        if args.mode == "eevee":
            res = render_eevee_dual_preview(
                args.target,
                args.out_png,
                mod_root=args.mod_root,
                chunk_root=args.chunk_root,
                angles=args.angles,
            )
        else:
            res = render_fast_dual_preview(
                args.target, args.out_png, frames=args.frames, mod_root=args.mod_root, chunk_root=args.chunk_root
            )
        _dump(res)
        return 0

    if args.cmd == "package-zip":
        import hashlib, zipfile

        out_zip = args.out or (STUDIO_ROOT / "dist" / f"mhw_efx_studio-{__version__}.zip")
        out_zip.parent.mkdir(parents=True, exist_ok=True)
        skip_dirs = {".git", "__pycache__", "cache", "dist", "tests"}
        count = 0
        with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for p in sorted(STUDIO_ROOT.rglob("*")):
                if p.is_dir():
                    continue
                rel = p.relative_to(STUDIO_ROOT)
                if any(part in skip_dirs for part in rel.parts):
                    continue
                if p.suffix.lower() in (".pyc", ".pyo", ".zip"):
                    continue
                zf.write(p, arcname=rel.as_posix())
                count += 1
        md5 = hashlib.md5(out_zip.read_bytes()).hexdigest()
        _dump({"out_zip": str(out_zip.resolve()), "files": count, "bytes": out_zip.stat().st_size, "md5": md5})
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
