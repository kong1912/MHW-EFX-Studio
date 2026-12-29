"""Tier 2 Headless Blender EEVEE Dual-Background 3D VFX Mesh Renderer.

Renders any .mod3 (+ paired .mrl3 + decoded .tex maps) on BOTH bright Daylight
and Dark studio backgrounds side-by-side using Blender EEVEE headless, without
requiring MHW Model Editor to be installed.
"""

from __future__ import annotations

import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
from typing import Any

_STUDIO_PARENT = str(pathlib.Path(__file__).resolve().parent.parent)
if _STUDIO_PARENT not in sys.path:
    sys.path.insert(0, _STUDIO_PARENT)

from .paths import STUDIO_ROOT, default_chunk_root, find_workspace_root, norm_game_rel
from .tex_decode import batch_decode_tex_files, parse_tex_header

_BLENDER_WORKER_SCRIPT = r'''
import json, math, os, struct, sys
import bpy
from mathutils import Vector

cfg_path = sys.argv[sys.argv.index("--") + 1]
cfg = json.loads(open(cfg_path, "r", encoding="utf-8").read())

bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene
avail_engines = {item.identifier for item in scene.render.bl_rna.properties["engine"].enum_items}
scene.render.engine = "BLENDER_EEVEE_NEXT" if "BLENDER_EEVEE_NEXT" in avail_engines else "BLENDER_EEVEE"
scene.render.resolution_x = int(cfg["size"])
scene.render.resolution_y = int(cfg["size"])
scene.render.resolution_percentage = 100
scene.render.image_settings.file_format = "PNG"

# Load .mod3 vertices + UVs + faces directly
data = open(cfg["mod3_path"], "rb").read()
nb, n_meshes, n_mats = struct.unpack_from("<HHH", data, 6)
bo, go, mo, mesh_off, vert_off, face_off = struct.unpack_from("<6Q", data, 0x30)

all_min = Vector((1e9, 1e9, 1e9))
all_max = Vector((-1e9, -1e9, -1e9))

# Build emissive/alpha material (with clean procedural rim/solid fallback when no UVs)
mat = bpy.data.materials.new("VFX_Preview_Mat")
mat.use_nodes = True
nt = mat.node_tree
nt.nodes.clear()
out_node = nt.nodes.new("ShaderNodeOutputMaterial")
mix_sh = nt.nodes.new("ShaderNodeMixShader")
transp = nt.nodes.new("ShaderNodeBsdfTransparent")
emiss = nt.nodes.new("ShaderNodeEmission")
fresnel = nt.nodes.new("ShaderNodeLayerWeight")
fresnel.inputs["Blend"].default_value = 0.35
emi_strength = max(1.2, float(cfg.get("emissive_strength", 2.5)))
emiss.inputs["Strength"].default_value = emi_strength
nt.links.new(transp.outputs["BSDF"], mix_sh.inputs[1])
nt.links.new(emiss.outputs["Emission"], mix_sh.inputs[2])
nt.links.new(mix_sh.outputs["Shader"], out_node.inputs["Surface"])

tex_png = cfg.get("tex_png")
if tex_png and os.path.isfile(tex_png):
    img = bpy.data.images.load(tex_png)
    tex_node = nt.nodes.new("ShaderNodeTexImage")
    tex_node.image = img
    nt.links.new(tex_node.outputs["Color"], emiss.inputs["Color"])
    nt.links.new(tex_node.outputs["Alpha"], mix_sh.inputs["Fac"])
else:
    emiss.inputs["Color"].default_value = (0.28, 0.72, 1.0, 1.0)
    nt.links.new(fresnel.outputs["Facing"], mix_sh.inputs["Fac"])

total_faces_built = 0
for mi in range(n_meshes):
    base = mesh_off + mi * 0x50
    _sf, vcount, _gid, _mid = struct.unpack_from("<HHHH", data, base)
    bsize = data[base + 0x0E]
    v_sub = struct.unpack_from("<I", data, base + 0x10)[0]
    v_buf_off = struct.unpack_from("<I", data, base + 0x14)[0]
    f_off = struct.unpack_from("<I", data, base + 0x1C)[0]
    f_cnt = struct.unpack_from("<I", data, base + 0x20)[0]
    if bsize < 12 or vcount == 0 or f_cnt < 3:
        continue
    v_base = vert_off + v_buf_off + v_sub * bsize
    f_base = face_off + f_off * 2
    if v_base + vcount * bsize > len(data) or f_base + f_cnt * 2 > len(data):
        continue

    verts = []
    uvs = []
    for vi in range(vcount):
        vo = v_base + vi * bsize
        gx, gy, gz = struct.unpack_from("<fff", data, vo)
        v = Vector((gx * 0.01, -gz * 0.01, gy * 0.01))
        verts.append(v)
        for k in range(3):
            all_min[k] = min(all_min[k], v[k])
            all_max[k] = max(all_max[k], v[k])
        # Half-float UV1 at +0x14 on standard 24/28/32-byte VFX vertices
        if bsize >= 24:
            u, vv = struct.unpack_from("<ee", data, vo + 0x14)
            u = u if math.isfinite(u) else 0.5
            vv = vv if math.isfinite(vv) else 0.5
            uvs.append((u, 1.0 - vv))
        else:
            uvs.append((0.5, 0.5))

    faces = []
    for ti in range(0, f_cnt - 2, 3):
        ra, rb, rc = struct.unpack_from("<HHH", data, f_base + ti * 2)
        a = ra - v_sub if ra >= v_sub else ra
        b = rb - v_sub if rb >= v_sub else rb
        c = rc - v_sub if rc >= v_sub else rc
        if 0 <= a < vcount and 0 <= b < vcount and 0 <= c < vcount and len({a, b, c}) == 3:
            faces.append((a, b, c))

    if not faces:
        continue
    total_faces_built += len(faces)
    me = bpy.data.meshes.new(f"vfx_mesh_{mi}")
    me.from_pydata(verts, [], faces)
    if uvs:
        uv_layer = me.uv_layers.new(name="UVMap")
        for poly in me.polygons:
            for li in poly.loop_indices:
                vi = me.loops[li].vertex_index
                uv_layer.data[li].uv = uvs[vi]
    me.update()
    me.materials.append(mat)
    ob = bpy.data.objects.new(f"vfx_mesh_{mi}", me)
    scene.collection.objects.link(ob)

if total_faces_built == 0:
    raise RuntimeError(f"Loaded 0 faces from {cfg['mod3_path']}")

center = (all_min + all_max) * 0.5
extent = max((all_max - all_min).length, 0.5)

cam_data = bpy.data.cameras.new("Cam")
cam = bpy.data.objects.new("Cam", cam_data)
scene.collection.objects.link(cam)
scene.camera = cam

world = bpy.data.worlds.new("StudioWorld")
scene.world = world
world.use_nodes = True
bg_node = world.node_tree.nodes.get("Background")

views = cfg.get("views") or [
    {"name": "3q", "offset": [0.85, -1.15, 0.55], "out_day": cfg["out_day"], "out_dark": cfg["out_dark"]},
]

for vw in views:
    ox, oy, oz = vw["offset"]
    cam.location = center + Vector((extent * ox, extent * oy, extent * oz))
    direction = center - cam.location
    cam.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()

    # Pass 1: Daylight
    bg_node.inputs[0].default_value = (0.72, 0.78, 0.86, 1.0)
    bg_node.inputs[1].default_value = 1.0
    scene.render.filepath = vw["out_day"]
    bpy.ops.render.render(write_still=True)

    # Pass 2: Dark
    bg_node.inputs[0].default_value = (0.02, 0.025, 0.04, 1.0)
    bg_node.inputs[1].default_value = 1.0
    scene.render.filepath = vw["out_dark"]
    bpy.ops.render.render(write_still=True)

print("EEVEE_DUAL_OK")
'''


