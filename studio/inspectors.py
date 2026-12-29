"""Structured EFX / EPV3 Inspectors and Semantic EFX Diff (pure Python, zero bpy).

Designed for both CLI users and AI agents (MCP) to inspect any .efx or .epv3
binary in compact, token-efficient JSON without writing throwaway scripts.
"""

from __future__ import annotations

import pathlib
import struct
import sys
from typing import Any

_STUDIO_PARENT = str(pathlib.Path(__file__).resolve().parent.parent)
if _STUDIO_PARENT not in sys.path:
    sys.path.insert(0, _STUDIO_PARENT)

from efx_format.efxfile import EFXFile
from efx_format.hashes import (
    BILLBOARD2D,
    BILLBOARD3D,
    EMITTERSHAPEMESH,
    HASH_TO_NAME,
    LIFE,
    LIGHTNING,
    MATERIAL,
    MESH,
    PARENTOPTIONS,
    PLANE,
    PLAYEFX,
    PLAYEMITTER,
    RGBWATER,
    RIBBON,
    RIBBONBLADE,
    SHADERSETTINGS,
    STRAINRIBBON,
    TONEMAPFILTER,
    TUBELIGHT,
    UVSEQUENCE,
)
from efx_format.timl import decode_keyframe, parse_timl
from efx_format.timl.names import DT_NAMES, TLP_NAMES
from epv_format.epv import EPVFile

from .bone_catalog import bone_label

_BLEND_NAMES = {
    0: "ALPHA",
    1: "OPAQUE",
    2: "ADDITIVE",
    3: "MULTIPLY",
    4: "INV_MULTIPLY",
}

_TEX_PATH_ATTRS = frozenset({
    BILLBOARD2D, BILLBOARD3D, PLANE, RIBBON, RIBBONBLADE,
    STRAINRIBBON, LIGHTNING, TUBELIGHT, RGBWATER, TONEMAPFILTER,
})


def _clean_str(val: Any) -> str:
    if isinstance(val, bytes):
        return val.split(b"\x00")[0].decode("ascii", errors="replace").strip()
    return str(val or "").rstrip("\x00").strip()


def _to_json_safe(val: Any) -> Any:
    if isinstance(val, bytes):
        s = _clean_str(val)
        return s if s.isprintable() else val.hex()
    if isinstance(val, float):
        return round(val, 5)
    if isinstance(val, (int, bool, str)) or val is None:
        return val
    if isinstance(val, (list, tuple)):
        return [_to_json_safe(x) for x in val]
    if isinstance(val, dict):
        return {str(k): _to_json_safe(v) for k, v in val.items()}
    return str(val)


