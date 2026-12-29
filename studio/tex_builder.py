"""PNG/TGA/JPG -> Verified MHW .tex Builder (pure Python + TexConv.exe, zero bpy).

Supports power-of-two enforcement, optional alpha premultiplication for additive
VFX sprites (eliminating bright-RGB-at-alpha-0 rectangles in game), full mip-chain
generation via TexConv.exe, exact MHW TEX header construction, and round-trip
verification via parse_tex_header + decoded stats.
"""

from __future__ import annotations

import math
import pathlib
import shutil
import struct
import subprocess
import tempfile
from typing import Any

import numpy as np

from .paths import find_texconv
from .tex_decode import (
    batch_decode_tex_files,
    compute_image_stats,
    is_power_of_two,
    parse_tex_header,
)

# Friendly format name -> (mhw_fmt_id, texconv_fmt, is_srgb, new_dds_flag, is_bc, block_or_px_bytes)
BUILD_TEX_FORMATS: dict[str, tuple[int, str, bool, int, bool, int]] = {
    "BC7_SRGB":   (31, "BC7_UNORM_SRGB",      True,  1, True,  16),
    "BC7_UNORM":  (30, "BC7_UNORM",           False, 1, True,  16),
    "BC1_SRGB":   (23, "BC1_UNORM_SRGB",      True,  0, True,  8),
    "BC1_UNORM":  (22, "BC1_UNORM",           False, 0, True,  8),
    "BC4_UNORM":  (24, "BC4_UNORM",           False, 1, True,  8),
    "BC5_UNORM":  (26, "BC5_UNORM",           False, 0, True,  16),
    "RGBA8_SRGB": (9,  "R8G8B8A8_UNORM_SRGB", True,  0, False, 4),
    "RGBA8_UNORM":(7,  "R8G8B8A8_UNORM",      False, 0, False, 4),
}


def _nearest_pot(n: int) -> int:
    if n <= 4:
        return 4
    p = 1 << int(round(math.log2(n)))
    return max(4, min(4096, p))


