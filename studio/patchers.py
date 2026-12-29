"""Safe Declarative EFX / MRL3 / EPV3 Patchers and Batch Recolor (pure Python, zero bpy).

Every patcher performs automatic binary re-packing, doubleBuffer recalculation
(for .efx), and full round-trip parse verification before writing to disk.
"""

from __future__ import annotations

import io
import pathlib
import struct
import sys
from typing import Any

_STUDIO_PARENT = str(pathlib.Path(__file__).resolve().parent.parent)
if _STUDIO_PARENT not in sys.path:
    sys.path.insert(0, _STUDIO_PARENT)

from efx_format.efxfile import EFXFile, recompute_double_buffer
from efx_format.hashes import (
    BILLBOARD2D,
    BILLBOARD3D,
    EMITTERSHAPEMESH,
    HASH_TO_NAME,
    LIGHTNING,
    MATERIAL,
    MESH,
    PLANE,
    RGBWATER,
    RIBBON,
    RIBBONBLADE,
    STRAINRIBBON,
    TONEMAPFILTER,
    TUBELIGHT,
    TURBULENCE,
    UVSEQUENCE,
)
from efx_format.material.mrl3_reader import (
    _TEXTURE_ENTRY_SIZE,
    _read_header,
    _read_material_info,
    read_materials,
)
from efx_format.material.resources import (
    cb_field_layout,
    cb_resource_codes,
    texture_resource_codes,
)
from efx_format.structs import ATTR_CUSTOM_CODEC, ATTR_SCHEMA_MAP, pack
from epv_format.epv import EPVFile

from .paths import norm_game_rel, strip_known_ext

_PATH_FIELD_ALIASES = {
    "uvsPath": "path",
    "mod3Path": "path1",
    "modPath": "path1",
    "modelPath": "path1",
    "flowmapPath": "path",
    "albedoPath": "path",
    "cubemapPath": "path",
    "lutPath": "path",
}

_BRIGHTNESS_KEYS = frozenset({
    "brightness",
    "fireFactor",
    "redChFactor",
    "brightnessSlotMultiplier1",
    "brightnessSlotMultiplier2",
    "lightIntensity",
    "emissiveMultiplier",
    "emissiveStrength",
    "emissionStrength",
    "emissiveColorRate",
    "colorRate",
    "colorScaler",
})

_EPV_SLOT_KEYS = frozenset({
    "epv_color_slot",
    "epvcolorslot",
    "epv_color_slot1",
    "epv_color_slot2",
    "EPVColorSlot1",
    "EPVColorSlot2",
    "epvColorSlot",
    "epvcolor_0",
    "epvcolor_1",
    "headColorEpvSlot",
    "tailColorEpvSlot",
})

_PATH_BEARING_HASHES = frozenset({
    UVSEQUENCE, MESH, EMITTERSHAPEMESH, MATERIAL,
    BILLBOARD2D, BILLBOARD3D, PLANE, RIBBON, RIBBONBLADE,
    STRAINRIBBON, LIGHTNING, TUBELIGHT, RGBWATER, TONEMAPFILTER, TURBULENCE,
})


def _to_mhw_path(val: str) -> str:
    return val.replace("/", "\\").strip()


def _encode_block(blk, dec: dict[str, Any]) -> None:
    """Re-encode an AttrBlock, supporting variable-length custom path blocks."""
    h = int(blk.type_hash)
    entry = ATTR_SCHEMA_MAP.get(h)
    if entry is None:
        raise ValueError(f"No schema/codec registered for {blk.name} (0x{h:08X})")
    schema, expected_size = entry
    if schema == "_custom":
        custom = ATTR_CUSTOM_CODEC.get(h)
        if custom is None:
            raise ValueError(f"No custom codec registered for {blk.name}")
        _, pack_fn = custom
        blk.data_bytes = pack_fn(dec)
    else:
        encoded = pack(schema, dec)
        if len(encoded) != expected_size:
            raise ValueError(
                f"Encoded size mismatch for {blk.name}: {len(encoded)} != {expected_size}"
            )
        blk.data_bytes = encoded


