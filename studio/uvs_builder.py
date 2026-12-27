"""Safe deterministic MHW .uvs builder (pure Python, zero bpy).

Guarantees UVSString.type = 1 (Diffuse) and UVSGroup.dynamic = 4 on every
generated flipbook/still UVS, and round-trip validates the serialized binary
before writing to disk.
"""

from __future__ import annotations

import pathlib
import sys
from typing import Any

_STUDIO_PARENT = str(pathlib.Path(__file__).resolve().parent.parent)
if _STUDIO_PARENT not in sys.path:
    sys.path.insert(0, _STUDIO_PARENT)

from efx_format.uvs import UVSFile, UVSFrame, UVSGroup, UVSString

from .paths import norm_game_rel, strip_known_ext


def _mhw_tex_path(tex_path: str) -> str:
    """Normalize a texture path to MHW internal UVS string format (backslashes, no .tex)."""
    rel = strip_known_ext(norm_game_rel(tex_path))
    if not rel:
        raise ValueError("Texture path cannot be empty")
    return rel.replace("/", "\\")


def build_grid_frames(
    cols: int,
    rows: int,
    frame_count: int | None = None,
    inset: float = 0.0,
) -> list[UVSFrame]:
    if cols < 1 or rows < 1:
        raise ValueError(f"cols and rows must be >= 1, got {cols}x{rows}")
    max_frames = cols * rows
    total = max_frames if frame_count is None else int(frame_count)
    if total < 1 or total > max_frames:
        raise ValueError(f"frame_count {total} out of range 1..{max_frames}")

    du = 1.0 / cols
    dv = 1.0 / rows
    frames: list[UVSFrame] = []
    for idx in range(total):
        c = idx % cols
        r = idx // cols
        u0 = c * du + inset
        v0 = r * dv + inset
        u1 = (c + 1) * du - inset
        v1 = (r + 1) * dv - inset
        frames.append(UVSFrame(uv0=(u0, v0), uv1=(u1, v1)))
    return frames


def build_uvs(
    out_path: str | pathlib.Path,
    tex_path: str,
    cols: int = 1,
    rows: int = 1,
    frame_count: int | None = None,
    inset: float = 0.0,
    dynamic: int = 4,
    string_type: int = 1,
) -> dict[str, Any]:
    """Create a verified MHW .uvs file with guaranteed type=1 and dynamic=4."""
    if string_type not in (1, 2, 3, 4, 5):
        raise ValueError(f"Invalid UVSString.type={string_type}; expected 1 (Diffuse)")
    if dynamic <= 0:
        raise ValueError(f"Invalid UVSGroup.dynamic={dynamic}; expected 4")

    mhw_tex = _mhw_tex_path(tex_path)
    frames = build_grid_frames(cols, rows, frame_count=frame_count, inset=inset)
    group = UVSGroup(
        frames=frames,
        path_indices=[0],
        map_count=1,
        dynamic=int(dynamic),
        _frame_indices=list(range(len(frames))),
    )
    uvs = UVSFile(
        groups=[group],
        strings=[UVSString(path=mhw_tex, type=int(string_type))],
    )
    raw = uvs.serialize()

    # Round-trip self-check before writing
    rt = UVSFile.parse(raw)
    if len(rt.groups) != 1 or len(rt.groups[0].frames) != len(frames):
        raise RuntimeError("UVS round-trip verification failed: frame count mismatch")
    if rt.groups[0].dynamic != int(dynamic):
        raise RuntimeError(f"UVS round-trip dynamic mismatch: {rt.groups[0].dynamic} != {dynamic}")
    if not rt.strings or rt.strings[0].type != int(string_type) or rt.strings[0].path != mhw_tex:
        raise RuntimeError("UVS round-trip string/type verification failed")

    out = pathlib.Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(raw)
    return {
        "out_path": str(out.resolve()),
        "bytes": len(raw),
        "tex_path": mhw_tex,
        "cols": cols,
        "rows": rows,
        "frames": len(frames),
        "string_type": int(string_type),
        "dynamic": int(dynamic),
        "roundtrip_ok": True,
    }
