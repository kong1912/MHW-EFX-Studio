"""Blender Cross-Asset VFX Validator panel & operator inside the EFX sidebar tab.

Validates the active imported EFX tree's external references (.uvs, .mod3,
.mrl3, .tex) as well as any chosen mod .zip or nativePC/ folder, using the
pure-Python `studio.validator` engine (zero popups in headless mode).
"""

from __future__ import annotations

import os
import pathlib
import tempfile

import bpy
from bpy.props import BoolProperty, CollectionProperty, IntProperty, PointerProperty, StringProperty
from bpy.types import Operator, Panel, PropertyGroup

from .add_ops import get_active_efx_root
from . import io_tree as _io_tree
from . import mod3_link as _mod3_link
from ..studio.paths import default_chunk_root
from ..studio.validator import validate_vfx_target


class EFXStudioIssueItem(PropertyGroup):
    severity: StringProperty(default="ERROR")  # ERROR or WARN
    code: StringProperty(default="")
    file: StringProperty(default="")
    message: StringProperty(default="")


class EFXStudioValidatorProps(PropertyGroup):
    target_path: StringProperty(
        name="Mod Zip / Folder",
        description="Optional .zip or nativePC/ folder to validate; leave blank to validate active EFX tree",
        subtype="FILE_PATH",
        default="",
    )
    strict: BoolProperty(
        name="Strict Mode",
        description="Promote context-dependent warnings (zero emissive, wide ribbon, TONEMAPFILTER) to FAIL",
        default=False,
    )
    last_status: StringProperty(default="NOT_RUN")
    error_count: IntProperty(default=0)
    warning_count: IntProperty(default=0)
    issues: CollectionProperty(type=EFXStudioIssueItem)


def _resolve_chunk_root(scene) -> pathlib.Path | None:
    sc_root = str(getattr(scene, "efx_chunk_root", "") or "").strip()
    if sc_root and os.path.isdir(sc_root):
        return pathlib.Path(sc_root)
    return default_chunk_root()


def _populate_results(props: EFXStudioValidatorProps, res: dict) -> None:
    props.last_status = str(res.get("status", "FAIL"))
    props.error_count = int(res.get("error_count", 0))
    props.warning_count = int(res.get("warning_count", 0))
    props.issues.clear()
    for err in res.get("errors") or ():
        it = props.issues.add()
        it.severity = "ERROR"
        it.code = str(err.get("code", ""))
        it.file = str(err.get("file", ""))
        it.message = str(err.get("message", ""))
    for warn in res.get("warnings") or ():
        it = props.issues.add()
        it.severity = "WARN"
        it.code = str(warn.get("code", ""))
        it.file = str(warn.get("file", ""))
        it.message = str(warn.get("message", ""))


class EFX_OT_studio_validate_assets(Operator):
    bl_idname = "efx.studio_validate_assets"
    bl_label = "Validate VFX Assets"
    bl_description = "Run cross-asset VFX checks (.mod3 32B/UV2, .uvs flags, .mrl3 emissive, .tex mips, paths)"

    strict: BoolProperty(default=False)

    def execute(self, context):
        props = context.scene.efx_studio_validator
        use_strict = bool(self.strict or props.strict)
        chunk_root = _resolve_chunk_root(context.scene)

        target_str = bpy.path.abspath(props.target_path).strip() if props.target_path.strip() else ""
        if target_str:
            res = validate_vfx_target(
                target_str,
                strict=use_strict,
                chunk_root=chunk_root,
                check_additive_premul=False,  # fast inside Blender UI; CLI does full TexConv decode
            )
            _populate_results(props, res)
            lvl = {"INFO"} if res["status"] == "PASS" else {"WARNING"}
            self.report(lvl, f"VFX Validate: {res['status']} ({res['error_count']} errors, {res['warning_count']} warnings)")
            return {"FINISHED"}

        # Validate active imported EFX root collection by exporting to temp bytes
        root_col = get_active_efx_root(context)
        if root_col is None:
            self.report({"WARNING"}, "No active EFX root and no Mod Zip/Folder set")
            return {"CANCELLED"}

        # Resolve the imported EFX's own nativePC/ folder so custom mod assets validate cleanly
        mod_root = None
        src_path = str(root_col.get("src_path", "") or "").strip()
        if src_path:
            efx_dir = os.path.dirname(src_path)
            mod_root = _mod3_link.find_native_root(efx_dir) or (efx_dir if os.path.isdir(efx_dir) else None)

        tmp_path = None
        try:
            efx_bytes = _io_tree.export_efx_tree(root_col, recalc_timl_length=False)
            if isinstance(efx_bytes, tuple):
                efx_bytes = efx_bytes[0]
            if not isinstance(efx_bytes, (bytes, bytearray)):
                efx_bytes = efx_bytes.serialize()
            fd, tmp_name = tempfile.mkstemp(prefix="efx_studio_val_", suffix=".efx")
            os.close(fd)
            tmp_path = pathlib.Path(tmp_name)
            tmp_path.write_bytes(bytes(efx_bytes))
            res = validate_vfx_target(
                tmp_path,
                strict=use_strict,
                chunk_root=chunk_root,
                check_additive_premul=False,
                mod_root=mod_root,
            )
        finally:
            if tmp_path is not None:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass

        _populate_results(props, res)
        lvl = {"INFO"} if res["status"] == "PASS" else {"WARNING"}
        self.report(lvl, f"Active EFX Validate: {res['status']} ({res['error_count']} errors, {res['warning_count']} warnings)")
        return {"FINISHED"}


class EFX_PT_studio_validator(Panel):
    bl_idname = "EFX_PT_studio_validator"
    bl_label = "VFX Validator (Studio)"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "EFX"
    bl_order = 7
    bl_options = {"DEFAULT_CLOSED"}

    def draw(self, context):
        layout = self.layout
        props = context.scene.efx_studio_validator

        layout.prop(props, "target_path", text="Target")
        row = layout.row(align=True)
        row.prop(props, "strict", toggle=True)
        op = row.operator("efx.studio_validate_assets", text="Validate VFX", icon="CHECKMARK")
        op.strict = props.strict

        if props.last_status != "NOT_RUN":
            box = layout.box()
            ico = "CHECKMARK" if props.last_status == "PASS" else "ERROR"
            box.label(
                text=f"{props.last_status}  ({props.error_count} errors, {props.warning_count} warnings)",
                icon=ico,
            )
            for it in list(props.issues)[:12]:
                r = box.row(align=True)
                r.label(
                    text=f"[{it.severity}] {it.code}: {it.message}",
                    icon="CANCEL" if it.severity == "ERROR" else "INFO",
                )
            if len(props.issues) > 12:
                box.label(text=f"... +{len(props.issues) - 12} more (run CLI validate for full JSON)")


_CLASSES = (
    EFXStudioIssueItem,
    EFXStudioValidatorProps,
    EFX_OT_studio_validate_assets,
    EFX_PT_studio_validator,
)


def register():
    for cls in _CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.Scene.efx_studio_validator = PointerProperty(type=EFXStudioValidatorProps)


def unregister():
    try:
        del bpy.types.Scene.efx_studio_validator
    except AttributeError:
        pass
    for cls in reversed(_CLASSES):
        bpy.utils.unregister_class(cls)
