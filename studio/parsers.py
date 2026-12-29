"""Pure-Python metadata extractors for MHW VFX assets (.uvs, .mod3, .mrl3, .efx, .epv3).

Reuses efx_format and epv_format from the forked MHW EFX Editor (zero bpy dependency).
"""

from __future__ import annotations

import pathlib
import struct
import sys
from typing import Any

# Ensure tools/mhw_efx_studio is importable in multiprocessing workers
_STUDIO_PARENT = str(pathlib.Path(__file__).resolve().parent.parent)
if _STUDIO_PARENT not in sys.path:
    sys.path.insert(0, _STUDIO_PARENT)

from efx_format.efxfile import EFXFile
from efx_format.hashes import (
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
    UVSEQUENCE,
)
from efx_format.material.meta import material_type_name
from efx_format.material.mrl3_reader import read_materials
from efx_format.uvs import UVSFile
from epv_format.epv import EPVFile

from .paths import norm_game_rel

# Known VFX vertex blockTypes (measured on MHW Iceborne VFX meshes)
BLOCKTYPE_UV1_UV2_BYTECOLOR_32B = 0x0F06033F


def _clean_path(val: Any) -> str:
    if isinstance(val, bytes):
        val = val.split(b"\x00")[0].decode("ascii", errors="replace")
    return norm_game_rel(str(val or "").rstrip("\x00"))


def parse_uvs_meta(data: bytes) -> dict[str, Any] | None:
    try:
        u = UVSFile.parse(data)
    except Exception:
        return None

    strings = []
    string_types = []
    for s in u.strings:
        p = _clean_path(getattr(s, "path", ""))
        t = int(getattr(s, "type", getattr(s, "type_id", 0)))
        if p:
            strings.append(p)
        string_types.append(t)

    group_dynamics = []
    frame_counts = []
    sample_rects: list[tuple[int, tuple[float, float, float, float]]] = []
    for gi, g in enumerate(u.groups):
        dyn = int(getattr(g, "dynamic", 0))
        group_dynamics.append(dyn)
        frames = getattr(g, "frames", ()) or ()
        frame_counts.append(len(frames))
        if gi < 4:
            for fr in frames[:128]:
                uv0 = getattr(fr, "uv0", (0.0, 0.0))
                uv1 = getattr(fr, "uv1", (1.0, 1.0))
                sample_rects.append((gi, (float(uv0[0]), float(uv0[1]), float(uv1[0]), float(uv1[1]))))

    all_type_1 = bool(string_types) and all(t == 1 for t in string_types)
    valid_string_types = (not string_types) or all(t in (1, 2, 3, 4, 5) for t in string_types)
    all_dyn_4 = bool(group_dynamics) and all(d == 4 for d in group_dynamics)
    valid_flags = bool(valid_string_types and (not group_dynamics or all(d > 0 for d in group_dynamics)))
    return {
        "group_count": len(u.groups),
        "total_frames": sum(frame_counts),
        "frame_counts": frame_counts,
        "string_types": string_types,
        "group_dynamics": group_dynamics,
        "all_type_1": all_type_1,
        "all_dyn_4": all_dyn_4,
        "valid_flags": valid_flags,
        "linked_textures": strings,
        "sample_rects": sample_rects,
    }


