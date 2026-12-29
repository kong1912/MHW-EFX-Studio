"""MHW .tex header parser, batch TexConv decoder, pixel stats, and thumbnails.

Measured format coverage across all 832 vanilla chunk_combined/vfx/*.tex files:
  2  -> R16G16B16A16_FLOAT (DXGI 10, 8 B/px, VAT position maps)
  7  -> R8G8B8A8_UNORM     (DXGI 28, 4 B/px)
  9  -> R8G8B8A8_UNORM_SRGB(DXGI 29, 4 B/px, sRGB)
  22 -> BC1_UNORM          (DXGI 71, 8 B/4x4)
  23 -> BC1_UNORM_SRGB     (DXGI 72, 8 B/4x4, sRGB)
  24 -> BC4_UNORM          (DXGI 80, 8 B/4x4, single-channel mask)
  25 -> BC4_SNORM          (DXGI 81, 8 B/4x4)
  26 -> BC5_UNORM          (DXGI 83, 16 B/4x4, normal map)
  28 -> BC6H_UF16          (DXGI 95, 16 B/4x4, HDR cube map)
  30 -> BC7_UNORM          (DXGI 98, 16 B/4x4)
  31 -> BC7_UNORM_SRGB     (DXGI 99, 16 B/4x4, sRGB)
"""

from __future__ import annotations

import hashlib
import math
import os
import pathlib
import shutil
import struct
import subprocess
import tempfile
from typing import Any

from .paths import find_texconv, thumbs_dir

# fmt_id -> (name, dxgi_format, is_srgb, is_bc, block_or_pixel_bytes)
TEX_FORMAT_INFO: dict[int, tuple[str, int, bool, bool, int]] = {
    2:  ("R16G16B16A16_FLOAT", 10, False, False, 8),
    7:  ("R8G8B8A8_UNORM",     28, False, False, 4),
    9:  ("R8G8B8A8_UNORM_SRGB",29, True,  False, 4),
    22: ("BC1_UNORM",          71, False, True,  8),
    23: ("BC1_UNORM_SRGB",     72, True,  True,  8),
    24: ("BC4_UNORM",          80, False, True,  8),
    25: ("BC4_SNORM",          81, False, True,  8),
    26: ("BC5_UNORM",          83, False, True,  16),
    28: ("BC6H_UF16",          95, False, True,  16),
    30: ("BC7_UNORM",          98, False, True,  16),
    31: ("BC7_UNORM_SRGB",     99, True,  True,  16),
}

THUMB_SIZE = 160


def is_power_of_two(n: int) -> bool:
    return n > 0 and (n & (n - 1)) == 0


