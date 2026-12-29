"""Phase 3 Blender Authoring Helpers: Named Bone Picker & TIML Curve Presets.

Integrates cleanly into the existing EFX and EFX TIML sidebar tabs.
"""

from __future__ import annotations

import bpy
from bpy.props import EnumProperty, FloatProperty, IntProperty, PointerProperty
from bpy.types import Operator, Panel, PropertyGroup

from ..studio.bone_catalog import MHW_BONE_PRESETS, bone_label
from ..studio.timl_presets import CURVE_PRESETS, TIML_TRACKS, apply_preset_to_timl_bytes
from . import timl_edit as _timl_edit
from . import timl_io as _timl_io


_BONE_ENUM_ITEMS = [
    (str(bid), lbl, desc) for bid, lbl, desc in MHW_BONE_PRESETS
]
_TRACK_ENUM_ITEMS = [
    (k, k, f"TIML float track {k}") for k in sorted(TIML_TRACKS)
]
_PRESET_ENUM_ITEMS = [
    (k, v["label"], v["description"]) for k, v in CURVE_PRESETS.items()
]


def _find_parentoptions_joint_field(active_obj):
    """Locate PARENTOPTIONS.jointNo EFXFieldItem on active attribute or entry."""
    if active_obj is None:
        return None, None
    cands = []
    otype = active_obj.get("~TYPE")
    if otype == "EFX_ATTRIBUTE":
        cands.append(active_obj)
    elif otype == "EFX_ENTRY":
        for o in bpy.data.objects:
            if o.parent == active_obj and o.get("~TYPE") == "EFX_ATTRIBUTE":
                cands.append(o)
    for attr in cands:
        bp = getattr(attr, "efx_block", None)
        if bp is None:
            continue
        for fi in bp.field_items:
            if fi.ori_name == "jointNo":
                return attr, fi
    return None, None


class EFXStudioHelperProps(PropertyGroup):
    bone_preset: EnumProperty(
        name="Bone Preset",
        items=_BONE_ENUM_ITEMS,
        default="30",
    )
    timl_track: EnumProperty(
        name="Track",
        items=_TRACK_ENUM_ITEMS,
        default="Mesh.SizeY",
    )
    timl_preset: EnumProperty(
        name="Curve",
        items=_PRESET_ENUM_ITEMS,
        default="whip_4beat",
    )
    timl_duration: FloatProperty(
        name="Frames",
        description="Total curve length in 60 fps frames",
        default=30.0,
        min=1.0,
        max=600.0,
    )
    timl_scale: FloatProperty(
        name="Scale",
        description="Multiplier applied to preset keyframe values",
        default=1.0,
        min=-100.0,
        max=100.0,
    )
    timl_slot: EnumProperty(
        name="Axis",
        items=[
            ("1", "Life (Slot 1)", "Particle lifespan axis (most common)"),
            ("0", "Emit (Slot 0)", "Emitter timeline axis"),
        ],
        default="1",
    )


class EFX_OT_studio_apply_bone_preset(Operator):
    bl_idname = "efx.studio_apply_bone_preset"
    bl_label = "Apply Bone to Entry"
    bl_description = "Set PARENTOPTIONS.jointNo on the active EFX entry or attribute"

    joint_no: IntProperty(default=-999)

    def execute(self, context):
        props = context.scene.efx_studio_helpers
        val = int(self.joint_no) if self.joint_no != -999 else int(props.bone_preset)
        attr, fi = _find_parentoptions_joint_field(context.active_object)
        if fi is None:
            self.report({"WARNING"}, "Select an EFX Entry or PARENTOPTIONS attribute with a jointNo field")
            return {"CANCELLED"}

        if fi.data_type == "INT":
            fi.int_value = val
        elif fi.data_type == "SHORT1":
            fi.short1_value = val
        elif fi.data_type == "BYTE1":
            fi.byte1_value = max(0, min(255, val))
        else:
            fi.int_value = val

        self.report({"INFO"}, f"Set {attr.name}.jointNo = {val} ({bone_label(val)})")
        return {"FINISHED"}


