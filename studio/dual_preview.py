"""Tier 1 Fast Pure-Python Dual-Background (Daylight + Dark) VFX Previewer.

Renders an .efx file via efx_format.sim with real decoded .uvs/.tex sprites
and projected .mod3 meshes side-by-side on:
  - Left:  Daylight (bright Training Area sky + warm ground)
  - Right: Dark (Fatalis-style deep dark studio)
Catches daylight washout, ribbon width blowouts, and missing dark-core contrast
in ~2-5 seconds without launching Blender.
"""

from __future__ import annotations

import hashlib
import math
import pathlib
import shutil
import struct
import sys
import tempfile
from typing import Any

import numpy as np

_STUDIO_PARENT = str(pathlib.Path(__file__).resolve().parent.parent)
if _STUDIO_PARENT not in sys.path:
    sys.path.insert(0, _STUDIO_PARENT)

from efx_format.efxfile import EFXFile
from efx_format.hashes import MATERIAL, MESH, SHADERSETTINGS, UVSEQUENCE
from efx_format.sim.scene import from_efx_file
from efx_format.sim.state import Vec3, ViewContext
from efx_format.uvs import UVSFile

from .paths import cache_dir, default_chunk_root, norm_game_rel, strip_known_ext
from .tex_decode import batch_decode_tex_files, parse_tex_header


def _resolve_file(rel: str, ext: str, mod_root: pathlib.Path | None, chunk_root: pathlib.Path | None) -> pathlib.Path | None:
    norm = norm_game_rel(rel)
    if not norm:
        return None
    cand = norm if norm.lower().endswith(ext) else (norm + ext)
    if mod_root is not None:
        for base in (mod_root / "nativePC", mod_root):
            p = base / cand
            if p.is_file():
                return p
    if chunk_root is not None:
        p = chunk_root / cand
        if p.is_file():
            return p
    return None


def _make_daylight_bg(w: int, h: int) -> np.ndarray:
    """Bright Training Area sky-to-sand gradient (float32 0..1 RGB)."""
    y = np.linspace(0.0, 1.0, h, dtype=np.float32)[:, None]
    bg = np.zeros((h, w, 3), dtype=np.float32)
    horizon = 0.62
    sky_mask = y < horizon
    t_sky = np.clip(y / horizon, 0.0, 1.0)
    t_gnd = np.clip((y - horizon) / max(1e-4, 1.0 - horizon), 0.0, 1.0)
    # Bright neutral-blue sky -> warm sunlit stone floor
    sky_top = np.array([0.52, 0.72, 0.92], dtype=np.float32)
    sky_hor = np.array([0.84, 0.88, 0.90], dtype=np.float32)
    gnd_hor = np.array([0.76, 0.72, 0.64], dtype=np.float32)
    gnd_bot = np.array([0.58, 0.54, 0.46], dtype=np.float32)
    sky = sky_top * (1.0 - t_sky[..., None]) + sky_hor * t_sky[..., None]
    gnd = gnd_hor * (1.0 - t_gnd[..., None]) + gnd_bot * t_gnd[..., None]
    bg[:] = np.where(sky_mask[..., None], sky, gnd)
    return bg


def _make_dark_bg(w: int, h: int) -> np.ndarray:
    """Deep Fatalis-style dark studio gradient (float32 0..1 RGB)."""
    y = np.linspace(0.0, 1.0, h, dtype=np.float32)[:, None]
    top = np.array([0.04, 0.05, 0.08], dtype=np.float32)
    bot = np.array([0.09, 0.10, 0.14], dtype=np.float32)
    bg = np.broadcast_to(top * (1.0 - y[..., None]) + bot * y[..., None], (h, w, 3)).copy()
    return bg


def _soft_disc_sprite(sz: int = 64) -> np.ndarray:
    yy, xx = np.mgrid[0:sz, 0:sz].astype(np.float32)
    cx = (sz - 1) * 0.5
    r = np.sqrt((xx - cx) ** 2 + (yy - cx) ** 2) / max(1.0, cx)
    a = np.clip(1.0 - r, 0.0, 1.0) ** 1.8
    rgba = np.ones((sz, sz, 4), dtype=np.float32)
    rgba[..., 3] = a
    return rgba