def parse_tex_header(data: bytes) -> dict[str, Any] | None:
    """Parse MHW .tex header (pure Python, zero dependencies)."""
    if len(data) < 0xC0 or data[:4] != b"TEX\x00":
        return None
    mips, width, height = struct.unpack_from("<III", data, 0x14)
    fmt_id = struct.unpack_from("<I", data, 0x24)[0]
    srgb_flag = struct.unpack_from("<I", data, 0x44)[0]  # u32@17
    if mips == 0 or width == 0 or height == 0:
        return None
    mip_table_end = 0xB8 + mips * 8
    if len(data) < mip_table_end:
        return None
    mip0_off = struct.unpack_from("<Q", data, 0xB8)[0]
    mip1_off = struct.unpack_from("<Q", data, 0xC0)[0] if mips > 1 else len(data)
    info = TEX_FORMAT_INFO.get(fmt_id)
    if info:
        fmt_name, dxgi, is_srgb, is_bc, bsize = info
        if is_bc:
            mip0_expected = max(1, (width + 3) // 4) * max(1, (height + 3) // 4) * bsize
        else:
            mip0_expected = width * height * bsize
    else:
        fmt_name, dxgi, is_srgb, is_bc, bsize = f"UNKNOWN_{fmt_id}", None, False, False, 0
        mip0_expected = max(0, mip1_off - mip0_off)

    return {
        "width": int(width),
        "height": int(height),
        "mips": int(mips),
        "format_id": int(fmt_id),
        "format_name": fmt_name,
        "dxgi": dxgi,
        "is_srgb": bool(is_srgb),
        "srgb_flag": int(srgb_flag),
        "is_pot": bool(is_power_of_two(width) and is_power_of_two(height)),
        "mip0_off": int(mip0_off),
        "mip0_size": int(mip0_expected),
    }


def build_dds_mip0(data: bytes, hdr: dict[str, Any]) -> bytes | None:
    """Wrap MHW .tex mip0 payload into a valid DX10 DDS container."""
    dxgi = hdr.get("dxgi")
    if dxgi is None:
        return None
    w, h = hdr["width"], hdr["height"]
    off, sz = hdr["mip0_off"], hdr["mip0_size"]
    if off <= 0 or sz <= 0 or off + sz > len(data):
        return None
    dds_hdr = struct.pack(
        "<4sIIIIIII44xII4sIIIIIIIIII",
        b"DDS ",
        124,
        0x1007 | 0x80000,  # CAPS | HEIGHT | WIDTH | PIXELFORMAT | LINEARSIZE
        h,
        w,
        sz,
        0,
        1,
        32,
        4,  # DDPF_FOURCC
        b"DX10",
        0, 0, 0, 0, 0,
        0x1000,  # DDSCAPS_TEXTURE
        0, 0, 0, 0,
    )
    dx10_hdr = struct.pack("<IIIII", dxgi, 3, 0, 1, 0)
    return dds_hdr + dx10_hdr + data[off : off + sz]


def compute_image_stats(img) -> dict[str, Any]:
    """Compute alpha coverage %, mean saturation, white-mask flag, and zero-alpha RGB leak."""
    import numpy as np

    rgba = np.asarray(img.convert("RGBA"), dtype=np.uint8)
    r = rgba[..., 0].astype(np.float32)
    g = rgba[..., 1].astype(np.float32)
    b = rgba[..., 2].astype(np.float32)
    a = rgba[..., 3]

    total = max(1, a.size)
    vis = a > 12
    vis_count = int(np.count_nonzero(vis))
    alpha_cov = round(100.0 * vis_count / total, 2)

    if vis_count > 0:
        rv, gv, bv = r[vis], g[vis], b[vis]
        cmax = np.maximum(np.maximum(rv, gv), bv)
        cmin = np.minimum(np.minimum(rv, gv), bv)
        # Weight saturation over non-black visible pixels so black backgrounds don't dilute it
        bright = cmax > 16.0
        if np.any(bright):
            sat = (cmax[bright] - cmin[bright]) / np.maximum(cmax[bright], 1.0)
            mean_sat = round(float(np.mean(sat)), 4)
            mean_luma = round(float(np.mean(cmax[bright])) / 255.0, 4)
        else:
            mean_sat = 0.0
            mean_luma = 0.0
    else:
        mean_sat = 0.0
        mean_luma = 0.0

    zero_a = a == 0
    if np.any(zero_a):
        max_rgb_zero_a = int(np.max(rgba[zero_a, :3]))
    else:
        max_rgb_zero_a = 0

    is_white_mask = bool(vis_count > 0 and mean_sat < 0.08 and mean_luma > 0.15)
    return {
        "alpha_cov": alpha_cov,
        "mean_sat": mean_sat,
        "mean_luma": mean_luma,
        "is_white_mask": is_white_mask,
        "zero_alpha_max_rgb": max_rgb_zero_a,
    }


def save_thumbnail(img, out_path: pathlib.Path, size: int = THUMB_SIZE) -> pathlib.Path:
    """Save a crisp aspect-preserving RGBA thumbnail padded to size x size."""
    from PIL import Image

    im = img.convert("RGBA")
    w, h = im.size
    if w > size or h > size:
        scale = min(size / max(1, w), size / max(1, h))
        nw = max(1, int(round(w * scale)))
        nh = max(1, int(round(h * scale)))
        im = im.resize((nw, nh), Image.Resampling.LANCZOS)
    canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    ox = (size - im.size[0]) // 2
    oy = (size - im.size[1]) // 2
    canvas.paste(im, (ox, oy))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_path, "PNG", optimize=True)
    return out_path


def thumb_cache_key(source_name: str, rel_path: str, mtime_ns: int, size: int) -> str:
    raw = f"{source_name}|{rel_path}|{mtime_ns}|{size}".encode("utf-8", errors="replace")
    return hashlib.md5(raw).hexdigest()[:16]