def find_blender_exe() -> pathlib.Path | None:
    env_b = os.environ.get("MHW_BLENDER_EXE", "").strip()
    if env_b and pathlib.Path(env_b).is_file():
        return pathlib.Path(env_b)
    ws = find_workspace_root()
    cands = [
        ws / "tools" / "blender-4.5.9-windows-x64" / "blender.exe",
        pathlib.Path(r"C:\Program Files (x86)\Steam\steamapps\common\Blender\blender.exe"),
    ]
    for c in cands:
        if c.is_file():
            return c
    which_b = shutil.which("blender")
    if which_b:
        return pathlib.Path(which_b)
    return None


def render_eevee_dual_preview(
    mod3_path: str | pathlib.Path,
    out_png: str | pathlib.Path,
    size: int = 448,
    mod_root: str | pathlib.Path | None = None,
    chunk_root: str | pathlib.Path | None = None,
    angles: int = 1,
) -> dict[str, Any]:
    """Render a .mod3 (+ paired .mrl3 textures if present) side-by-side Daylight vs Dark in Blender EEVEE.

    angles=1: single 3/4 view (Daylight | Dark)
    angles=3: Front / Side / Top turntable strip (Daylight row on top, Dark row on bottom)
    """
    from PIL import Image, ImageDraw
    from efx_format.material.mrl3_reader import read_materials

    mp = pathlib.Path(mod3_path).resolve()
    if not mp.is_file():
        raise FileNotFoundError(f"MOD3 not found: {mp}")
    blender = find_blender_exe()
    if blender is None:
        raise FileNotFoundError("Could not find Blender executable for EEVEE preview")

    cr = pathlib.Path(chunk_root) if chunk_root else default_chunk_root()
    mr = pathlib.Path(mod_root) if mod_root else mp.parent

    tmp = pathlib.Path(tempfile.mkdtemp(prefix="mhw_efx_eevee_"))
    try:
        # Optional paired .mrl3 lookup for emissive strength & first texture (full-res into temp dir)
        tex_png = None
        emi_strength = 2.5
        mrl3_cand = mp.with_suffix(".mrl3")
        if mrl3_cand.is_file():
            try:
                mats = read_materials(mrl3_cand.read_bytes())
                if mats:
                    m0 = mats[0]
                    for k, v in (m0.get("params") or {}).items():
                        if "emissive" in k.lower() and "factor" in k.lower():
                            if isinstance(v, (list, tuple)):
                                peak = max(float(x) for x in v[:3])
                                emi_strength = max(0.35, min(6.0, peak if peak > 0 else 0.35))
                    for raw_tp in (m0.get("textures") or {}).values():
                        rel = norm_game_rel(str(raw_tp))
                        if not rel:
                            continue
                        cand_rel = rel if rel.lower().endswith(".tex") else (rel + ".tex")
                        for base in (mr / "nativePC", mr, cr):
                            if base is None:
                                continue
                            tp = base / cand_rel
                            if tp.is_file():
                                hdr = parse_tex_header(tp.read_bytes())
                                if hdr:
                                    dec = batch_decode_tex_files(
                                        [("eevee0", tp, hdr)],
                                        out_dir=tmp / "tex",
                                        thumb_size=None,
                                    )
                                    info = dec.get("eevee0")
                                    if info and info.get("thumb_path"):
                                        tex_png = info["thumb_path"]
                                break
                        if tex_png:
                            break
            except Exception:
                pass

        n_angles = 3 if int(angles) >= 3 else 1
        if n_angles == 3:
            view_defs = [
                ("FRONT", [0.0, -1.45, 0.25]),
                ("SIDE",  [1.45, 0.0,  0.25]),
                ("TOP",   [0.0, -0.35, 1.45]),
            ]
        else:
            view_defs = [("3/4", [0.85, -1.15, 0.55])]

        views_cfg = []
        for idx, (vlabel, offset) in enumerate(view_defs):
            views_cfg.append({
                "name": vlabel,
                "offset": offset,
                "out_day": str(tmp / f"day_{idx}.png"),
                "out_dark": str(tmp / f"dark_{idx}.png"),
            })

        cfg_file = tmp / "cfg.json"
        worker_py = tmp / "worker.py"
        cfg_file.write_text(
            json.dumps({
                "mod3_path": str(mp),
                "tex_png": tex_png,
                "emissive_strength": emi_strength,
                "size": size,
                "out_day": views_cfg[0]["out_day"],
                "out_dark": views_cfg[0]["out_dark"],
                "views": views_cfg,
            }),
            encoding="utf-8",
        )
        worker_py.write_text(_BLENDER_WORKER_SCRIPT, encoding="utf-8")

        proc = subprocess.run(
            [str(blender), "-b", "--factory-startup", "--python-exit-code", "1", "--python", str(worker_py), "--", str(cfg_file)],
            capture_output=True,
            text=True,
            check=False,
        )
        missing_out = [
            v["out_day"] for v in views_cfg if not pathlib.Path(v["out_day"]).is_file()
        ] + [
            v["out_dark"] for v in views_cfg if not pathlib.Path(v["out_dark"]).is_file()
        ]
        if proc.returncode != 0 or missing_out:
            raise RuntimeError(f"Blender EEVEE render failed ({proc.returncode}):\n{proc.stderr[-1200:]}")

        pad = 10
        hdr_h = 34
        if n_angles == 1:
            im_day = Image.open(views_cfg[0]["out_day"]).convert("RGB")
            im_dark = Image.open(views_cfg[0]["out_dark"]).convert("RGB")
            W = pad * 3 + size * 2
            H = hdr_h + pad * 2 + size
            sheet = Image.new("RGB", (W, H), (20, 23, 29))
            draw = ImageDraw.Draw(sheet)
            draw.rectangle([0, 0, W, hdr_h], fill=(32, 37, 46))
            draw.text((12, 10), f"Dual-BG EEVEE 3D Preview: {mp.name}  (emi={emi_strength:.2f})", fill=(235, 240, 250))
            sheet.paste(im_day, (pad, hdr_h + pad))
            sheet.paste(im_dark, (pad * 2 + size, hdr_h + pad))
            draw.text((pad + 8, hdr_h + pad + 8), "DAYLIGHT", fill=(20, 25, 30))
            draw.text((pad * 2 + size + 8, hdr_h + pad + 8), "DARK", fill=(230, 235, 245))
        else:
            W = pad * (n_angles + 1) + size * n_angles
            H = hdr_h + pad * 3 + size * 2
            sheet = Image.new("RGB", (W, H), (20, 23, 29))
            draw = ImageDraw.Draw(sheet)
            draw.rectangle([0, 0, W, hdr_h], fill=(32, 37, 46))
            draw.text((12, 10), f"EEVEE 3-Angle Turntable: {mp.name}  (emi={emi_strength:.2f})", fill=(235, 240, 250))
            for idx, v in enumerate(views_cfg):
                x = pad + idx * (size + pad)
                y_day = hdr_h + pad
                y_dark = hdr_h + pad * 2 + size
                sheet.paste(Image.open(v["out_day"]).convert("RGB"), (x, y_day))
                sheet.paste(Image.open(v["out_dark"]).convert("RGB"), (x, y_dark))
                draw.text((x + 8, y_day + 8), f"DAYLIGHT {v['name']}", fill=(20, 25, 30))
                draw.text((x + 8, y_dark + 8), f"DARK {v['name']}", fill=(230, 235, 245))

        out = pathlib.Path(out_png)
        out.parent.mkdir(parents=True, exist_ok=True)
        sheet.save(out, "PNG", optimize=True)
        return {
            "mode": "eevee",
            "mod3": str(mp),
            "tex_png": tex_png,
            "emissive_strength": emi_strength,
            "angles": n_angles,
            "out_png": str(out.resolve()),
        }
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