def _set_nested_field(dec: dict[str, Any], key_path: str, value: Any) -> str:
    """Set a top-level or dotted field inside a decoded attribute dict, handling path bytes."""
    parts = key_path.split(".")
    cur = dec
    for part in parts[:-1]:
        if part not in cur or not isinstance(cur[part], dict):
            raise KeyError(f"Nested field container {part!r} not found in {sorted(cur.keys())}")
        cur = cur[part]

    leaf = parts[-1]
    if leaf not in cur and leaf in _PATH_FIELD_ALIASES and _PATH_FIELD_ALIASES[leaf] in cur:
        leaf = _PATH_FIELD_ALIASES[leaf]
    if leaf not in cur:
        raise KeyError(f"Field {key_path!r} not found; available keys: {sorted(cur.keys())}")

    existing = cur[leaf]
    if isinstance(existing, bytes):
        s = _to_mhw_path(str(value))
        if "path_len" in cur and leaf == "path":
            b = (s.encode("ascii", errors="replace") + b"\x00") if s else b"\x00"
            cur[leaf] = b
            cur["path_len"] = len(b)
        else:
            cur[leaf] = s.encode("ascii", errors="replace")
    elif isinstance(existing, (list, tuple)) and isinstance(value, (list, tuple)):
        if len(existing) == len(value):
            if existing and isinstance(existing[0], int) and not isinstance(existing[0], bool):
                cur[leaf] = [int(round(float(x))) for x in value]
            elif existing and isinstance(existing[0], float):
                cur[leaf] = [float(x) for x in value]
            else:
                cur[leaf] = list(value)
        else:
            cur[leaf] = list(value)
    elif isinstance(existing, bool):
        cur[leaf] = bool(value)
    elif isinstance(existing, int):
        cur[leaf] = int(round(float(value)))
    elif isinstance(existing, float):
        cur[leaf] = float(value)
    else:
        cur[leaf] = value
    return ".".join([*parts[:-1], leaf])


def _apply_path_replacements_to_block(blk, replacements: dict[str, str]) -> int:
    """Replace substrings in all path fields of a block; returns number of paths changed."""
    h = int(blk.type_hash)
    if h not in _PATH_BEARING_HASHES:
        return 0
    try:
        dec = blk.decode()
    except Exception:
        return 0
    if not isinstance(dec, dict):
        return 0

    changed = 0
    norm_reps = [(_to_mhw_path(k), _to_mhw_path(v)) for k, v in replacements.items() if k]

    def _replace_str(raw_bytes: bytes) -> tuple[str, bool]:
        s = raw_bytes.split(b"\x00")[0].decode("ascii", errors="replace")
        if not s:
            return s, False
        new_s = s
        for old_sub, new_sub in norm_reps:
            if old_sub in new_s:
                new_s = new_s.replace(old_sub, new_sub)
        return new_s, (new_s != s)

    if h == MATERIAL:
        for b in dec.get("blocks") or ():
            for st in b.get("sets") or ():
                if int(st.get("type", 0)) == 128 and isinstance(st.get("path"), bytes):
                    new_s, mod = _replace_str(st["path"])
                    if mod:
                        nb = new_s.encode("ascii", errors="replace") + b"\x00"
                        st["path"] = nb
                        if "path_len" in st:
                            st["path_len"] = len(nb)
                        changed += 1
    elif h in (MESH, EMITTERSHAPEMESH):
        for k in ("path1", "path2"):
            if isinstance(dec.get(k), bytes):
                new_s, mod = _replace_str(dec[k])
                if mod:
                    dec[k] = new_s.encode("ascii", errors="replace")
                    changed += 1
    else:
        if isinstance(dec.get("path"), bytes):
            new_s, mod = _replace_str(dec["path"])
            if mod:
                nb = new_s.encode("ascii", errors="replace") + b"\x00"
                dec["path"] = nb
                if "path_len" in dec:
                    dec["path_len"] = len(nb)
                changed += 1

    if changed:
        _encode_block(blk, dec)
    return changed