def batch_decode_tex_files(
    items: list[tuple[str, pathlib.Path, dict[str, Any]]],
    batch_size: int = 80,
    out_dir: pathlib.Path | None = None,
    thumb_size: int | None = THUMB_SIZE,
) -> dict[str, dict[str, Any]]:
    """Batch-decode MHW .tex files via TexConv.exe into PNGs + pixel stats.

    items: list of (key, tex_path, parsed_header)
    out_dir: destination directory (defaults to studio cache thumbs_dir())
    thumb_size: resize/pad to square thumbnail when int, or keep full mip0 resolution when None
    Returns: dict[key -> {thumb_path, alpha_cov, mean_sat, mean_luma, is_white_mask, zero_alpha_max_rgb}]
    """
    from PIL import Image

    results: dict[str, dict[str, Any]] = {}
    tc = find_texconv()
    tdir = pathlib.Path(out_dir) if out_dir is not None else thumbs_dir()
    tdir.mkdir(parents=True, exist_ok=True)

    def _save_img(im_rgba, dest: pathlib.Path) -> pathlib.Path:
        if thumb_size is None:
            dest.parent.mkdir(parents=True, exist_ok=True)
            im_rgba.convert("RGBA").save(dest, "PNG", optimize=True)
            return dest
        return save_thumbnail(im_rgba, dest, size=int(thumb_size))

    # Check already-cached thumbnails first; still compute stats if needed
    pending: list[tuple[str, pathlib.Path, dict[str, Any], pathlib.Path]] = []
    for key, tex_path, hdr in items:
        out_png = tdir / f"tex_{key}.png"
        pending.append((key, tex_path, hdr, out_png))

    if not pending:
        return results

    # Direct uncompressed R8G8B8A8 (fmt 7/9) and float16 (fmt 2) can be decoded in pure Python+numpy
    # without spawning TexConv at all; BC-compressed formats go through batched TexConv.exe!
    bc_queue: list[tuple[str, pathlib.Path, dict[str, Any], pathlib.Path]] = []
    for key, tex_path, hdr, out_png in pending:
        fmt_id = hdr["format_id"]
        if fmt_id in (7, 9):
            try:
                data = tex_path.read_bytes()
                off, sz = hdr["mip0_off"], hdr["mip0_size"]
                if off + sz <= len(data):
                    im = Image.frombytes("RGBA", (hdr["width"], hdr["height"]), data[off : off + sz])
                    stats = compute_image_stats(im)
                    _save_img(im, out_png)
                    stats["thumb_path"] = str(out_png)
                    results[key] = stats
                    continue
            except Exception:
                pass
        elif fmt_id == 2:
            # R16G16B16A16_FLOAT vertex animation map -> normalize to visible RGBA preview
            try:
                import numpy as np

                data = tex_path.read_bytes()
                off, sz = hdr["mip0_off"], hdr["mip0_size"]
                if off + sz <= len(data):
                    arr = np.frombuffer(data[off : off + sz], dtype=np.float16).reshape(
                        hdr["height"], hdr["width"], 4
                    ).astype(np.float32)
                    arr = np.nan_to_num(arr, nan=0.0, posinf=1.0, neginf=0.0)
                    lo = float(np.percentile(arr[..., :3], 2))
                    hi = float(np.percentile(arr[..., :3], 98))
                    span = max(hi - lo, 1e-5)
                    rgb = np.clip((arr[..., :3] - lo) / span, 0.0, 1.0)
                    rgba = np.empty((hdr["height"], hdr["width"], 4), dtype=np.uint8)
                    rgba[..., :3] = (rgb * 255.0).astype(np.uint8)
                    rgba[..., 3] = 255
                    im = Image.fromarray(rgba, mode="RGBA")
                    stats = compute_image_stats(im)
                    _save_img(im, out_png)
                    stats["thumb_path"] = str(out_png)
                    results[key] = stats
                    continue
            except Exception:
                pass
        bc_queue.append((key, tex_path, hdr, out_png))

    if not bc_queue or tc is None:
        return results

    # Use pure-ASCII temp directory (TexConv fails with 80070032 on non-ASCII paths)
    tmp_root = pathlib.Path(tempfile.mkdtemp(prefix="mhw_efx_tc_"))
    try:
        for i in range(0, len(bc_queue), batch_size):
            chunk = bc_queue[i : i + batch_size]
            batch_in = tmp_root / f"in_{i}"
            batch_out = tmp_root / f"out_{i}"
            batch_in.mkdir(parents=True, exist_ok=True)
            batch_out.mkdir(parents=True, exist_ok=True)

            dds_map: dict[str, tuple[str, pathlib.Path]] = {}
            dds_files: list[str] = []
            for key, tex_path, hdr, out_png in chunk:
                try:
                    dds_bytes = build_dds_mip0(tex_path.read_bytes(), hdr)
                except Exception:
                    dds_bytes = None
                if not dds_bytes:
                    continue
                dds_path = batch_in / f"{key}.dds"
                dds_path.write_bytes(dds_bytes)
                dds_map[key] = (key, out_png)
                dds_files.append(str(dds_path))

            if not dds_files:
                continue

            # Write response file to avoid Windows command-line length limit
            flist = batch_in / "files.txt"
            flist.write_text("\n".join(dds_files) + "\n", encoding="ascii")

            subprocess.run(
                [
                    str(tc),
                    "-nologo",
                    "-y",
                    "-ft",
                    "png",
                    "-f",
                    "R8G8B8A8_UNORM",
                    "-o",
                    str(batch_out),
                    "-flist",
                    str(flist),
                ],
                capture_output=True,
                check=False,
            )

            for key, (_, out_png) in dds_map.items():
                decoded = batch_out / f"{key}.png"
                if not decoded.is_file():
                    continue
                try:
                    with Image.open(decoded) as im:
                        im_rgba = im.convert("RGBA")
                        stats = compute_image_stats(im_rgba)
                        _save_img(im_rgba, out_png)
                        stats["thumb_path"] = str(out_png)
                        results[key] = stats
                except Exception:
                    pass
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)

    return results


