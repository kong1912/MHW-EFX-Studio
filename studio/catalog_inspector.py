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
        "recommended_mod3_stride": 32,
        "recommended_mod3_blockType": "0x0f06033f",
        "recommended_vertex_layout": "UV1 + UV2 + BYTE_COLOR (vertex colour is needed when fVertexAlpha is on)",
        "alpha_coef_layering": "[128, 48..208 (step 16), 5, 0] — dark/under layers 48-112, core 128-160, rim/stars 176-208",
        "hdr_afterimage_recipe": {
            "fBaseMapFactor": [0.6, 0.6, 1.0, 0.57],
            "fEmissiveMapFactor": [11.4, 13.2, 43.0, 0.44],
            "fAlphaEdge": True,
            "bEmissive": True,
        },
        "notes": (
            "With fVertexAlpha on, give the mesh vertex colour (32B 0x0f06033f or 28B 0x818904dc): "
            "28B 0xa5104ca0 without it was invisible in MHW. With fVertexAlpha off, 24B and 28B layouts are fine. "
            "Check fEmissiveMapFactor is non-zero for bright slashes (dark/void layers intentionally use [0,0,0,1]). "
            "alphaCoef byte 1 steps draw order in increments of 16 (48..208)."
        ),
    },
    "VFX_DistDisp_Mt": {
        "alpha_coef_typical": [128, 96, 1, 0],
        "recipe": {
            "fDisplacementFactor": 25.0,
            "fNormalFactor": 0.5,
            "fOpacityFactor": 1.0,
            "fDistortionAngle": 1.0,
            "fDistortion": 0.5,
            "bEmissive": True,
        },
        "notes": "Refractive glass/crystal shard shader; pair with cubemap + normal map for crisp icy facets.",
    },
    "VFX_FakeInner_Mt": {
        "notes": "Self-lit inner-core shader; verify tEmissiveMap is bound and fEmissiveMapFactor > 0.",
    },
    "VFX_DispWave_Mt": {
        "alpha_coef_typical": [128, 96, 1, 0],
        "recipe": {
            "fDetailDisplacement": 5.0,
            "fDistortion": 0.15,
            "fDistortionAngle": 1.0,
            "fOpacityFactor": 2.0,
            "fNormalFactor": 0.5,
        },
        "notes": "Refraction/shockwave distortion ring shader; requires valid normal/distortion map.",
    },
    "VFX_Water_Mt": {
        "alpha_coef_typical": [128, 96, 1, 0],
        "recipe": {
            "fDistortion": 0.25,
            "fNormalFactor": 1.0,
            "fRimRate": 1.0,
            "fRimOpacityPow": 0.75,
            "fRimOpacityFactor": 2.0,
        },
        "notes": "Liquid / icy sheen VFX shader; check normal/flow maps and fRimOpacityFactor for crisp silhouette.",
    },
    "Uber_Mt": {
        "alpha_coef_typical": [128, 96, 4, 0],
        "notes": "Non-VFX HDR emissive weapon/crystal shader; fEmissiveMapFactor 7-25 (up to 120 on flash cores) + fAnimEmitMin/Speed/Wave for animated glow.",
    },
}