def patch_efx(
    efx_path: str | pathlib.Path,
    out_path: str | pathlib.Path,
    patches: list[dict[str, Any]] | None = None,
    path_replacements: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Declaratively patch fields and/or remap paths inside an .efx with round-trip verification.

    Each patch item:
      {"entry": 0 | "*", "attr": "LIFE", "set": {"keepFrame": 20, "vanishFrame": 10}}
    """
    src = pathlib.Path(efx_path)
    efx = EFXFile.parse(src.read_bytes())

    applied: list[dict[str, Any]] = []
    paths_remapped = 0

    for patch in patches or ():
        target_entry = patch.get("entry", "*")
        attr_name = str(patch.get("attr", "")).upper().strip()
        set_map = patch.get("set") or {}
        if not attr_name or not set_map:
            continue

        if target_entry == "*" or target_entry is None:
            entry_indices = list(range(len(efx.main)))
        elif isinstance(target_entry, list):
            entry_indices = [int(i) for i in target_entry]
        else:
            entry_indices = [int(target_entry)]

        matched_any = False
        for ei in entry_indices:
            if not (0 <= ei < len(efx.main)):
                raise IndexError(f"entry index {ei} out of range 0..{len(efx.main)-1}")
            entry = efx.main[ei]
            blocks = getattr(entry, "attr_blocks", None)
            if not blocks:
                continue
            for blk in blocks:
                bname = HASH_TO_NAME.get(int(blk.type_hash), "").upper()
                if bname != attr_name:
                    continue
                dec = blk.decode()
                if not isinstance(dec, dict):
                    raise ValueError(f"Entry[{ei}].{attr_name} is opaque and cannot be field-patched")
                changed_keys = []
                for k, v in set_map.items():
                    real_k = _set_nested_field(dec, str(k), v)
                    changed_keys.append(real_k)
                _encode_block(blk, dec)
                applied.append({"entry": ei, "attr": attr_name, "fields": changed_keys})
                matched_any = True

        if not matched_any:
            raise ValueError(f"Patch matched no block: entry={target_entry!r}, attr={attr_name!r}")

    if path_replacements:
        for entry in efx.main:
            for blk in getattr(entry, "attr_blocks", None) or ():
                paths_remapped += _apply_path_replacements_to_block(blk, path_replacements)

    out_bytes = efx.serialize()
    rdb = recompute_double_buffer(out_bytes)
    out_bytes = rdb[0] if isinstance(rdb, tuple) else rdb

    # Round-trip verify
    rt = EFXFile.parse(out_bytes)
    if len(rt.main) != len(efx.main):
        raise RuntimeError("EFX round-trip entry count mismatch")

    dst = pathlib.Path(out_path)
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_bytes(out_bytes)
    return {
        "source": str(src),
        "out_path": str(dst.resolve()),
        "bytes": len(out_bytes),
        "patches_applied": len(applied),
        "paths_remapped": paths_remapped,
        "details": applied,
        "roundtrip_ok": True,
    }


def _tint_rgba(
    orig: list[int] | tuple[int, ...],
    target_rgb: tuple[int, int, int],
    preserve_alpha: bool = True,
    preserve_luma: bool = True,
) -> list[int]:
    r0, g0, b0, a0 = int(orig[0]), int(orig[1]), int(orig[2]), int(orig[3])
    tr, tg, tb = target_rgb
    if preserve_luma:
        # Preserve original luminance ratio so dark contours stay dark and white cores stay bright
        luma = (0.299 * r0 + 0.587 * g0 + 0.114 * b0) / 255.0
        t_max = max(tr, tg, tb, 1) / 255.0
        scale = min(1.35, luma / max(t_max, 0.25))
        nr = max(0, min(255, int(round(tr * scale))))
        ng = max(0, min(255, int(round(tg * scale))))
        nb = max(0, min(255, int(round(tb * scale))))
    else:
        nr, ng, nb = tr, tg, tb
    na = a0 if preserve_alpha else 255
    return [nr, ng, nb, na]


def recolor_efx(
    efx_path: str | pathlib.Path,
    out_path: str | pathlib.Path,
    target_rgb: tuple[int, int, int] | list[int],
    preserve_alpha: bool = True,
    preserve_luma: bool = True,
    brightness_scale: float = 1.0,
    entries: list[int] | None = None,
    clear_epv_slots: bool = False,
) -> dict[str, Any]:
    """Batch-recolor RGBA color fields and optional brightness/EPV slots in an .efx."""
    if len(target_rgb) != 3:
        raise ValueError(f"target_rgb must have 3 ints (0..255), got {target_rgb}")
    trgb = (
        max(0, min(255, int(target_rgb[0]))),
        max(0, min(255, int(target_rgb[1]))),
        max(0, min(255, int(target_rgb[2]))),
    )
    src = pathlib.Path(efx_path)
    efx = EFXFile.parse(src.read_bytes())
    wanted = set(entries) if entries is not None else None

    colors_changed = 0
    brightness_changed = 0
    epv_slots_cleared = 0

    for ei, entry in enumerate(efx.main):
        if wanted is not None and ei not in wanted:
            continue
        for blk in getattr(entry, "attr_blocks", None) or ():
            h = int(blk.type_hash)
            try:
                dec = blk.decode()
            except Exception:
                continue
            if not isinstance(dec, dict):
                continue

            modified = False
            for ck in ("color", "colorRange", "emissiveColor", "color1", "color2", "colorSpecular", "colorSheet"):
                cv = dec.get(ck)
                if isinstance(cv, (list, tuple)) and len(cv) == 4 and all(isinstance(x, int) for x in cv):
                    dec[ck] = _tint_rgba(cv, trgb, preserve_alpha=preserve_alpha, preserve_luma=preserve_luma)
                    colors_changed += 1
                    modified = True

            if h == RIBBONBLADE:
                for subk in ("head", "tailEnd"):
                    subd = dec.get(subk)
                    if isinstance(subd, dict):
                        for ck in ("color1", "color2"):
                            cv = subd.get(ck)
                            if isinstance(cv, (list, tuple)) and len(cv) == 4 and all(isinstance(x, int) for x in cv):
                                subd[ck] = _tint_rgba(cv, trgb, preserve_alpha=preserve_alpha, preserve_luma=preserve_luma)
                                colors_changed += 1
                                modified = True
                        if clear_epv_slots and "epvColorSlot" in subd and int(subd["epvColorSlot"]) != 0:
                            subd["epvColorSlot"] = 0
                            epv_slots_cleared += 1
                            modified = True

            if h == TUBELIGHT:
                for pk in ("headColor", "tailColor"):
                    if isinstance(dec.get(pk), int):
                        u = int(dec[pk]) & 0xFFFFFFFF
                        orig = [u & 0xFF, (u >> 8) & 0xFF, (u >> 16) & 0xFF, (u >> 24) & 0xFF]
                        nr, ng, nb, na = _tint_rgba(orig, trgb, preserve_alpha=preserve_alpha, preserve_luma=preserve_luma)
                        nu = nr | (ng << 8) | (nb << 16) | (na << 24)
                        dec[pk] = nu - 0x100000000 if nu >= 0x80000000 else nu
                        colors_changed += 1
                        modified = True

            if abs(float(brightness_scale) - 1.0) > 1e-6:
                for bk in _BRIGHTNESS_KEYS:
                    if isinstance(dec.get(bk), float):
                        dec[bk] = float(dec[bk]) * float(brightness_scale)
                        brightness_changed += 1
                        modified = True

            if clear_epv_slots:
                for ek in _EPV_SLOT_KEYS:
                    if isinstance(dec.get(ek), int) and int(dec[ek]) != 0:
                        dec[ek] = 0
                        epv_slots_cleared += 1
                        modified = True

            if modified:
                _encode_block(blk, dec)

    out_bytes = efx.serialize()
    rdb = recompute_double_buffer(out_bytes)
    out_bytes = rdb[0] if isinstance(rdb, tuple) else rdb
    rt = EFXFile.parse(out_bytes)
    if len(rt.main) != len(efx.main):
        raise RuntimeError("EFX recolor round-trip mismatch")

    dst = pathlib.Path(out_path)
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_bytes(out_bytes)
    return {
        "source": str(src),
        "out_path": str(dst.resolve()),
        "target_rgb": list(trgb),
        "colors_changed": colors_changed,
        "brightness_changed": brightness_changed,
        "epv_slots_cleared": epv_slots_cleared,
        "bytes": len(out_bytes),
        "roundtrip_ok": True,
    }


def _pack_mrl3_property(buf: bytearray, off: int, type_str: str, value: Any) -> None:
    if type_str == "bbool":
        struct.pack_into("<I", buf, off, 1 if bool(value) else 0)
    elif type_str == "uint":
        struct.pack_into("<I", buf, off, int(value) & 0xFFFFFFFF)
    elif type_str == "float":
        struct.pack_into("<f", buf, off, float(value))
    elif type_str and type_str.startswith("float["):
        n = int(type_str[6:-1])
        vals = list(value) if isinstance(value, (list, tuple)) else [float(value)] * n
        if len(vals) < n:
            vals = vals + [0.0] * (n - len(vals))
        struct.pack_into(f"<{n}f", buf, off, *[float(x) for x in vals[:n]])
    else:
        raise ValueError(f"Unsupported MRL3 CB property type: {type_str!r}")


def patch_mrl3(
    mrl3_path: str | pathlib.Path,
    out_path: str | pathlib.Path,
    params: dict[str, Any] | None = None,
    textures: dict[str, str] | None = None,
    material_index: int | None = None,
) -> dict[str, Any]:
    """Patch CB float/bool/uint parameters and/or texture strings in-place inside an .mrl3."""
    src = pathlib.Path(mrl3_path)
    raw = src.read_bytes()
    buf = bytearray(raw)

    f = io.BytesIO(raw)
    material_count, material_offset, texture_count, texture_offset = _read_header(f)

    f.seek(material_offset)
    mat_infos = [_read_material_info(f) for _ in range(material_count)]

    params_patched: list[dict[str, Any]] = []
    textures_patched: list[dict[str, Any]] = []

    for mi, (_name_h, mmtr_hash, resource_count, block_offset) in enumerate(mat_infos):
        if material_index is not None and mi != int(material_index):
            continue
        if resource_count % 2 != 0:
            continue

        tex_lut = texture_resource_codes(mmtr_hash) or {}
        cb_lut = cb_resource_codes(mmtr_hash) or {}
        n = resource_count // 2

        for k in range(n):
            off = block_offset + k * 16
            _res_code, res_hash, res_value, _unkn = struct.unpack_from("<4I", buf, off)
            key = res_hash >> 12

            if textures and key in tex_lut:
                tname = tex_lut[key]
                if tname in textures and 0 < res_value <= texture_count:
                    new_tex = strip_known_ext(norm_game_rel(str(textures[tname]))).replace("/", "\\")
                    enc = new_tex.encode("ascii", errors="replace")
                    max_len = _TEXTURE_ENTRY_SIZE - 16 - 1
                    if len(enc) > max_len:
                        raise ValueError(f"Texture path too long ({len(enc)} > {max_len}): {new_tex}")
                    str_off = texture_offset + (res_value - 1) * _TEXTURE_ENTRY_SIZE + 16
                    buf[str_off : str_off + _TEXTURE_ENTRY_SIZE - 16] = enc + b"\x00" * (_TEXTURE_ENTRY_SIZE - 16 - len(enc))
                    textures_patched.append({"material_index": mi, "slot": tname, "path": new_tex})
                continue

            if params and key in cb_lut:
                cb_name = cb_lut[key]
                layout = cb_field_layout(mmtr_hash, cb_name) or ()
                for _t_hash, field_name, type_str, field_offset in layout:
                    if field_name in params:
                        abs_off = block_offset + res_value + field_offset
                        _pack_mrl3_property(buf, abs_off, type_str, params[field_name])
                        params_patched.append({
                            "material_index": mi,
                            "field": field_name,
                            "type": type_str,
                            "value": params[field_name],
                        })

    out_bytes = bytes(buf)
    # Round-trip verify with mrl3_reader
    rt_mats = read_materials(out_bytes)
    if len(rt_mats) != len(read_materials(raw)):
        raise RuntimeError("MRL3 round-trip material count mismatch")

    dst = pathlib.Path(out_path)
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_bytes(out_bytes)
    return {
        "source": str(src),
        "out_path": str(dst.resolve()),
        "bytes": len(out_bytes),
        "params_patched": params_patched,
        "textures_patched": textures_patched,
        "roundtrip_ok": True,
    }


def patch_epv3(
    epv_path: str | pathlib.Path,
    out_path: str | pathlib.Path,
    updates: list[dict[str, Any]] | None = None,
    path_replacements: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Declaratively patch .epv3 records (paths, bone_id, position, rotation) with round-trip verification.

    Each update item:
      {"group_id": 110, "record_id": 0, "set": {"paths": ["vfx\\efx\\..."], "bone_id": 30}}
    """
    src = pathlib.Path(epv_path)
    epv = EPVFile.parse(src.read_bytes())

    records_updated = 0
    paths_remapped = 0

    for upd in updates or ():
        gid = upd.get("group_id")
        rid = upd.get("record_id")
        set_map = upd.get("set") or {}
        matched = False
        for g in epv.groups:
            if gid is not None and int(g.groupID) != int(gid):
                continue
            for r in g.records:
                if rid is not None and int(r.recordID) != int(rid):
                    continue
                matched = True
                if "paths" in set_map:
                    p_in = list(set_map["paths"])
                    padded = [_to_mhw_path(str(x)) for x in p_in[:4]]
                    while len(padded) < 4:
                        padded.append("")
                    r.packed_path = padded
                if "bone_id" in set_map:
                    r.boneID = int(set_map["bone_id"])
                if "position" in set_map and len(set_map["position"]) == 3:
                    r.position = tuple(float(x) for x in set_map["position"])
                if "rotation" in set_map and len(set_map["rotation"]) == 3:
                    r.rotation = tuple(float(x) for x in set_map["rotation"])
                records_updated += 1
        if not matched:
            raise ValueError(f"EPV update matched no record: group_id={gid}, record_id={rid}")

    if path_replacements:
        norm_reps = [(_to_mhw_path(k), _to_mhw_path(v)) for k, v in path_replacements.items() if k]
        for g in epv.groups:
            for r in g.records:
                for i, p in enumerate(r.packed_path):
                    if not p:
                        continue
                    new_p = p
                    for old_sub, new_sub in norm_reps:
                        if old_sub in new_p:
                            new_p = new_p.replace(old_sub, new_sub)
                    if new_p != p:
                        r.packed_path[i] = new_p
                        paths_remapped += 1

    out_bytes = epv.serialize()
    rt = EPVFile.parse(out_bytes)
    if len(rt.groups) != len(epv.groups):
        raise RuntimeError("EPV3 round-trip group count mismatch")

    dst = pathlib.Path(out_path)
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_bytes(out_bytes)
    return {
        "source": str(src),
        "out_path": str(dst.resolve()),
        "bytes": len(out_bytes),
        "records_updated": records_updated,
        "paths_remapped": paths_remapped,
        "roundtrip_ok": True,
    }
