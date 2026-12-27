"""Anti-silent-pass Phase 3 verification inside headless Blender (4.5.9 & 5.3.1)."""

from __future__ import annotations

import pathlib
import sys
import traceback

import bpy

STUDIO_DIR = pathlib.Path(__file__).resolve().parent.parent
TOOLS_DIR = STUDIO_DIR.parent
WORKSPACE_DIR = TOOLS_DIR.parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))


def run_checks() -> None:
    import mhw_efx_studio

    mhw_efx_studio.register()
    try:
        assert hasattr(bpy.types, "EFX_PT_studio_bone_picker"), "Bone picker panel missing"
        assert hasattr(bpy.types, "EFX_PT_studio_timl_presets"), "TIML presets panel missing"
        assert hasattr(bpy.context.scene, "efx_studio_helpers"), "Scene.efx_studio_helpers missing"

        sample_efx = WORKSPACE_DIR / "game_files" / "chunk_combined" / "vfx" / "efx" / "wp" / "wp03" / "wp03_000.efx"
        bpy.ops.efx.import_efx(filepath=str(sample_efx), import_meshes=False, import_uvs=False)

        # 1. Find an EFX_ENTRY with PARENTOPTIONS.jointNo and set it to Blade Tip (200)
        entry_obj = None
        po_attr = None
        for obj in bpy.data.objects:
            if obj.get("~TYPE") == "EFX_ATTRIBUTE":
                bp = getattr(obj, "efx_block", None)
                if bp is not None:
                    for fi in bp.field_items:
                        if fi.ori_name == "jointNo":
                            po_attr = obj
                            entry_obj = obj.parent
                            break
            if po_attr is not None:
                break

        assert po_attr is not None and entry_obj is not None, "Could not find PARENTOPTIONS.jointNo in wp03_000.efx"
        bpy.context.view_layer.objects.active = entry_obj

        res_b = bpy.ops.efx.studio_apply_bone_preset(joint_no=200)
        assert res_b == {"FINISHED"}, f"Bone preset failed: {res_b}"

        new_joint = None
        for fi in po_attr.efx_block.field_items:
            if fi.ori_name == "jointNo":
                new_joint = fi.int_value if fi.data_type == "INT" else fi.short1_value
                break
        assert new_joint == 200, f"Expected jointNo=200, got {new_joint}"

        # 2. Apply TIML whip_4beat curve preset on that entry
        hprops = bpy.context.scene.efx_studio_helpers
        hprops.timl_track = "Mesh.SizeY"
        hprops.timl_preset = "whip_4beat"
        hprops.timl_duration = 24.0
        hprops.timl_scale = 1.25
        hprops.timl_slot = "1"

        res_t = bpy.ops.efx.studio_apply_timl_preset()
        assert res_t == {"FINISHED"}, f"TIML preset failed: {res_t}"

        print(f"DETAIL: blender={bpy.app.version_string} jointNo={new_joint} timl_preset=whip_4beat_ok")
    finally:
        mhw_efx_studio.unregister()

    assert not hasattr(bpy.types, "EFX_PT_studio_bone_picker"), "Bone picker leaked after unregister"
    assert not hasattr(bpy.types, "EFX_PT_studio_timl_presets"), "TIML presets leaked after unregister"
    print(f"PASS: Phase 3 Blender verification ({bpy.app.version_string})")


if __name__ == "__main__":
    try:
        run_checks()
    except Exception:
        traceback.print_exc()
        sys.exit(1)