def _decode_timl_summary(timl_bytes: bytes, include_keys: bool = True) -> dict[str, Any] | None:
    if not timl_bytes:
        return None
    if len(timl_bytes) < 28 or timl_bytes[:4] != b"timl":
        return {"error": f"Invalid TIML header ({len(timl_bytes)}B)"}
    try:
        timl = parse_timl(timl_bytes)
    except Exception as exc:
        return {"error": f"TIML parse error: {exc}"}
    if timl is None:
        return {"error": "parse_timl returned None"}

    slots: dict[str, Any] = {}
    for slot_idx, anim in enumerate(timl.animations):
        if anim is None:
            continue
        tracks = []
        for t in anim.types:
            tlp_h = int(t.timeline_param_hash) & 0xFFFFFFFF
            tlp_name = TLP_NAMES.get(tlp_h, f"0x{tlp_h:08x}")
            for tf in t.transforms:
                dt_h = int(tf.datatype_hash) & 0xFFFFFFFF
                dt_name = DT_NAMES.get(dt_h, f"0x{dt_h:08x}")
                kfs_out = []
                vals_flat: list[float] = []
                for kf in tf.keyframes:
                    try:
                        dec = decode_keyframe(kf.raw, tf.data_type, tf.datatype_hash)
                    except Exception:
                        dec = None
                    val = None
                    if isinstance(dec, dict):
                        subs = dec.get("subs") or []
                        if len(subs) == 1 and isinstance(subs[0], dict):
                            val = subs[0].get("value")
                        elif subs:
                            val = [s.get("value") for s in subs if isinstance(s, dict)]
                    if isinstance(val, (int, float)):
                        vals_flat.append(float(val))
                    if include_keys:
                        kfs_out.append({
                            "frame": round(float(kf.frame_timing), 3),
                            "transition": int(kf.transition),
                            "value": _to_json_safe(val),
                        })
                tr_info: dict[str, Any] = {
                    "track": f"{tlp_name}.{dt_name}",
                    "tlp_hash": f"0x{tlp_h:08x}",
                    "dt_hash": f"0x{dt_h:08x}",
                    "data_type": int(tf.data_type),
                    "keyframe_count": len(tf.keyframes),
                }
                if vals_flat:
                    tr_info["min"] = round(min(vals_flat), 4)
                    tr_info["max"] = round(max(vals_flat), 4)
                if include_keys:
                    tr_info["keyframes"] = kfs_out
                tracks.append(tr_info)
        slots[f"slot_{slot_idx}"] = {
            "length": round(float(anim.animation_length), 3),
            "loop_control": int(getattr(anim, "loop_control", 0)),
            "track_count": len(tracks),
            "tracks": tracks,
        }
    return {"bytes": len(timl_bytes), "slots": slots}


def _decode_actions(efx: EFXFile) -> list[dict[str, Any]]:
    actions_out = []
    for ai, act in enumerate(getattr(efx, "play", ()) or ()):
        items = []
        for ae in getattr(act, "entries", ()) or ():
            h = int(ae.type_hash)
            raw = ae.raw or b""
            if h == PLAYEMITTER and len(raw) >= 12:
                # PlayEmitter typically has flags + target entry index
                u = struct.unpack_from("<3i", raw, 0)
                items.append({"type": "PLAYEMITTER", "raw_ints": list(u), "bytes": len(raw)})
            elif h == PLAYEFX:
                # Extract printable path if present
                txt = "".join(chr(b) if 32 <= b < 127 else "\n" for b in raw)
                paths = [seg.strip() for seg in txt.splitlines() if "\\" in seg and len(seg.strip()) >= 4]
                items.append({"type": "PLAYEFX", "paths": paths, "bytes": len(raw)})
            else:
                items.append({"type": HASH_TO_NAME.get(h, f"0x{h:08x}"), "bytes": len(raw)})
        actions_out.append({
            "index": ai,
            "play_type": int(getattr(act, "play_type", 0)),
            "entry_count": len(items),
            "entries": items,
        })
    return actions_out


