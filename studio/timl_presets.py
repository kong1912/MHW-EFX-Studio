"""Scriptable TIML Hermite Curve Presets (pure Python, zero bpy).

Builds and patches MHW TIML animation tracks using efx_format.timl with
automatic round-trip verification.
"""

from __future__ import annotations

import pathlib
import struct
import sys
from typing import Any

_STUDIO_PARENT = str(pathlib.Path(__file__).resolve().parent.parent)
if _STUDIO_PARENT not in sys.path:
    sys.path.insert(0, _STUDIO_PARENT)

from efx_format.efxfile import EFXFile, recompute_double_buffer
from efx_format.timl import (
    Timl,
    TimlData,
    TimlKeyframe,
    TimlTransform,
    TimlType,
    add_transform,
    decode_keyframe,
    encode_keyframe,
    make_blank_animdata,
    make_blank_timl,
    make_sub,
    parse_timl,
)

# Standard empty 28-byte TIML header (magic "timl" + flags + count=0)
_EMPTY_TIML_HEADER = b"timl" + struct.pack("<6I", 0x00020102, 0, 0, 0, 0, 0)

# Curated TIML tracks: name -> (tlp_hash, dt_hash, data_type=2 float)
TIML_TRACKS: dict[str, tuple[int, int, int]] = {
    "Mesh.SizeX":                (0x538AF627, 0x241CAED2, 2),
    "Mesh.SizeY":                (0x538AF627, 0x531B9E44, 2),
    "Mesh.SizeZ":                (0x538AF627, 0xCA12CFFE, 2),
    "Mesh.EmissiveColorRate":    (0x538AF627, 0x18C577DE, 2),
    "Mesh.RotationX":            (0x538AF627, 0x002FF505, 2),
    "Mesh.RotationY":            (0x538AF627, 0x7728C593, 2),
    "Mesh.RotationZ":            (0x538AF627, 0xEE219429, 2),
    "Billboard3D.SizeScalar":    (0x327A81AC, 0x0EBAEC37, 2),
    "Billboard3D.SizeX":         (0x327A81AC, 0x241CAED2, 2),
    "Billboard3D.SizeY":         (0x327A81AC, 0x531B9E44, 2),
    "Billboard3D.ColorRate":     (0x327A81AC, 0x9F1E012E, 2),
    "ScaleAnim.SizeScalarAdd":   (0x2A62F92E, 0xC24DF97C, 2),
    "ScaleAnim.SizeXAdd":        (0x2A62F92E, 0x909EC047, 2),
    "ScaleAnim.SizeYAdd":        (0x2A62F92E, 0x2822A722, 2),
    "ScaleAnim.SizeZAdd":        (0x2A62F92E, 0x3A9708CC, 2),
}

# Curated normalized Hermite curve presets:
# list of (t_norm 0..1, value, startTangent, endTangent, transition: 3=HERMITE, 2=LINEAR)
CURVE_PRESETS: dict[str, dict[str, Any]] = {
    "whip_4beat": {
        "label": "4-Beat Hermite Whip (0 -> 1.15 -> 1.0 -> 0)",
        "description": "Dimcirui-style snappy overshoot whip for slashes and energy rifts",
        "keys": [
            (0.00, 0.00, 2.2, 0.4, 3),
            (0.18, 1.15, 0.0, 0.0, 3),
            (0.55, 1.00, 0.0, -1.2, 3),
            (1.00, 0.00, 0.0, 0.0, 3),
        ],
    },
    "snap_in_fade_out": {
        "label": "Snap In / Smooth Fade Out (0 -> 1 -> 1 -> 0)",
        "description": "Fast pop-in, steady hold, smooth Hermite fade out",
        "keys": [
            (0.00, 0.00, 1.8, 0.2, 3),
            (0.10, 1.00, 0.0, 0.0, 2),
            (0.70, 1.00, 0.0, -0.8, 3),
            (1.00, 0.00, 0.0, 0.0, 3),
        ],
    },
    "flash_decay": {
        "label": "Impact Flash Decay (1 -> 0.35 -> 0)",
        "description": "Bright frame-0 hit flash with fast exponential-like tail",
        "keys": [
            (0.00, 1.00, -1.8, -0.3, 3),
            (0.25, 0.35, -0.6, -0.1, 3),
            (1.00, 0.00, 0.0, 0.0, 3),
        ],
    },
    "pulse_loop": {
        "label": "Smooth Pulse (0.6 -> 1.2 -> 0.6)",
        "description": "Gentle breathing glow / aura pulse",
        "keys": [
            (0.00, 0.60, 0.0, 0.0, 3),
            (0.50, 1.20, 0.0, 0.0, 3),
            (1.00, 0.60, 0.0, 0.0, 3),
        ],
    },
    "ramp_up": {
        "label": "Charge Ramp Up (0 -> 1)",
        "description": "Smooth acceleration curve for charge-up moves",
        "keys": [
            (0.00, 0.00, 0.2, 1.6, 3),
            (1.00, 1.00, 0.0, 0.0, 3),
        ],
    },
}


def _make_empty_timl() -> Timl:
    t = parse_timl(make_blank_timl())
    assert t is not None
    t.dirty = True
    return t