def _mip_byte_size(w: int, h: int, is_bc: bool, bsize: int) -> int:
    if is_bc:
        return max(1, (w + 3) // 4) * max(1, (h + 3) // 4) * bsize
    return max(1, w) * max(1, h) * bsize


def _parse_dds_mips(dds_bytes: bytes, width: int, height: int, is_bc: bool, bsize: int) -> tuple[int, list[bytes]]:
    """Extract mip count and individual mip buffers from a TexConv-produced DDS file."""
    if len(dds_bytes) < 128 or dds_bytes[:4] != b"DDS ":
        raise ValueError("TexConv output is not a valid DDS file")
    mip_count = max(1, struct.unpack_from("<I", dds_bytes, 28)[0])
    fourcc = dds_bytes[84:88]
    data_off = 148 if fourcc == b"DX10" else 128

    mips: list[bytes] = []
    pos = data_off
    mw, mh = width, height
    for _ in range(mip_count):
        sz = _mip_byte_size(mw, mh, is_bc, bsize)
        if pos + sz > len(dds_bytes):
            raise ValueError(f"Truncated DDS mip payload at {mw}x{mh} (need {pos+sz}, have {len(dds_bytes)})")
        mips.append(dds_bytes[pos : pos + sz])
        pos += sz
        mw = max(1, mw // 2)
        mh = max(1, mh // 2)
    return mip_count, mips


def _build_mhw_tex_bytes(
    width: int,
    height: int,
    fmt_id: int,
    new_dds_flag: int,
    mips: list[bytes],
) -> bytes:
    """Assemble exact MHW Iceborne .tex binary matching MHW Model Editor & vanilla headers."""
    mip_count = len(mips)
    hdr = bytearray()
    hdr += struct.pack("<IIQI", 5784916, 16, 0, 2)                      # 0x00..0x14
    hdr += struct.pack("<IIIII", mip_count, width, height, 1, fmt_id)   # 0x14..0x28
    hdr += struct.pack("<QQQI", 1, 0, 0xFFFFFFFF, 0)                    # 0x28..0x44
    hdr += struct.pack("<I", int(new_dds_flag))                         # 0x44..0x48
    hdr += b"\x00" * 16                                                 # 0x48..0x58
    hdr += b"\xFF" * 32                                                 # 0x58..0x78
    hdr += struct.pack("<I", width)                                     # 0x78..0x7C
    for _ in range(3):
        hdr += struct.pack("<HH", height & 0xFFFF, width & 0xFFFF)
        hdr += b"\x00" * 8
    hdr += b"\x00" * 24                                                 # -> 0xB8
    assert len(hdr) == 0xB8, f"Internal TEX header size error: {len(hdr)}"

    mip_table_end = 0xB8 + mip_count * 8
    offsets: list[int] = []
    cur = mip_table_end
    for m in mips:
        offsets.append(cur)
        cur += len(m)

    out = bytearray(hdr)
    for off in offsets:
        out += struct.pack("<Q", off)
    for m in mips:
        out += m
    return bytes(out)


def build_tex(
    input_image: str | pathlib.Path,
    out_tex: str | pathlib.Path,
    fmt: str = "BC7_SRGB",
    premul_alpha: bool = False,
    resize_pot: bool = False,
    mips: int = 0,
    verify_decode: bool = True,
) -> dict[str, Any]:
    """Convert PNG/TGA/JPG into a verified MHW .tex with full mip chain and header checks.

    fmt: one of BC7_SRGB, BC7_UNORM, BC1_SRGB, BC1_UNORM, BC4_UNORM, BC5_UNORM, RGBA8_SRGB, RGBA8_UNORM
    premul_alpha: multiply RGB by alpha/255 and zero RGB where alpha == 0 (required for additive VFX!)
    resize_pot: if input is non-PoT, resize cleanly to nearest power-of-two instead of failing
    mips: 0 = full mip chain (recommended), or explicit count >= 1
    """
    from PIL import Image

    fmt_key = fmt.upper().strip()
    if fmt_key not in BUILD_TEX_FORMATS:
        raise ValueError(f"Unknown format {fmt!r}; choose from {sorted(BUILD_TEX_FORMATS)}")
    fmt_id, tc_fmt, is_srgb, new_dds_flag, is_bc, bsize = BUILD_TEX_FORMATS[fmt_key]

    src = pathlib.Path(input_image)
    if not src.is_file():
        raise FileNotFoundError(f"Input image not found: {src}")

    with Image.open(src) as im_raw:
        im = im_raw.convert("RGBA")

    w, h = im.size
    resized = False
    if not (is_power_of_two(w) and is_power_of_two(h)):
        if not resize_pot:
            raise ValueError(
                f"Input image {w}x{h} is not power-of-two; pass resize_pot=True to auto-resize to {_nearest_pot(w)}x{_nearest_pot(h)}"
            )
        nw, nh = _nearest_pot(w), _nearest_pot(h)
        im = im.resize((nw, nh), Image.Resampling.LANCZOS)
        w, h = nw, nh
        resized = True

    if premul_alpha:
        arr = np.asarray(im, dtype=np.float32)
        a_norm = arr[..., 3:4] / 255.0
        arr[..., :3] = arr[..., :3] * a_norm
        # Guarantee exact black where alpha == 0
        arr[arr[..., 3] == 0, :3] = 0.0
        im = Image.fromarray(np.clip(np.round(arr), 0, 255).astype(np.uint8), mode="RGBA")

    src_stats = compute_image_stats(im)

    if is_bc:
        tc = find_texconv()
        if tc is None:
            raise FileNotFoundError("TexConv.exe not found; cannot compress BC-format .tex")
        tmp_dir = pathlib.Path(tempfile.mkdtemp(prefix="mhw_btex_"))
        try:
            in_png = tmp_dir / "src.png"
            im.save(in_png, "PNG")
            cmd = [
                str(tc),
                "-nologo",
                "-y",
                "-ft", "dds",
                "-dx10",
                "-f", tc_fmt,
                "-m", str(int(mips)),
                "-o", str(tmp_dir),
            ]
            if is_srgb:
                cmd.append("-srgb")
            if premul_alpha:
                cmd.append("-pmalpha")
            cmd.append(str(in_png))
            proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
            dds_path = tmp_dir / "src.dds"
            if proc.returncode != 0 or not dds_path.is_file():
                raise RuntimeError(f"TexConv failed ({proc.returncode}): {proc.stdout}\n{proc.stderr}")
            mip_count, mip_bufs = _parse_dds_mips(dds_path.read_bytes(), w, h, is_bc=True, bsize=bsize)
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)
    else:
        # Uncompressed RGBA8: build mip chain directly with Pillow LANCZOS
        max_mips = int(math.log2(max(w, h))) + 1
        want_mips = max_mips if int(mips) <= 0 else min(max_mips, int(mips))
        mip_bufs = []
        cur_im = im
        mw, mh = w, h
        for mi in range(want_mips):
            if mi > 0:
                mw = max(1, mw // 2)
                mh = max(1, mh // 2)
                cur_im = im.resize((mw, mh), Image.Resampling.LANCZOS)
            mip_bufs.append(cur_im.tobytes("raw", "RGBA"))
        mip_count = len(mip_bufs)

    tex_bytes = _build_mhw_tex_bytes(w, h, fmt_id, new_dds_flag, mip_bufs)

    # Header round-trip check
    hdr = parse_tex_header(tex_bytes)
    if hdr is None or hdr["width"] != w or hdr["height"] != h or hdr["mips"] != mip_count or hdr["format_id"] != fmt_id:
        raise RuntimeError(f"Built TEX failed header verification: {hdr}")

    dst = pathlib.Path(out_tex)
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_bytes(tex_bytes)

    decoded_stats = None
    if verify_decode:
        tmp_v = pathlib.Path(tempfile.mkdtemp(prefix="mhw_vtex_"))
        try:
            dec = batch_decode_tex_files([("chk", dst, hdr)], out_dir=tmp_v, thumb_size=None)
            if "chk" in dec:
                decoded_stats = {k: v for k, v in dec["chk"].items() if k != "thumb_path"}
        finally:
            shutil.rmtree(tmp_v, ignore_errors=True)

    return {
        "source": str(src),
        "out_tex": str(dst.resolve()),
        "bytes": len(tex_bytes),
        "format": fmt_key,
        "format_id": fmt_id,
        "width": w,
        "height": h,
        "mips": mip_count,
        "srgb_flag": new_dds_flag,
        "premul_alpha": bool(premul_alpha),
        "resized_to_pot": resized,
        "src_stats": src_stats,
        "decoded_stats": decoded_stats,
        "roundtrip_ok": True,
    }