def inspect_efx(
    source: str | pathlib.Path | bytes,
    entries: list[int] | None = None,
    include_fields: bool = False,
    include_timl: bool = True,
) -> dict[str, Any]:
    """Decode an .efx file into compact, structured JSON for AI agents and humans."""
    if isinstance(source, (str, pathlib.Path)):
        p = pathlib.Path(source)
        data = p.read_bytes()
        label = str(p)
    else:
        data = source
        label = "<bytes>"

    efx = EFXFile.parse(data)
    hdr = efx.header
    direct_set = set(getattr(efx, "eof_ints", ()) or ())
    wanted_entries = set(entries) if entries is not None else None
    # Automatically include full decoded fields when caller targets specific entries
    show_fields = bool(include_fields or wanted_entries is not None)

    entries_out = []
    for ei, entry in enumerate(efx.main):
        if wanted_entries is not None and ei not in wanted_entries:
            continue
        blocks = getattr(entry, "attr_blocks", None)
        if blocks is None:
            entries_out.append({"index": ei, "is_root": True, "is_direct": ei in direct_set})
            continue

        attr_types: list[str] = []
        summary: dict[str, Any] = {}
        colors_found: list[dict[str, Any]] = []
        tex_paths: list[str] = []
        attrs_detail: list[dict[str, Any]] = []

        for bi, blk in enumerate(blocks):
            h = int(blk.type_hash)
            aname = HASH_TO_NAME.get(h, f"0x{h:08x}")
            attr_types.append(aname)
            try:
                dec = blk.decode()
            except Exception as exc:
                dec = None
                if show_fields:
                    attrs_detail.append({"index": bi, "type": aname, "decode_error": str(exc)})
                continue

            if isinstance(dec, dict):
                if h == PARENTOPTIONS and "jointNo" in dec:
                    jno = int(dec["jointNo"])
                    summary["bone_id"] = jno
                    summary["bone_label"] = bone_label(jno)
                elif h == SHADERSETTINGS:
                    bs = int(dec.get("blendStateType", 0))
                    summary["blend_state"] = bs
                    summary["blend_name"] = _BLEND_NAMES.get(bs, str(bs))
                elif h == LIFE:
                    summary["life"] = {
                        "appear": dec.get("appearFrame"),
                        "keep": dec.get("keepFrame"),
                        "vanish": dec.get("vanishFrame"),
                        "indefinite": bool(dec.get("indefiniteLifespan", 0)),
                    }
                elif h == UVSEQUENCE:
                    p_uvs = _clean_str(dec.get("path") or dec.get("uvsPath") or "")
                    if p_uvs:
                        summary["uvs_path"] = p_uvs
                        summary["sequence_no"] = dec.get("sequenceNo", 0)
                elif h in (MESH, EMITTERSHAPEMESH):
                    p_mod = _clean_str(dec.get("path1") or dec.get("mod3Path") or "")
                    if p_mod:
                        summary["mod3_path"] = p_mod
                    if h == MESH and "rotation" in dec:
                        summary["mesh_rotation"] = _to_json_safe(dec["rotation"])
                    if h == MESH and "scale" in dec:
                        summary["mesh_scale"] = _to_json_safe(dec["scale"])
                elif h == RIBBONBLADE:
                    w = float(dec.get("width", 0.0) or 0.0)
                    head = dec.get("head")
                    hsize = float(head.get("size", 1.0)) if isinstance(head, dict) else 1.0
                    summary["ribbon_width_cm"] = round(w * hsize, 2)
                    p_fl = _clean_str(dec.get("path") or "")
                    if p_fl and p_fl not in tex_paths:
                        tex_paths.append(p_fl)
                elif h == MATERIAL:
                    for b in dec.get("blocks") or ():
                        for st in b.get("sets") or ():
                            if int(st.get("type", 0)) == 128:
                                p_t = _clean_str(st.get("path") or "")
                                if p_t and p_t not in tex_paths:
                                    tex_paths.append(p_t)
                elif h in _TEX_PATH_ATTRS:
                    p_t = _clean_str(dec.get("path") or "")
                    if p_t and p_t not in tex_paths:
                        tex_paths.append(p_t)

                # Collect visible RGBA color fields
                for ck in ("color", "colorRange", "emissiveColor", "color1", "color2", "colorSpecular", "colorSheet"):
                    cv = dec.get(ck)
                    if isinstance(cv, (list, tuple)) and len(cv) == 4 and all(isinstance(x, int) for x in cv):
                        colors_found.append({"attr": aname, "field": ck, "rgba": list(cv)})
                if h == RIBBONBLADE:
                    for subk in ("head", "tailEnd"):
                        subd = dec.get(subk)
                        if isinstance(subd, dict):
                            for ck in ("color1", "color2"):
                                cv = subd.get(ck)
                                if isinstance(cv, (list, tuple)) and len(cv) == 4:
                                    colors_found.append({"attr": aname, "field": f"{subk}.{ck}", "rgba": list(cv)})

                if show_fields:
                    attrs_detail.append({"index": bi, "type": aname, "fields": _to_json_safe(dec)})
            elif show_fields:
                attrs_detail.append({"index": bi, "type": aname, "opaque_bytes": len(blk.data_bytes)})

        if tex_paths:
            summary["tex_paths"] = tex_paths
        if colors_found:
            summary["colors"] = colors_found

        timl_raw = getattr(entry, "timl_bytes", b"") or b""
        timl_len = int(getattr(entry, "timl_length", 0))
        entry_info: dict[str, Any] = {
            "index": ei,
            "is_root": False,
            "is_direct": ei in direct_set,
            "attr_types": attr_types,
            "summary": summary,
            "timl_bytes": len(timl_raw),
        }
        if timl_len != len(timl_raw):
            entry_info["timl_length_mismatch"] = {"header": timl_len, "actual": len(timl_raw)}
        if include_timl and timl_raw:
            entry_info["timl"] = _decode_timl_summary(timl_raw, include_keys=show_fields)
        if show_fields:
            entry_info["attributes"] = attrs_detail
        entries_out.append(entry_info)

    return {
        "source": label,
        "bytes": len(data),
        "header": {
            "version": int(hdr.version),
            "is_3d": int(hdr.is_3d),
            "entry_count": len(efx.main),
            "direct_entries": sorted(direct_set),
            "action_count": len(getattr(efx, "play", ()) or ()),
            "extern_count": len(getattr(efx, "extern", ()) or ()),
            "subselect_count": len(getattr(efx, "subselect", ()) or ()),
            "double_buffer": int(hdr.double_buffer),
        },
        "actions": _decode_actions(efx),
        "entries": entries_out,
    }