class EFX_OT_studio_apply_timl_preset(Operator):
    bl_idname = "efx.studio_apply_timl_preset"
    bl_label = "Apply TIML Curve Preset"
    bl_description = "Write a Hermite TIML curve preset to the active EFX entry and sync Blender F-Curves"

    def execute(self, context):
        props = context.scene.efx_studio_helpers
        entry_obj = _timl_io.resolve_timl_entry(context.active_object)
        if entry_obj is None:
            self.report({"WARNING"}, "Select an EFX Entry (or one of its attributes) first")
            return {"CANCELLED"}

        cur_bytes = _timl_io._entry_timl_bytes(entry_obj) or b""
        new_bytes, summary = apply_preset_to_timl_bytes(
            cur_bytes,
            track_name=props.timl_track,
            preset_name=props.timl_preset,
            duration=float(props.timl_duration),
            scale=float(props.timl_scale),
            slot=int(props.timl_slot),
        )
        _timl_edit.set_entry_timl(entry_obj, new_bytes)
        self.report(
            {"INFO"},
            f"Applied {summary['preset']} to {summary['track']} ({summary['keyframe_count']} keys, {summary['duration']:.0f}f)",
        )
        return {"FINISHED"}


class EFX_PT_studio_bone_picker(Panel):
    bl_idname = "EFX_PT_studio_bone_picker"
    bl_label = "Bone Picker (Studio)"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "EFX"
    bl_order = 8
    bl_options = {"DEFAULT_CLOSED"}

    def draw(self, context):
        layout = self.layout
        props = context.scene.efx_studio_helpers

        attr, fi = _find_parentoptions_joint_field(context.active_object)
        if fi is not None:
            cur = fi.int_value if fi.data_type == "INT" else (fi.short1_value if fi.data_type == "SHORT1" else fi.byte1_value)
            layout.label(text=f"Current: {bone_label(cur)}", icon="BONE_DATA")
        else:
            layout.label(text="Select an Entry with PARENTOPTIONS", icon="INFO")

        row = layout.row(align=True)
        row.prop(props, "bone_preset", text="")
        op = row.operator("efx.studio_apply_bone_preset", text="Set", icon="CHECKMARK")
        op.joint_no = int(props.bone_preset)


class EFX_PT_studio_timl_presets(Panel):
    bl_idname = "EFX_PT_studio_timl_presets"
    bl_label = "TIML Curve Presets (Studio)"
    bl_space_type = "DOPESHEET_EDITOR"
    bl_region_type = "UI"
    bl_category = "EFX TIML"
    bl_order = 5
    bl_options = {"DEFAULT_CLOSED"}

    def draw(self, context):
        layout = self.layout
        props = context.scene.efx_studio_helpers
        layout.prop(props, "timl_track")
        layout.prop(props, "timl_preset")
        row = layout.row(align=True)
        row.prop(props, "timl_duration")
        row.prop(props, "timl_scale")
        layout.prop(props, "timl_slot")
        layout.operator("efx.studio_apply_timl_preset", text="Apply Curve Preset", icon="IPO_BEZIER")


class EFX_PT_studio_timl_presets_graph(EFX_PT_studio_timl_presets):
    bl_idname = "EFX_PT_studio_timl_presets_graph"
    bl_space_type = "GRAPH_EDITOR"


_CLASSES = (
    EFXStudioHelperProps,
    EFX_OT_studio_apply_bone_preset,
    EFX_OT_studio_apply_timl_preset,
    EFX_PT_studio_bone_picker,
    EFX_PT_studio_timl_presets,
    EFX_PT_studio_timl_presets_graph,
)


def register():
    for cls in _CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.Scene.efx_studio_helpers = PointerProperty(type=EFXStudioHelperProps)


def unregister():
    try:
        del bpy.types.Scene.efx_studio_helpers
    except AttributeError:
        pass
    for cls in reversed(_CLASSES):
        bpy.utils.unregister_class(cls)