def parse_mod3_meta(data: bytes) -> dict[str, Any] | None:
    if len(data) < 0x58 or data[:4] != b"MOD\x00":
        return None
    n_bones, n_meshes, n_mats = struct.unpack_from("<HHH", data, 6)
    _bone_off, _grp_off, mat_off, mesh_off = struct.unpack_from("<4Q", data, 0x30)

    mats: list[str] = []
    if mat_off and mat_off + n_mats * 128 <= len(data):
        for i in range(n_mats):
            raw = data[mat_off + 128 * i : mat_off + 128 * (i + 1)]
            mats.append(raw.split(b"\x00")[0].decode("latin1", errors="replace"))

    strides: list[int] = []
    block_types: list[str] = []
    total_verts = 0
    max_verts = 0
    has_uv2_bytecolor = False
    if mesh_off and mesh_off + n_meshes * 0x50 <= len(data):
        for i in range(n_meshes):
            base = mesh_off + i * 0x50
            _sf, vcount, _gid, _mid = struct.unpack_from("<HHHH", data, base)
            bsize = data[base + 0x0E]
            btype = struct.unpack_from("<I", data, base + 0x18)[0]
            total_verts += vcount
            if vcount > max_verts:
                max_verts = vcount
            if bsize not in strides:
                strides.append(int(bsize))
            bt_hex = f"0x{btype:08x}"
            if bt_hex not in block_types:
                block_types.append(bt_hex)
            if bsize == 32 and btype == BLOCKTYPE_UV1_UV2_BYTECOLOR_32B:
                has_uv2_bytecolor = True

    return {
        "bone_count": int(n_bones),
        "mesh_count": int(n_meshes),
        "material_count": int(n_mats),
        "total_verts": int(total_verts),
        "max_verts": int(max_verts),
        "strides": strides,
        "block_types": block_types,
        "has_uv2_bytecolor": has_uv2_bytecolor,
        "materials": mats,
    }


def parse_mrl3_meta(data: bytes) -> dict[str, Any] | None:
    if len(data) < 0x28 or data[:4] != b"MRL\x00":
        return None
    try:
        mats = read_materials(data)
    except Exception:
        return None

    # Read raw alphaCoef bytes from MaterialInfo header (+0x18..+0x1C)
    n_mat = struct.unpack_from("<I", data, 0x10)[0]
    m_off = struct.unpack_from("<Q", data, 0x20)[0]
    alpha_coefs: list[list[int]] = []
    if m_off and m_off + n_mat * 0x38 <= len(data):
        for i in range(n_mat):
            ac = list(data[m_off + i * 0x38 + 0x18 : m_off + i * 0x38 + 0x1C])
            alpha_coefs.append(ac)

    shader_names: list[str] = []
    shader_hashes: list[int] = []
    linked_textures: list[str] = []
    emissive_factors: list[list[float]] = []
    has_zero_emissive = False
    uses_emissive_fog = False

    for m in mats:
        sh = int(m["mmtr_hash"])
        sname = material_type_name(sh) or f"0x{sh:08x}"
        if sh not in shader_hashes:
            shader_hashes.append(sh)
        if sname not in shader_names:
            shader_names.append(sname)
        if "EmissiveFog" in sname:
            uses_emissive_fog = True
        for tpath in (m.get("textures") or {}).values():
            cp = _clean_path(tpath)
            if cp and cp not in linked_textures:
                linked_textures.append(cp)
        params = m.get("params") or {}
        for k, v in params.items():
            if "emissive" in k.lower() and "factor" in k.lower():
                if isinstance(v, (list, tuple)):
                    fv = [round(float(x), 4) for x in v[:4]]
                    emissive_factors.append(fv)
                    if all(abs(x) < 1e-5 for x in fv[:3]):
                        has_zero_emissive = True
                elif isinstance(v, (int, float)):
                    fv = [round(float(v), 4)]
                    emissive_factors.append(fv)
                    if abs(float(v)) < 1e-5:
                        has_zero_emissive = True

    return {
        "material_count": len(mats),
        "shader_names": shader_names,
        "shader_hashes": shader_hashes,
        "uses_emissive_fog": uses_emissive_fog,
        "emissive_factors": emissive_factors,
        "has_zero_emissive": has_zero_emissive,
        "alpha_coefs": alpha_coefs,
        "linked_textures": linked_textures,
    }