def inspect_epv3(
    source: str | pathlib.Path | bytes,
    group_id: int | None = None,
) -> dict[str, Any]:
    """Decode an .epv3 call table into structured groups, records, bones, and trails."""
    if isinstance(source, (str, pathlib.Path)):
        p = pathlib.Path(source)
        data = p.read_bytes()
        label = str(p)
    else:
        data = source
        label = "<bytes>"

    epv = EPVFile.parse(data)

    # Map (blockID, recordID) -> list of non-zero trailIDs
    trail_map: dict[tuple[int, int], list[int]] = {}
    for tr in getattr(epv, "trails", ()) or ():
        if int(tr.trailID) != 0:
            trail_map.setdefault((int(tr.blockID), int(tr.recordID)), []).append(int(tr.trailID))

    groups_out = []
    total_records = 0
    for gi, g in enumerate(epv.groups):
        total_records += len(g.records)
        if group_id is not None and int(g.groupID) != int(group_id):
            continue
        recs_out = []
        for ri, r in enumerate(g.records):
            paths = [_clean_str(x) for x in (getattr(r, "packed_path", None) or ())]
            non_empty = [x for x in paths if x]
            active_colors = [
                {
                    "slot_index": ci,
                    "efxslot": int(c.efxslot),
                    "rgba": list(c.hexcolor),
                    "saturation": round(float(c.saturation), 4),
                    "size": int(c.size),
                    "frequency": round(float(c.frequency), 4),
                }
                for ci, c in enumerate(getattr(r, "epvColor", ()) or ())
                if int(c.efxslot) != 0 or tuple(c.hexcolor) != (255, 255, 255, 255)
            ]
            recs_out.append({
                "index": ri,
                "record_id": int(r.recordID),
                "bone_id": int(r.boneID),
                "bone_label": bone_label(int(r.boneID)),
                "paths": non_empty,
                "position": [round(float(v), 4) for v in r.position],
                "rotation": [round(float(v), 4) for v in r.rotation],
                "trail_ids": trail_map.get((gi, int(r.recordID)), []),
                "active_colors": active_colors,
            })
        groups_out.append({
            "block_index": gi,
            "group_id": int(g.groupID),
            "record_count": len(g.records),
            "records": recs_out,
        })

    return {
        "source": label,
        "bytes": len(data),
        "epv_path": str(getattr(epv, "epvPath", "") or ""),
        "group_count": len(epv.groups),
        "record_count": total_records,
        "trail_count": len(getattr(epv, "trails", ()) or ()),
        "groups": groups_out,
    }


