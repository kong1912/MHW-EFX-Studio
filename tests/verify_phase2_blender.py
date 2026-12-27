"""Anti-silent-pass Phase 2 verification inside headless Blender (4.5.9 & 5.3.1).

Run with:
  blender -b --factory-startup --python-exit-code 1 --python tools/mhw_efx_studio/tests/verify_phase2_blender.py
"""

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
        assert hasattr(bpy.types, "EFX_PT_studio_validator"), "EFX_PT_studio_validator not registered"
        assert hasattr(bpy.context.scene, "efx_studio_validator"), "Scene.efx_studio_validator missing"

        vprops = bpy.context.scene.efx_studio_validator

        # 1. Import a clean vanilla .efx and validate active EFX tree
        sample_efx = WORKSPACE_DIR / "game_files" / "chunk_combined" / "vfx" / "efx" / "wp" / "wp03" / "wp03_000.efx"
        bpy.ops.efx.import_efx(filepath=str(sample_efx), import_meshes=False, import_uvs=False)

        vprops.target_path = ""
        vprops.strict = False
        res = bpy.ops.efx.studio_validate_assets()
        assert res == {"FINISHED"}, f"studio_validate_assets returned {res}"
        assert vprops.last_status == "PASS", f"Expected PASS on vanilla wp03_000.efx, got {vprops.last_status} ({vprops.error_count} errors)"

        # 2. Validate FX-04 zip directly via target_path
        fx04_zip = WORKSPACE_DIR / "study" / "miyabi_zero" / "Hoshimi Miyabi Katana (swo008) Zero Full_test.zip"
        fx_info = "N/A"
        if fx04_zip.is_file():
            vprops.target_path = str(fx04_zip)
            res2 = bpy.ops.efx.studio_validate_assets()
            assert res2 == {"FINISHED"}
            assert vprops.last_status in ("PASS", "FAIL")
            fx_info = f"{vprops.last_status}(e={vprops.error_count},w={vprops.warning_count})"

        print(f"DETAIL: blender={bpy.app.version_string} active_efx=PASS fx04={fx_info}")
    finally:
        mhw_efx_studio.unregister()

    assert not hasattr(bpy.types, "EFX_PT_studio_validator"), "EFX_PT_studio_validator leaked after unregister"
    print(f"PASS: Phase 2 Blender verification ({bpy.app.version_string})")


if __name__ == "__main__":
    try:
        run_checks()
    except Exception:
        traceback.print_exc()
        sys.exit(1)