def apply_preset_to_timl_bytes(
    timl_bytes: bytes,
    track_name: str,
    preset_name: str,
    duration: float = 30.0,
    scale: float = 1.0,
    slot: int = 1,
) -> tuple[bytes, dict[str, Any]]:
    """Apply a named Hermite curve preset to a TIML byte block (creates TIML if empty)."""
    if track_name not in TIML_TRACKS:
        raise ValueError(f"Unknown TIML track {track_name!r}; choose from {sorted(TIML_TRACKS)}")
    if preset_name not in CURVE_PRESETS:
        raise ValueError(f"Unknown curve preset {preset_name!r}; choose from {sorted(CURVE_PRESETS)}")
    if duration <= 0.0:
        raise ValueError(f"Duration must be > 0, got {duration}")

    tlp_hash, dt_hash, data_type = TIML_TRACKS[track_name]
    preset = CURVE_PRESETS[preset_name]

    if timl_bytes and len(timl_bytes) >= 28 and timl_bytes[:4] == b"timl":
        timl = parse_timl(timl_bytes) or _make_empty_timl()
    else:
        timl = _make_empty_timl()

    add_transform(timl, slot=slot, tlp_hash=tlp_hash, dt_hash=dt_hash, data_type=data_type)
    anim = timl.animations[slot]
    assert anim is not None
    anim.animation_length = max(float(anim.animation_length), float(duration))

    # Locate the transform and replace its keyframes with the preset
    target_tf = None
    for t in anim.types:
        if (t.timeline_param_hash & 0xFFFFFFFF) == (tlp_hash & 0xFFFFFFFF):
            for tf in t.transforms:
                if (tf.datatype_hash & 0xFFFFFFFF) == (dt_hash & 0xFFFFFFFF):
                    target_tf = tf
                    break
    assert target_tf is not None

    new_kfs: list[TimlKeyframe] = []
    for t_norm, val, t0, t1, trans in preset["keys"]:
        fr = round(float(t_norm) * float(duration), 4)
        scaled_val = float(val) * float(scale)
        raw = encode_keyframe(
            data_type,
            dt_hash,
            fr,
            int(trans),
            data_type,
            [make_sub(scaled_val, float(t0), float(t1))],
        )
        new_kfs.append(TimlKeyframe(raw=raw, frame_timing=fr, transition=int(trans), data_type=data_type))

    target_tf.keyframes = new_kfs
    timl.dirty = True
    out_bytes = timl.serialize()

    # Round-trip verify
    rt = parse_timl(out_bytes)
    assert rt is not None, "TIML round-trip parse returned None"
    rt_anim = rt.animations[slot]
    assert rt_anim is not None
    decoded_keys = []
    for t in rt_anim.types:
        if (t.timeline_param_hash & 0xFFFFFFFF) == (tlp_hash & 0xFFFFFFFF):
            for tf in t.transforms:
                if (tf.datatype_hash & 0xFFFFFFFF) == (dt_hash & 0xFFFFFFFF):
                    for kf in tf.keyframes:
                        decoded_keys.append(decode_keyframe(kf.raw, tf.data_type, tf.datatype_hash))
    if len(decoded_keys) != len(new_kfs):
        raise RuntimeError(f"TIML round-trip keyframe mismatch: {len(decoded_keys)} != {len(new_kfs)}")

    return out_bytes, {
        "track": track_name,
        "preset": preset_name,
        "slot": slot,
        "duration": float(duration),
        "scale": float(scale),
        "keyframe_count": len(decoded_keys),
        "timl_bytes": len(out_bytes),
        "roundtrip_ok": True,
    }


def apply_preset_to_efx_file(
    efx_path: str | pathlib.Path,
    out_path: str | pathlib.Path,
    entry_index: int,
    track_name: str,
    preset_name: str,
    duration: float = 30.0,
    scale: float = 1.0,
    slot: int = 1,
) -> dict[str, Any]:
    """Patch one entry's TIML inside an .efx file with a Hermite curve preset."""
    src = pathlib.Path(efx_path)
    efx = EFXFile.parse(src.read_bytes())
    if not (0 <= entry_index < len(efx.main)):
        raise IndexError(f"entry_index {entry_index} out of range 0..{len(efx.main)-1}")
    entry = efx.main[entry_index]
    if not hasattr(entry, "timl_bytes"):
        raise ValueError(f"Entry[{entry_index}] is a root body and does not hold TIML bytes")

    new_timl, summary = apply_preset_to_timl_bytes(
        getattr(entry, "timl_bytes", b"") or b"",
        track_name=track_name,
        preset_name=preset_name,
        duration=duration,
        scale=scale,
        slot=slot,
    )
    entry.timl_bytes = new_timl
    entry.timl_length = len(new_timl)

    out_bytes = efx.serialize()
    rdb = recompute_double_buffer(out_bytes)
    out_bytes = rdb[0] if isinstance(rdb, tuple) else rdb

    # Round-trip verify EFX
    rt_efx = EFXFile.parse(out_bytes)
    if len(rt_efx.main) != len(efx.main):
        raise RuntimeError("EFX round-trip entry count mismatch")

    dst = pathlib.Path(out_path)
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_bytes(out_bytes)
    summary["out_path"] = str(dst.resolve())
    summary["entry_index"] = int(entry_index)
    summary["efx_bytes"] = len(out_bytes)
    return summary