def _diff_dicts(a: dict[str, Any], b: dict[str, Any], prefix: str = "") -> dict[str, dict[str, Any]]:
    diffs: dict[str, dict[str, Any]] = {}
    all_keys = sorted(set(a.keys()) | set(b.keys()))
    for k in all_keys:
        full_k = f"{prefix}.{k}" if prefix else k
        va, vb = a.get(k), b.get(k)
        if isinstance(va, dict) and isinstance(vb, dict):
            diffs.update(_diff_dicts(va, vb, full_k))
        elif va != vb:
            diffs[full_k] = {"a": va, "b": vb}
    return diffs


def diff_efx(
    source_a: str | pathlib.Path,
    source_b: str | pathlib.Path,
) -> dict[str, Any]:
    """Compute a semantic field-level diff between two .efx files."""
    ia = inspect_efx(source_a, include_fields=True, include_timl=True)
    ib = inspect_efx(source_b, include_fields=True, include_timl=True)

    header_diff = _diff_dicts(ia["header"], ib["header"])
    ea_map = {e["index"]: e for e in ia["entries"]}
    eb_map = {e["index"]: e for e in ib["entries"]}

    entry_diffs = []
    for idx in sorted(set(ea_map) | set(eb_map)):
        ea = ea_map.get(idx)
        eb = eb_map.get(idx)
        if ea is None:
            entry_diffs.append({"entry": idx, "status": "added_in_b", "attr_types": eb.get("attr_types", [])})
            continue
        if eb is None:
            entry_diffs.append({"entry": idx, "status": "removed_in_b", "attr_types": ea.get("attr_types", [])})
            continue
        if ea.get("is_root") or eb.get("is_root"):
            if ea.get("is_root") != eb.get("is_root"):
                entry_diffs.append({"entry": idx, "status": "root_mismatch"})
            continue

        # Compare attributes by type name (paired in order for duplicates)
        attrs_a: dict[str, list[dict[str, Any]]] = {}
        attrs_b: dict[str, list[dict[str, Any]]] = {}
        for a in ea.get("attributes") or ():
            attrs_a.setdefault(a["type"], []).append(a)
        for b in eb.get("attributes") or ():
            attrs_b.setdefault(b["type"], []).append(b)

        added_attrs = sorted(set(attrs_b) - set(attrs_a))
        removed_attrs = sorted(set(attrs_a) - set(attrs_b))
        field_diffs: dict[str, Any] = {}
        for tname in sorted(set(attrs_a) & set(attrs_b)):
            la, lb = attrs_a[tname], attrs_b[tname]
            for i in range(max(len(la), len(lb))):
                label = tname if max(len(la), len(lb)) == 1 else f"{tname}[{i}]"
                if i >= len(la):
                    field_diffs[label] = {"status": "added_in_b"}
                elif i >= len(lb):
                    field_diffs[label] = {"status": "removed_in_b"}
                else:
                    fa = la[i].get("fields") or {}
                    fb = lb[i].get("fields") or {}
                    dd = _diff_dicts(fa, fb)
                    if dd:
                        field_diffs[label] = dd

        timl_diff = None
        if ea.get("timl") != eb.get("timl"):
            ta = (ea.get("timl") or {}).get("slots") or {}
            tb = (eb.get("timl") or {}).get("slots") or {}
            timl_diff = _diff_dicts(ta, tb)

        if added_attrs or removed_attrs or field_diffs or timl_diff:
            entry_diffs.append({
                "entry": idx,
                "added_attrs": added_attrs,
                "removed_attrs": removed_attrs,
                "field_diffs": field_diffs,
                "timl_diff": timl_diff,
            })

    return {
        "a": str(source_a),
        "b": str(source_b),
        "identical": not header_diff and not entry_diffs,
        "header_diff": header_diff,
        "entry_diff_count": len(entry_diffs),
        "entry_diffs": entry_diffs,
    }
