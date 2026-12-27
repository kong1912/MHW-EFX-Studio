"""Curated MRL3 & PTBEHAVIOR Gotcha Inspector (pure Python, zero bpy).

Wraps efx_format.material (mrl3_reader, meta, resources) and
efx_format.ptbehavior (catalog, names) without duplicating their tables,
adding verified MHW VFX rules and gotcha warnings.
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
from efx_format.hashes import PTBEHAVIOR
from efx_format.material.meta import material_type_name
from efx_format.material.mrl3_reader import read_materials
from efx_format.ptbehavior.catalog import PTBEHAVIOR_CATALOG
from efx_format.ptbehavior.names import PTBEHAVIOR_NAMES

SHADER_GOTCHAS: dict[str, dict[str, Any]] = {
    "VFX_EmissiveFog_Mt": {
        "required_mod3_stride": 32,
        "required_mod3_blockType": "0x0f06033f",
        "required_vertex_layout": "UV1 + UV2 + BYTE_COLOR",
        "notes": (
            "Meshes with stride=28B (missing UV2) render completely invisible in MHW. "
            "Check fEmissiveMapFactor is non-zero for bright slashes (rift10_glow.mrl3 uses [0,0,0] "
            "and reads dim/dark; rift10_qiliu.mrl3 uses high emissive). alphaCoef controls draw order."
        ),
    },
    "VFX_FakeInner_Mt": {
        "notes": "Self-lit inner-core shader; verify tEmissiveMap is bound and fEmissiveMapFactor > 0.",
    },
    "VFX_DispWave_Mt": {
        "notes": "Refraction/distortion wave shader; requires valid normal/distortion map.",
    },
    "VFX_Water_Mt": {
        "notes": "Liquid VFX shader; check normal/flow maps and alphaCoef transparency flags.",
    },
}

PTBEHAVIOR_GOTCHAS: dict[str, dict[str, Any]] = {
    "MhPointLightBehavior": {
        "safe_hints": {
            "mRadius": "Light falloff radius in cm (typical weapon flash: 250-900 cm).",
            "mEffectiveRadius": "Effective culling radius in cm (keep >= mRadius).",
            "mPriority": "Light slot priority; higher values survive light culling.",
        },
        "notes": "Dynamic point light attached to particle; remember to set finite LIFE on attack calls.",
    },
    "nEffect::MhEffectDecalBehavior": {
        "safe_hints": {
            "mBlendFactor": "Opacity/strength of ground/surface decal.",
            "mEmissiveMapFactorIntensity": "Self-glow intensity for glowing ground scars/frost.",
            "mShadingMode": "Wrong shading mode with dark albedo causes flat black-mud decals.",
        },
        "notes": (
            "Surface-projected decal. Avoid unlit dark albedo + high alpha without emissive "
            "unless an ink/void scar is intended, or it reads as black mud on bright ground."
        ),
    },
    "nEffect::RadialBlurFilterBehavior": {
        "safe_hints": {
            "mBlurWidth": "Screen radial blur width (keep subtle, e.g. 0.02-0.08, for short impact hits).",
            "mBlurStart": "Inner clear radius before blur ramps in.",
        },
        "notes": "Screen-space post-process filter; keep lifespan short (<= 15 frames) to avoid motion sickness.",
    },
}


def inspect_mrl3(source: str | pathlib.Path | bytes) -> dict[str, Any]:
    """Decode an .mrl3 file into human-readable materials + curated VFX gotchas."""
    if isinstance(source, (str, pathlib.Path)):
        p = pathlib.Path(source)
        data = p.read_bytes()
        label = str(p)
    else:
        data = source
        label = "<bytes>"

    mats = read_materials(data)
    n_mat = struct.unpack_from("<I", data, 0x10)[0]
    m_off = struct.unpack_from("<Q", data, 0x20)[0]

    out_mats = []
    for i, m in enumerate(mats):
        sh = int(m["mmtr_hash"])
        sname = material_type_name(sh) or f"0x{sh:08x}"
        alpha_coef = (
            list(data[m_off + i * 0x38 + 0x18 : m_off + i * 0x38 + 0x1C])
            if (m_off and m_off + (i + 1) * 0x38 <= len(data))
            else []
        )
        gotchas: list[str] = []
        shader_info = SHADER_GOTCHAS.get(sname)
        if shader_info:
            gotchas.append(shader_info["notes"])
        params = m.get("params") or {}
        for k, v in params.items():
            if "emissive" in k.lower() and "factor" in k.lower():
                if isinstance(v, (list, tuple)) and all(abs(float(x)) < 1e-5 for x in v[:3]):
                    gotchas.append(f"WARNING: {k} is {v[:3]} (zero emissive -> dark/invisible glow).")
        out_mats.append({
            "index": i,
            "material_name_hash": f"0x{int(m['material_name_hash']):08x}",
            "shader_hash": sh,
            "shader_name": sname,
            "alpha_coef": alpha_coef,
            "textures": m.get("textures") or {},
            "params": params,
            "shader_requirements": {
                k: v for k, v in (shader_info or {}).items() if k != "notes"
            },
            "gotchas": gotchas,
        })

    return {
        "source": label,
        "material_count": len(out_mats),
        "materials": out_mats,
    }


def _extract_param_value(p: dict[str, Any]) -> Any:
    skip = {"unkn", "const0", "t"}
    vals = {k: v for k, v in p.items() if k not in skip}
    if len(vals) == 1:
        v = next(iter(vals.values()))
        if isinstance(v, bytes):
            return v.split(b"\x00")[0].decode("ascii", errors="replace")
        return v
    out = {}
    for k, v in vals.items():
        if isinstance(v, bytes):
            out[k] = v.split(b"\x00")[0].decode("ascii", errors="replace")
        else:
            out[k] = v
    return out


def inspect_ptbehavior(source: str | pathlib.Path | bytes) -> dict[str, Any]:
    """Decode every PTBEHAVIOR block in an .efx into named params + curated gotchas."""
    if isinstance(source, (str, pathlib.Path)):
        p = pathlib.Path(source)
        data = p.read_bytes()
        label = str(p)
    else:
        data = source
        label = "<bytes>"

    efx = EFXFile.parse(data)
    behaviors = []

    for ei, entry in enumerate(efx.main):
        blocks = getattr(entry, "attr_blocks", None)
        if not blocks:
            continue
        for blk in blocks:
            if int(blk.type_hash) != PTBEHAVIOR:
                continue
            dec = blk.decode()
            if not isinstance(dec, dict):
                continue
            raw_bt = dec.get("b_type", b"")
            if isinstance(raw_bt, bytes):
                b_type = raw_bt.split(b"\x00")[0].decode("ascii", errors="replace")
            else:
                b_type = str(raw_bt).rstrip("\x00")

            named_params = []
            for p in dec.get("params") or ():
                raw_h = int(p.get("unkn", 0))
                u32_h = raw_h & 0xFFFFFFFF
                pname = PTBEHAVIOR_NAMES.get(u32_h, f"0x{u32_h:08x}")
                named_params.append({
                    "name": pname,
                    "hash_hex": f"0x{u32_h:08x}",
                    "type_code": int(p.get("t", 0)),
                    "value": _extract_param_value(p),
                })

            gotcha_info = PTBEHAVIOR_GOTCHAS.get(b_type) or {}
            known_count = len(PTBEHAVIOR_CATALOG.get(b_type, ()))
            behaviors.append({
                "entry_index": ei,
                "behavior_type": b_type,
                "catalog_param_count": known_count,
                "params": named_params,
                "safe_hints": gotcha_info.get("safe_hints", {}),
                "notes": gotcha_info.get("notes", ""),
            })

    return {
        "source": label,
        "behavior_count": len(behaviors),
        "behaviors": behaviors,
    }