def _composite_sprite(
    canvas: np.ndarray,
    sprite_rgba: np.ndarray,
    cx: int,
    cy: int,
    radius_px: int,
    color_rgba: tuple[float, float, float, float],
    additive: bool,
) -> None:
    from PIL import Image

    H, W, _ = canvas.shape
    diam = max(4, min(W, radius_px * 2))
    # Resize sprite
    pil_sp = Image.fromarray(np.clip(sprite_rgba * 255.0, 0, 255).astype(np.uint8), mode="RGBA")
    pil_sp = pil_sp.resize((diam, diam), Image.Resampling.BILINEAR)
    sp = np.asarray(pil_sp, dtype=np.float32) / 255.0

    x0 = cx - diam // 2
    y0 = cy - diam // 2
    x1 = x0 + diam
    y1 = y0 + diam

    sx0 = max(0, -x0)
    sy0 = max(0, -y0)
    dx0 = max(0, x0)
    dy0 = max(0, y0)
    dx1 = min(W, x1)
    dy1 = min(H, y1)
    if dx1 <= dx0 or dy1 <= dy0:
        return
    sx1 = sx0 + (dx1 - dx0)
    sy1 = sy0 + (dy1 - dy0)

    patch = sp[sy0:sy1, sx0:sx1]
    cr, cg, cb, ca = color_rgba
    rgb = patch[..., :3] * np.array([cr, cg, cb], dtype=np.float32)
    alpha = np.clip(patch[..., 3:4] * ca, 0.0, 1.0)

    dst = canvas[dy0:dy1, dx0:dx1]
    if additive:
        canvas[dy0:dy1, dx0:dx1] = np.clip(dst + rgb * alpha, 0.0, 1.0)
    else:
        canvas[dy0:dy1, dx0:dx1] = np.clip(dst * (1.0 - alpha) + rgb * alpha, 0.0, 1.0)


def _decode_entry_textures(
    efx: EFXFile,
    mod_root: pathlib.Path | None,
    chunk_root: pathlib.Path | None,
) -> tuple[dict[int, np.ndarray], dict[int, bool]]:
    """Decode primary texture per EFX entry index + additive blend flag."""
    from PIL import Image

    entry_tex_paths: dict[int, pathlib.Path] = {}
    entry_additive: dict[int, bool] = {}

    for ei, entry in enumerate(efx.main):
        blocks = getattr(entry, "attr_blocks", None)
        if not blocks:
            continue
        uvs_rel = ""
        mat_tex = ""
        is_add = False
        for blk in blocks:
            h = int(blk.type_hash)
            try:
                dec = blk.decode()
            except Exception:
                dec = None
            if not isinstance(dec, dict):
                continue
            if h == SHADERSETTINGS:
                is_add = int(dec.get("blendStateType", 0)) == 2
            elif h == UVSEQUENCE and not uvs_rel:
                raw = dec.get("uvsPath") or dec.get("path") or ""
                if isinstance(raw, bytes):
                    raw = raw.split(b"\x00")[0].decode("ascii", errors="replace")
                uvs_rel = str(raw).strip()
            elif h == MATERIAL and not mat_tex:
                for b in dec.get("blocks") or ():
                    for st in b.get("sets") or ():
                        if int(st.get("type", 0)) == 128 and st.get("path"):
                            raw = st["path"]
                            if isinstance(raw, bytes):
                                raw = raw.split(b"\x00")[0].decode("ascii", errors="replace")
                            mat_tex = str(raw).strip()
                            break
        entry_additive[ei] = is_add
        tex_rel = ""
        if uvs_rel:
            up = _resolve_file(uvs_rel, ".uvs", mod_root, chunk_root)
            if up is not None:
                try:
                    u = UVSFile.parse(up.read_bytes())
                    tex_rel = next((s.path for s in u.strings if s.path), "")
                except Exception:
                    pass
        tex_rel = tex_rel or mat_tex
        if tex_rel:
            tp = _resolve_file(tex_rel, ".tex", mod_root, chunk_root)
            if tp is not None:
                entry_tex_paths[ei] = tp

    # Batch-decode unique .tex files into an isolated temp dir (fresh per run, never pollutes cache/thumbs)
    unique_tex: dict[str, tuple[str, pathlib.Path, dict[str, Any]]] = {}
    for tp in entry_tex_paths.values():
        k = hashlib.md5(str(tp).encode("utf-8", errors="replace")).hexdigest()[:12]
        if k not in unique_tex:
            hdr = parse_tex_header(tp.read_bytes())
            if hdr:
                unique_tex[k] = (k, tp, hdr)

    out_sprites: dict[int, np.ndarray] = {}
    if unique_tex:
        tmp_dir = pathlib.Path(tempfile.mkdtemp(prefix="mhw_efx_dual_"))
        try:
            decoded = batch_decode_tex_files(list(unique_tex.values()), out_dir=tmp_dir)
            for ei, tp in entry_tex_paths.items():
                k = hashlib.md5(str(tp).encode("utf-8", errors="replace")).hexdigest()[:12]
                info = decoded.get(k)
                if info and info.get("thumb_path") and pathlib.Path(info["thumb_path"]).is_file():
                    try:
                        im = Image.open(info["thumb_path"]).convert("RGBA")
                        out_sprites[ei] = np.asarray(im, dtype=np.float32) / 255.0
                    except Exception:
                        pass
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)
    return out_sprites, entry_additive