def parse_efx_meta(data: bytes) -> dict[str, Any] | None:
    efx = EFXFile.parse(data)

    attr_names: set[str] = set()
    ref_uvs: list[str] = []
    ref_mod3: list[str] = []
    ref_tex: list[str] = []
    timl_entries = 0
    has_tonemap = False
    has_mesh = False
    has_ribbon = False

    for entry in efx.main:
        if getattr(entry, "timl_bytes", b""):
            timl_entries += 1
        blocks = getattr(entry, "attr_blocks", None)
        if not blocks:
            continue
        for blk in blocks:
            h = int(blk.type_hash)
            aname = HASH_TO_NAME.get(h, getattr(blk, "name", None) or f"0x{h:08x}")
            attr_names.add(aname)
            if h == TONEMAPFILTER:
                has_tonemap = True
            elif h == MESH:
                has_mesh = True
            elif h in (RIBBON, RIBBONBLADE, STRAINRIBBON):
                has_ribbon = True

            if h in (
                UVSEQUENCE, MESH, EMITTERSHAPEMESH, MATERIAL,
                RIBBON, RIBBONBLADE, STRAINRIBBON, PLANE, LIGHTNING,
                TUBELIGHT, RGBWATER, TONEMAPFILTER,
            ) or aname in (
                "BILLBOARD3D", "BILLBOARD2D", "COLORCORRECTFILTER",
            ):
                try:
                    dec = blk.decode()
                except Exception:
                    dec = None
                if isinstance(dec, dict):
                    if h == UVSEQUENCE:
                        p = _clean_path(dec.get("path") or dec.get("uvsPath") or "")
                        if p and p not in ref_uvs:
                            ref_uvs.append(p)
                    elif h in (MESH, EMITTERSHAPEMESH):
                        # MESH / EMITTERSHAPEMESH store the .mod3 path in 'path1' (path2 is optional .pl)
                        for key in ("path1", "mod3Path", "modPath", "modelPath", "path"):
                            p = _clean_path(dec.get(key) or "")
                            if p and p not in ref_mod3:
                                ref_mod3.append(p)
                                break
                    elif h == MATERIAL:
                        for b in dec.get("blocks") or ():
                            for st in b.get("sets") or ():
                                if int(st.get("type", 0)) == 128:
                                    p = _clean_path(st.get("path") or "")
                                    if p and p not in ref_tex:
                                        ref_tex.append(p)
                    else:
                        for key in ("path", "flowmapPath", "albedoPath", "cubemapPath", "lutPath"):
                            p = _clean_path(dec.get(key) or "")
                            if p and p not in ref_tex:
                                ref_tex.append(p)

    return {
        "entry_count": len(efx.main),
        "direct_count": len(getattr(efx, "eof_ints", ()) or ()),
        "action_count": len(getattr(efx, "play", ()) or ()),
        "extern_count": len(getattr(efx, "extern", ()) or ()),
        "subselect_count": len(getattr(efx, "subselect", ()) or ()),
        "timl_entries": timl_entries,
        "attr_types": sorted(attr_names),
        "has_mesh": has_mesh,
        "has_ribbon": has_ribbon,
        "has_tonemapfilter": has_tonemap,
        "ref_uvs": ref_uvs,
        "ref_mod3": ref_mod3,
        "ref_tex": ref_tex,
    }


def parse_epv_meta(data: bytes) -> dict[str, Any] | None:
    try:
        epv = EPVFile.parse(data)
    except Exception:
        return None
    ref_efx: list[str] = []
    rec_count = 0
    for g in epv.groups:
        for r in g.records:
            rec_count += 1
            paths = getattr(r, "packed_path", None)
            if paths is None:
                paths = getattr(r, "packed_paths", ()) or ()
            elif isinstance(paths, (str, bytes)):
                paths = (paths,)
            for p in paths:
                cp = _clean_path(p)
                if cp and cp not in ref_efx:
                    ref_efx.append(cp)
    return {
        "group_count": len(epv.groups),
        "record_count": rec_count,
        "trail_count": len(getattr(epv, "trails", ()) or ()),
        "ref_efx": ref_efx,
    }


def parse_efx_file_worker(path_str: str) -> tuple[str, dict[str, Any] | None, str | None]:
    """Top-level picklable worker for multiprocessing .efx metadata parsing."""
    try:
        data = pathlib.Path(path_str).read_bytes()
        return path_str, parse_efx_meta(data), None
    except Exception as exc:
        return path_str, None, f"{type(exc).__name__}: {exc}"