PTBEHAVIOR_GOTCHAS: dict[str, dict[str, Any]] = {
    "MhPointLightBehavior": {
        "safe_hints": {
            "mRadius": "Light falloff radius in cm (tight crit sparkle: 50, weapon flash: 100-250, arena strike: 3000-4000).",
            "mEffectiveRadius": "Effective culling radius in cm (keep >= mRadius; crit: 200, weapon: 300-900, arena: 4000).",
            "mIntensity": "Base intensity 30-200 (or animate 1000->30->0 with crit_light_knee TIML preset).",
            "mShadowCast": "Keep 0 on fast weapon flashes for performance.",
        },
        "notes": "Dynamic point light attached to particle; always set finite LIFE on attack calls.",
    },
    "nEffect::MhEffectDecalBehavior": {
        "safe_hints": {
            "mRange": "Slash scar: [5, 850, 100]; circular crater/ice decal: [60-200, 60-200, 60-100].",
            "mPriority": "Draw priority 101-103.",
            "mEmissiveMapFactorIntensity": "Self-glow intensity (e.g. 100.0 for glowing ground scars/frost).",
            "mShadingMode": "Use 1 with glowing/emissive maps; unlit dark albedo without emissive looks like flat black mud.",
        },
        "notes": (
            "Surface-projected decal. Avoid unlit dark albedo + high alpha without emissive "
            "unless an ink/void scar is intended, or it reads as black mud on bright ground."
        ),
    },
    "nEffect::RadialBlurFilterBehavior": {
        "safe_hints": {
            "mBlurWidth": "Negative values (-0.01 to -0.07) pull streaks inward toward center (standard across high-quality LS mods).",
            "mMode": "4 with mColor=[1.5,1.5,1.5,1] for punchy white snap; 1 with mBlurWidth=-0.07 for heavy hit.",
            "mStartZ": "0 for full-screen snap, or 300..1000 for distance-gated bloom blur.",
        },
        "notes": "Screen-space post-process filter; keep lifespan short (<= 15 frames) to avoid motion sickness.",
    },
}

# Curated reusable EFX Entry Archetypes distilled from high-quality LS reference mods (zero third-party paths)
EFX_ENTRY_RECIPES: dict[str, dict[str, Any]] = {
    "layered_timed_mesh": {
        "stack": ["TRANSFORM3D", "PARENTOPTIONS", "SPAWN", "LIFE", "UVCONTROL", "MESH"],
        "jointNo": -1,
        "life": {"typeFlag": 1, "appear": 0, "keep": 40, "vanish": 0},
        "notes": "Pair multiple staggered layers with staggered_overshoot_hold on Mesh.SizeY and alpha_coef byte1 stepped by 16.",
    },
    "flow_refracted_ribbonblade": {
        "stack": ["TRANSFORM3D", "PARENTOPTIONS", "SPAWN", "LIFE", "RIBBONBLADE", "UVSEQUENCE", "ALPHACORRECTION", "SHADERSETTINGS"],
        "blendStateType": 2,
        "life": {"typeFlag": 10, "appear": 0, "keep": 1, "vanish": 24, "indefiniteLifespan": 1},
        "ribbonblade": {"width": 35.0, "length": 5, "interpolationCount": 4, "emissiveStrength": 150.0, "enableFlowmap": 1, "flowSpeed": 0.18},
        "notes": "Keep width * head.size <= 200 cm; optionally add RGBFIRE or REFRACTION for heat/ice distortion trails.",
    },
    "dissolve_burst_mesh": {
        "stack": ["TRANSFORM3D", "PARENTOPTIONS", "SPAWN", "LIFE", "MESH", "ROTATEANIM", "SCALEANIM", "MATERIAL"],
        "jointNo": -1,
        "life": {"typeFlag": 7, "appear": 5, "keep": 0, "vanish": 7},
        "notes": "Fast impact burst mesh; pair with linear_dissolve on VFX_EmissiveFog_Mt.LerpAlphaBMtoEM.",
    },
    "depth_faded_billboard_burst": {
        "stack": ["TRANSFORM3D", "PARENTOPTIONS", "SPAWN", "LIFE", "FADEBYDEPTH", "EMITTERSHAPE3D", "VELOCITY3D", "BILLBOARD3D", "SCALEANIM", "UVSEQUENCE", "SHADERSETTINGS", "REFRACTION"],
        "blendStateType": 2,
        "jointNo": -1,
        "life": {"typeFlag": 1, "appear": 0, "keep": 20, "vanish": 30},
        "notes": "Soft depth-faded sparks/shards burst; pair Billboard3D.SizeX/Y with elastic_wobble_x/y for snappy impact flares.",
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