def decode_raster_image(
    key: str,
    img_path: pathlib.Path,
) -> dict[str, Any] | None:
    """Inspect a regular PNG/JPG/TGA/DDS image and save a cached thumbnail."""
    from PIL import Image

    out_png = thumbs_dir() / f"img_{key}.png"
    try:
        with Image.open(img_path) as im:
            w, h = im.size
            rgba = im.convert("RGBA")
            stats = compute_image_stats(rgba)
            save_thumbnail(rgba, out_png)
            stats.update({
                "width": int(w),
                "height": int(h),
                "mips": 1,
                "format_id": 0,
                "format_name": img_path.suffix.lstrip(".").upper(),
                "is_srgb": True,
                "is_pot": bool(is_power_of_two(w) and is_power_of_two(h)),
                "thumb_path": str(out_png),
            })
            return stats
    except Exception:
        return None


def make_uvs_thumbnail(
    key: str,
    uvs_meta: dict[str, Any],
    base_thumb_path: str | None = None,
    size: int = THUMB_SIZE,
) -> str | None:
    """Render a UVS grid overlay thumbnail over the linked texture thumbnail (or dark grid)."""
    from PIL import Image, ImageDraw

    out_png = thumbs_dir() / f"uvs_{key}.png"
    try:
        if base_thumb_path and pathlib.Path(base_thumb_path).is_file():
            bg = Image.open(base_thumb_path).convert("RGBA").resize((size, size), Image.Resampling.BILINEAR)
        else:
            bg = Image.new("RGBA", (size, size), (24, 28, 36, 255))

        overlay = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        draw = ImageDraw.Draw(overlay)
        rects = uvs_meta.get("sample_rects") or []
        palette = [
            (0, 230, 255, 210),
            (255, 200, 40, 210),
            (120, 255, 120, 210),
            (255, 100, 180, 210),
        ]
        for gi, (u0, v0, u1, v1) in rects[:128]:
            col = palette[gi % len(palette)]
            x0 = max(0, min(size - 1, int(round(u0 * (size - 1)))))
            y0 = max(0, min(size - 1, int(round(v0 * (size - 1)))))
            x1 = max(0, min(size - 1, int(round(u1 * (size - 1)))))
            y1 = max(0, min(size - 1, int(round(v1 * (size - 1)))))
            if x1 < x0:
                x0, x1 = x1, x0
            if y1 < y0:
                y0, y1 = y1, y0
            draw.rectangle([x0, y0, x1, y1], outline=col, width=1)

        out = Image.alpha_composite(bg, overlay)
        out_png.parent.mkdir(parents=True, exist_ok=True)
        out.save(out_png, "PNG", optimize=True)
        return str(out_png)
    except Exception:
        return None
