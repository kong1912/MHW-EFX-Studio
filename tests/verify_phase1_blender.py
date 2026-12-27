"""Anti-silent-pass Phase 1 verification inside headless Blender (4.5.9 & 5.3.1).

Run with:
  blender -b --factory-startup --python-exit-code 1 --python tools/mhw_efx_studio/tests/verify_phase1_blender.py
"""

from __future__ import annotations

import os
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

    assert mhw_efx_studio._VERSION_LABEL == "0.7.8-studio", f"Bad version label: {mhw_efx_studio._VERSION_LABEL}"

    # 1. Register addon cleanly
    mhw_efx_studio.register()
    try:
        assert hasattr(bpy.types, "EFX_PT_asset_browser"), "EFX_PT_asset_browser not registered"
        assert hasattr(bpy.types, "EFX_UL_asset_browser"), "EFX_UL_asset_browser not registered"
        assert hasattr(bpy.context.scene, "efx_asset_browser"), "Scene.efx_asset_browser missing"

        props = bpy.context.scene.efx_asset_browser

        # 2. Query indexed vanilla textures
        props.tag_filter = "vanilla"
        props.kind_filter = "tex"
        props.query = ""
        props.white_mask_only = False
        res = bpy.ops.efx.asset_browser_refresh()
        assert res == {"FINISHED"}, f"refresh returned {res}"
        assert props.total_count > 500, f"Expected >500 vanilla tex, got {props.total_count}"
        assert len(props.items) > 0, "Expected non-empty page items"
        assert os.path.isfile(props.items[0].thumb_path), f"Missing thumb file: {props.items[0].thumb_path}"

        # 3. White-mask filter
        props.white_mask_only = True
        bpy.ops.efx.asset_browser_refresh()
        assert props.total_count > 0, "Expected >0 white-mask vanilla tex"
        props.white_mask_only = False

        # 4. MOD3 UV2+BYTE_COLOR filter
        props.kind_filter = "mod3"
        props.uv2_only = True
        bpy.ops.efx.asset_browser_refresh()
        uv2_count = props.total_count
        props.uv2_only = False
        bpy.ops.efx.asset_browser_refresh()
        assert props.total_count > 200, f"Expected >200 vanilla mod3, got {props.total_count}"

        # 5. UVS 1-click link onto a real imported vanilla .efx
        props.kind_filter = "uvs"
        bpy.ops.efx.asset_browser_refresh()
        assert props.total_count > 50 and len(props.items) > 0, f"Expected >50 vanilla uvs, got {props.total_count}"
        chosen_uvs_game = props.items[0].game_path.replace("/", "\\")

        # Find a vanilla .efx with UVSEQUENCE
        sample_efx = WORKSPACE_DIR / "game_files" / "chunk_combined" / "vfx" / "efx" / "wp" / "wp03" / "wp03_000.efx"
        if not sample_efx.is_file():
            matches = list((WORKSPACE_DIR / "game_files" / "chunk_combined" / "vfx" / "efx").rglob("*.efx"))
            assert matches, "No vanilla .efx found to test linking"
            sample_efx = matches[0]

        bpy.ops.efx.import_efx(filepath=str(sample_efx), import_meshes=False, import_uvs=False)

        # Locate an UVSEQUENCE attribute in the imported scene
        uvs_attr = None
        for obj in bpy.data.objects:
            if obj.get("~TYPE") == "EFX_ATTRIBUTE":
                bp = getattr(obj, "efx_block", None)
                if bp is not None:
                    for fi in bp.field_items:
                        if fi.data_type == "STRING" and fi.ori_name == "uvsPath":
                            uvs_attr = obj
                            break
            if uvs_attr is not None:
                break

        assert uvs_attr is not None, f"Could not find UVSEQUENCE attribute in {sample_efx.name}"
        bpy.context.view_layer.objects.active = uvs_attr
        props.active_index = 0
        link_res = bpy.ops.efx.asset_browser_link()
        assert link_res == {"FINISHED"}, f"asset_browser_link returned {link_res}"

        updated_val = None
        for fi in uvs_attr.efx_block.field_items:
            if fi.ori_name == "uvsPath":
                updated_val = fi.string_value
                break
        assert updated_val == chosen_uvs_game, f"Link mismatch: {updated_val!r} != {chosen_uvs_game!r}"

        print(
            f"DETAIL: blender={bpy.app.version_string} vanilla_uvs={props.total_count} "
            f"vanilla_mod3_uv2={uv2_count} linked={updated_val}"
        )
    finally:
        mhw_efx_studio.unregister()

    assert not hasattr(bpy.types, "EFX_PT_asset_browser"), "EFX_PT_asset_browser leaked after unregister"
    print(f"PASS: Phase 1 Blender verification ({bpy.app.version_string})")


if __name__ == "__main__":
    try:
        run_checks()
    except Exception:
        traceback.print_exc()
        sys.exit(1)