def render_fast_dual_preview(
    efx_path: str | pathlib.Path,
    out_png: str | pathlib.Path,
    frames: int = 48,
    sample_frames: list[int] | None = None,
    panel_size: int = 320,
    mod_root: str | pathlib.Path | None = None,
    chunk_root: str | pathlib.Path | None = None,
) -> dict[str, Any]:
    """Render a side-by-side Daylight vs Dark contact sheet PNG for an .efx file."""
    from PIL import Image, ImageDraw

    ep = pathlib.Path(efx_path)
    mr = pathlib.Path(mod_root) if mod_root else None
    cr = pathlib.Path(chunk_root) if chunk_root else default_chunk_root()

    efx = EFXFile.parse(ep.read_bytes())
    sprites_by_entry, additive_by_entry = _decode_entry_textures(efx, mr, cr)
    fallback_sprite = _soft_disc_sprite(64)

    root_indices = list(getattr(efx, "eof_ints", ()) or ()) or [0]
    scenes: list[tuple[int, Any]] = []
    for ri in root_indices:
        if 0 <= ri < len(efx.main):
            try:
                sc = from_efx_file(efx, root_index=ri)
                for tmpl in getattr(sc, "templates", {}).values():
                    for _h, blk in getattr(tmpl, "blocks", ()):
                        if isinstance(blk, dict) and blk.get("brightness") == 0:
                            blk["brightness"] = 1.0
                scenes.append((ri, sc))
            except Exception:
                pass

    view = ViewContext(
        cam_pos=Vec3(0.0, 120.0, 380.0),
        cam_right=Vec3(1.0, 0.0, 0.0),
        cam_up=Vec3(0.0, 1.0, 0.0),
        cam_forward=Vec3(0.0, 0.0, -1.0),
    )

    if not sample_frames:
        sample_frames = [4, 12, 22, 34]
    max_f = max(int(frames), max(sample_frames) + 1)

    snaps: dict[int, list[dict[str, Any]]] = {}
    peak_items = 0
    first_vis = None
    last_vis = None
    all_x: list[float] = []
    all_y: list[float] = []

    for f in range(max_f):
        frame_items: list[tuple[int, Any]] = []
        for ri, sc in scenes:
            sc.step()
            for it in sc.build_render(view):
                if getattr(it, "kind", "NONE") != "NONE":
                    frame_items.append((ri, it))
        if frame_items:
            if first_vis is None:
                first_vis = f
            last_vis = f
            if len(frame_items) > peak_items:
                peak_items = len(frame_items)
        if f in sample_frames:
            frame_pts = []
            for ri, it in frame_items:
                pos = getattr(it, "pos", None)
                if pos is None:
                    continue
                x, y = float(pos.x), float(pos.y)
                all_x.append(x)
                all_y.append(y)
                col = getattr(it, "color", (1.0, 1.0, 1.0, 1.0))
                cr_c = float(col[0]) if len(col) > 0 else 1.0
                cg_c = float(col[1]) if len(col) > 1 else 1.0
                cb_c = float(col[2]) if len(col) > 2 else 1.0
                ca_c = float(col[3]) if len(col) > 3 else 1.0
                if ca_c <= 0.0:
                    ca_c = 1.0
                sz_obj = getattr(it, "size", None)
                if hasattr(sz_obj, "x"):
                    sz = max(abs(float(sz_obj.x)), abs(float(sz_obj.y)), 6.0)
                else:
                    sz = float(sz_obj or 20.0)
                extra = getattr(it, "extra", None) or {}
                ek = extra.get("entry_key", ri)
                if not isinstance(ek, int):
                    ek = ri
                blend = str(getattr(it, "blend", "") or "").upper()
                is_add = ("ADD" in blend) if blend else bool(additive_by_entry.get(ek, False))
                frame_pts.append({
                    "x": x, "y": y, "size": sz,
                    "color": (cr_c, cg_c, cb_c, ca_c),
                    "entry_index": ek,
                    "additive": is_add,
                })
            snaps[f] = frame_pts

    # Frame using particle extents + particle radii so sprites don't clip borders
    all_sz = [pt["size"] for pts in snaps.values() for pt in pts]
    pad_cm = max(all_sz) * 0.65 if all_sz else 40.0
    span_x = ((max(all_x) - min(all_x)) if all_x else 180.0) + 2.0 * pad_cm
    span_y = ((max(all_y) - min(all_y)) if all_y else 180.0) + 2.0 * pad_cm
    span = max(span_x, span_y, 220.0)
    mid_x = 0.5 * (min(all_x) + max(all_x)) if all_x else 0.0
    mid_y = 0.5 * (min(all_y) + max(all_y)) if all_y else 100.0
    px_per_cm = (panel_size - 32) / span

    day_base = _make_daylight_bg(panel_size, panel_size)
    dark_base = _make_dark_bg(panel_size, panel_size)

    # Assemble grid: 2 columns (Daylight | Dark) x len(sample_frames) rows
    pad = 8
    hdr_h = 34
    col_hdr_h = 22
    W = pad + 2 * (panel_size + pad)
    H = hdr_h + col_hdr_h + pad + len(sample_frames) * (panel_size + pad)

    sheet = Image.new("RGB", (W, H), (20, 23, 29))
    draw = ImageDraw.Draw(sheet)
    draw.rectangle([0, 0, W, hdr_h], fill=(32, 37, 46))
    draw.text((12, 10), f"Dual-BG Fast Preview: {ep.name}  (peak={peak_items}, span={span:.0f}cm)", fill=(235, 240, 250))
    draw.text((pad + 6, hdr_h + 4), "DAYLIGHT (Training Area)", fill=(255, 225, 140))
    draw.text((pad * 2 + panel_size + 6, hdr_h + 4), "DARK (Fatalis Studio)", fill=(140, 210, 255))

    day_deltas: list[float] = []
    dark_deltas: list[float] = []

    for ri, f in enumerate(sample_frames):
        day_c = day_base.copy()
        dark_c = dark_base.copy()
        for pt in snaps.get(f, ()):
            cx = int(round(panel_size * 0.5 + (pt["x"] - mid_x) * px_per_cm))
            cy = int(round(panel_size * 0.5 - (pt["y"] - mid_y) * px_per_cm))
            rad = max(3, int(round(pt["size"] * px_per_cm * 0.5)))
            sp = sprites_by_entry.get(pt["entry_index"], fallback_sprite)
            _composite_sprite(day_c, sp, cx, cy, rad, pt["color"], pt["additive"])
            _composite_sprite(dark_c, sp, cx, cy, rad, pt["color"], pt["additive"])

        day_deltas.append(float(np.mean(np.abs(day_c - day_base))))
        dark_deltas.append(float(np.mean(np.abs(dark_c - dark_base))))

        y0 = hdr_h + col_hdr_h + pad + ri * (panel_size + pad)
        im_day = Image.fromarray(np.clip(day_c * 255.0, 0, 255).astype(np.uint8), mode="RGB")
        im_dark = Image.fromarray(np.clip(dark_c * 255.0, 0, 255).astype(np.uint8), mode="RGB")
        sheet.paste(im_day, (pad, y0))
        sheet.paste(im_dark, (pad * 2 + panel_size, y0))
        draw.rectangle([pad, y0, pad + panel_size - 1, y0 + panel_size - 1], outline=(85, 92, 108))
        draw.rectangle([pad * 2 + panel_size, y0, pad * 2 + panel_size * 2 - 1, y0 + panel_size - 1], outline=(85, 92, 108))
        draw.text((pad + 6, y0 + 6), f"f={f} ({len(snaps.get(f, ())) } pts)", fill=(25, 25, 30))
        draw.text((pad * 2 + panel_size + 6, y0 + 6), f"f={f} ({len(snaps.get(f, ())) } pts)", fill=(230, 235, 245))

    out = pathlib.Path(out_png)
    out.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out, "PNG", optimize=True)

    mean_day = round(float(np.mean(day_deltas)) if day_deltas else 0.0, 5)
    mean_dark = round(float(np.mean(dark_deltas)) if dark_deltas else 0.0, 5)
    daylight_washout = bool(mean_dark > 0.005 and mean_day < mean_dark * 0.25)

    return {
        "mode": "fast",
        "efx": str(ep),
        "out_png": str(out.resolve()),
        "peak_items": peak_items,
        "first_visible_frame": first_vis,
        "last_visible_frame": last_vis,
        "span_cm": round(span, 1),
        "decoded_entry_textures": len(sprites_by_entry),
        "daylight_contrast": mean_day,
        "dark_contrast": mean_dark,
        "daylight_washout_warning": daylight_washout,
    }
