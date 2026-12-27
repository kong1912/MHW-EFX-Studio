"""Curated Monster Hunter: World hunter & weapon bone IDs for PARENTOPTIONS.jointNo."""

from __future__ import annotations

# (jointNo, short_label, description)
MHW_BONE_PRESETS: list[tuple[int, str, str]] = [
    (-1, "None / World (-1)", "Not bound to any bone (world or EPV record bone)"),
    (0,  "Root (0)", "Hunter ground root bone"),
    (1,  "Pelvis / Hip (1)", "Lower body center"),
    (2,  "Chest / Sternum (2)", "Upper torso (recommended for chest/aura effects; does not twist like neck)"),
    (3,  "Neck (3)", "Neck bone"),
    (4,  "Head (4)", "Head bone"),
    (13, "Waist (13)", "Waist / belt center"),
    (30, "Right Hand (30)", "Primary weapon hand (standard for weapon swings & trails)"),
    (47, "Left Hand (47)", "Off-hand (Dual Blades left blade, SnS shield hand)"),
    (200, "Weapon Blade Tip (200)", "Standard weapon tip bone when record sits on weapon"),
    (201, "Weapon Aux 201 (201)", "Secondary weapon bone (e.g. scabbard / sub-blade)"),
]

BONE_BY_ID: dict[int, tuple[str, str]] = {bid: (lbl, desc) for bid, lbl, desc in MHW_BONE_PRESETS}


def bone_label(joint_no: int) -> str:
    hit = BONE_BY_ID.get(int(joint_no))
    return hit[0] if hit else f"Bone #{joint_no}"
