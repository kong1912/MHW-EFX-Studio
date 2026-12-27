"""Blender Visual Asset Browser panel inside the EFX sidebar tab.

Reads the SQLite index created by `studio.asset_index`, displays cached PNG
thumbnails via `bpy.utils.previews` (zero Pillow dependency inside Blender),
and provides 1-click linking to the active EFX entry / attribute.

Compatible with both Blender 4.5.9 and Blender 5.3.1.
"""

from __future__ import annotations

import os
import pathlib
import subprocess
import sys

import bpy
import bpy.utils.previews
from bpy.props import (
    BoolProperty,
    CollectionProperty,
    EnumProperty,
    IntProperty,
    PointerProperty,
    StringProperty,
)
from bpy.types import Operator, Panel, PropertyGroup, UIList

from ..studio.asset_index import (
    ensure_preview,
    get_stats,
    index_sources,
    search_assets,
)
from ..studio.paths import STUDIO_ROOT

_PREVIEW_COL = None
_PAGE_SIZE = 12


def _get_preview_col():
    global _PREVIEW_COL
    if _PREVIEW_COL is None:
        _PREVIEW_COL = bpy.utils.previews.new()
    return _PREVIEW_COL


def _clear_previews():
    global _PREVIEW_COL
    if _PREVIEW_COL is not None:
        try:
            bpy.utils.previews.remove(_PREVIEW_COL)
        except Exception:
            pass
        _PREVIEW_COL = None


def _load_icon_id(thumb_path: str) -> int:
    if not thumb_path or not os.path.isfile(thumb_path):
        return 0
    pcol = _get_preview_col()
    key = os.path.normcase(os.path.abspath(thumb_path))
    if key not in pcol:
        try:
            pcol.load(key, thumb_path, "IMAGE")
        except Exception:
            return 0
    try:
        return int(pcol[key].icon_id)
    except Exception:
        return 0


def _mhw_game_path(game_path: str) -> str:
    """Convert normalized forward-slash game_path into MHW backslash path."""
    return game_path.replace("/", "\\").strip()


def _refresh_results(scene) -> int:
    props = getattr(scene, "efx_asset_browser", None)
    if props is None:
        return 0
    kind = None if props.kind_filter == "ALL" else props.kind_filter
    tag = None if props.tag_filter == "ALL" else props.tag_filter
    query = props.query.strip() or None
    white_mask = True if props.white_mask_only else None
    uv2_only = bool(props.uv2_only)
    offset = max(0, int(props.page)) * _PAGE_SIZE

    try:
        res = search_assets(
            kind=kind,
            tag=tag,
            query=query,
            white_mask=white_mask,
            uv2_only=uv2_only,
            limit=_PAGE_SIZE,
            offset=offset,
        )
    except Exception:
        props.items.clear()
        props.total_count = 0
        return 0

    props.total_count = int(res["total"])
    props.items.clear()
    for it in res["items"]:
        row = props.items.add()
        row.asset_id = int(it["id"])
        row.source = str(it["source"])
        row.tag = str(it["tag"])
        row.kind = str(it["kind"])
        row.name = str(it["name"])
        row.rel_path = str(it["rel_path"])
        row.game_path = str(it["game_path"])
        row.abs_path = str(it["abs_path"])
        row.summary = str(it.get("summary") or "")
        row.thumb_path = str(it.get("thumb_path") or "")
    if props.active_index >= len(props.items):
        props.active_index = max(0, len(props.items) - 1)
    return len(props.items)


def _on_filter_changed(self, context):
    self.page = 0
    if context and context.scene:
        _refresh_results(context.scene)


class EFXAssetBrowserItem(PropertyGroup):
    asset_id: IntProperty(default=0)
    source: StringProperty(default="")
    tag: StringProperty(default="")
    kind: StringProperty(default="")
    name: StringProperty(default="")
    rel_path: StringProperty(default="")
    game_path: StringProperty(default="")
    abs_path: StringProperty(default="")
    summary: StringProperty(default="")
    thumb_path: StringProperty(default="")


class EFXAssetBrowserProps(PropertyGroup):
    kind_filter: EnumProperty(
        name="Kind",
        items=[
            ("ALL", "All", "All indexed asset types"),
            ("tex", "TEX", "MHW .tex textures"),
            ("uvs", "UVS", "MHW .uvs flipbook sequences"),
            ("mod3", "MOD3", "MHW .mod3 VFX meshes"),
            ("mrl3", "MRL3", "MHW .mrl3 VFX materials"),
            ("efx", "EFX", "MHW .efx effect files"),
            ("epv3", "EPV3", "MHW .epv3 call tables"),
            ("img", "IMG", "Source PNG/JPG/TGA textures"),
        ],
        default="tex",
        update=_on_filter_changed,
    )
    tag_filter: EnumProperty(
        name="Source Tag",
        items=[
            ("ALL", "All Tags", "Search all registered sources"),
            ("vanilla", "Vanilla", "Safe vanilla chunk_combined assets only"),
            ("custom", "Custom", "Your custom mod folders"),
            ("source", "Source Art", "External source art (e.g. ZZZ)"),
            ("reference", "Reference", "Study/reference mods (do not ship directly)"),
        ],
        default="vanilla",
        update=_on_filter_changed,
    )
    query: StringProperty(
        name="Search",
        description="Space-separated terms matching path, name, shader, or attribute",
        default="",
        update=_on_filter_changed,
    )
    white_mask_only: BoolProperty(
        name="White-RGB Masks",
        description="Only show low-saturation tintable white mask textures",
        default=False,
        update=_on_filter_changed,
    )
    uv2_only: BoolProperty(
        name="32B UV2+VC Only",
        description="Only show .mod3 meshes with 32-byte UV1+UV2+BYTE_COLOR (0x0f06033f)",
        default=False,
        update=_on_filter_changed,
    )
    page: IntProperty(name="Page", default=0, min=0)
    total_count: IntProperty(name="Total", default=0, min=0)
    active_index: IntProperty(name="Active Asset", default=0, min=0)
    items: CollectionProperty(type=EFXAssetBrowserItem)


class EFX_UL_asset_browser(UIList):
    bl_idname = "EFX_UL_asset_browser"

    def draw_item(self, context, layout, data, item, icon, active_data, active_propname, index):
        row = layout.row(align=True)
        ico = _load_icon_id(item.thumb_path)
        if ico:
            row.label(text="", icon_value=ico)
        else:
            fallback = {
                "tex": "TEXTURE",
                "img": "IMAGE_DATA",
                "uvs": "UV",
                "mod3": "MESH_DATA",
                "mrl3": "MATERIAL",
                "efx": "PARTICLES",
                "epv3": "PRESET",
            }.get(item.kind, "FILE")
            row.label(text="", icon=fallback)
        split = row.split(factor=0.58, align=True)
        split.label(text=item.name)
        sub = split.row(align=True)
        sub.label(text=f"[{item.tag[:3].upper()}] {item.summary}")


class EFX_OT_asset_browser_refresh(Operator):
    bl_idname = "efx.asset_browser_refresh"
    bl_label = "Refresh Results"
    bl_description = "Query the local SQLite asset index with current filters"

    def execute(self, context):
        n = _refresh_results(context.scene)
        self.report({"INFO"}, f"Loaded {n} assets (total matches: {context.scene.efx_asset_browser.total_count})")
        return {"FINISHED"}


class EFX_OT_asset_browser_page(Operator):
    bl_idname = "efx.asset_browser_page"
    bl_label = "Change Page"
    delta: IntProperty(default=1)

    def execute(self, context):
        props = context.scene.efx_asset_browser
        max_page = max(0, (max(1, props.total_count) - 1) // _PAGE_SIZE)
        props.page = max(0, min(max_page, props.page + self.delta))
        _refresh_results(context.scene)
        return {"FINISHED"}


class EFX_OT_asset_browser_reindex(Operator):
    bl_idname = "efx.asset_browser_reindex"
    bl_label = "Incremental Re-Index"
    bl_description = "Scan registered sources for new/changed files (skips unchanged files)"

    def execute(self, context):
        # Run via external Python if Pillow is missing in Blender Python, otherwise in-process
        try:
            import PIL  # noqa: F401
            has_pil = True
        except ImportError:
            has_pil = False

        if has_pil:
            rep = index_sources()
            _refresh_results(context.scene)
            self.report({"INFO"}, f"Index updated in {rep['elapsed_sec']}s ({rep['stats']['total_assets']} assets)")
            return {"FINISHED"}

        # Fallback: invoke system python CLI so Pillow + TexConv thumbnails still build cleanly
        env = dict(os.environ)
        tools_dir = str(STUDIO_ROOT.parent)
        env["PYTHONPATH"] = tools_dir + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        proc = subprocess.run(
            ["python", "-m", "mhw_efx_studio", "index"],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            # Last resort: metadata-only in-process index without thumbnails
            rep = index_sources(skip_thumbs=True, workers=1)
            _refresh_results(context.scene)
            self.report({"WARNING"}, f"Indexed metadata only ({rep['stats']['total_assets']} assets); run CLI for thumbnails")
            return {"FINISHED"}
        _refresh_results(context.scene)
        st = get_stats()
        self.report({"INFO"}, f"Index updated ({st['total_assets']} assets)")
        return {"FINISHED"}


class EFX_OT_asset_browser_preview(Operator):
    bl_idname = "efx.asset_browser_preview"
    bl_label = "Generate Preview"
    bl_description = "Build and cache an on-demand preview thumbnail for the selected .mod3 or .efx"

    def execute(self, context):
        props = context.scene.efx_asset_browser
        if not (0 <= props.active_index < len(props.items)):
            self.report({"WARNING"}, "No asset selected")
            return {"CANCELLED"}
        item = props.items[props.active_index]
        built = None
        try:
            import PIL  # noqa: F401
            built = ensure_preview(item.asset_id)
        except ImportError:
            env = dict(os.environ)
            tools_dir = str(STUDIO_ROOT.parent)
            env["PYTHONPATH"] = tools_dir + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
            proc = subprocess.run(
                ["python", "-m", "mhw_efx_studio", "preview", str(item.asset_id)],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            if proc.returncode == 0:
                import json
                try:
                    built = json.loads(proc.stdout).get("thumb_path")
                except Exception:
                    built = None
        if not built:
            self.report({"WARNING"}, f"Could not generate preview for {item.name}")
            return {"CANCELLED"}
        item.thumb_path = built
        _load_icon_id(built)
        self.report({"INFO"}, f"Preview cached: {os.path.basename(built)}")
        return {"FINISHED"}


class EFX_OT_asset_browser_copy_path(Operator):
    bl_idname = "efx.asset_browser_copy_path"
    bl_label = "Copy Game Path"
    bl_description = "Copy the normalized MHW relative path (without extension) to clipboard"

    def execute(self, context):
        props = context.scene.efx_asset_browser
        if not (0 <= props.active_index < len(props.items)):
            return {"CANCELLED"}
        item = props.items[props.active_index]
        gp = _mhw_game_path(item.game_path)
        context.window_manager.clipboard = gp
        self.report({"INFO"}, f"Copied: {gp}")
        return {"FINISHED"}


def _find_target_attr_and_field(active_obj, kind: str):
    """Locate the matching EFX_ATTRIBUTE object and EFXFieldItem for 1-click linking."""
    if active_obj is None:
        return None, None

    candidates = []
    obj_type = active_obj.get("~TYPE")
    if obj_type == "EFX_ATTRIBUTE":
        candidates.append(active_obj)
    elif obj_type == "EFX_ENTRY":
        for o in bpy.data.objects:
            if o.parent == active_obj and o.get("~TYPE") == "EFX_ATTRIBUTE":
                candidates.append(o)

    if kind == "uvs":
        wanted_names = ("uvsPath", "path")
        wanted_types = {"UVSEQUENCE"}
    elif kind == "mod3":
        wanted_names = ("mod3Path", "modPath", "modelPath")
        wanted_types = {"MESH"}
    elif kind == "tex":
        wanted_names = ("albedoPath", "flowmapPath", "cubemapPath", "lutPath")
        wanted_types = None
    else:
        return None, None

    for attr_obj in candidates:
        bp = getattr(attr_obj, "efx_block", None)
        if bp is None:
            continue
        tname = str(getattr(bp, "type_name", "") or "")
        if wanted_types is not None and tname and tname not in wanted_types:
            continue
        for fi in bp.field_items:
            if fi.data_type == "STRING" and fi.ori_name in wanted_names:
                return attr_obj, fi
    return None, None


class EFX_OT_asset_browser_link(Operator):
    bl_idname = "efx.asset_browser_link"
    bl_label = "Link to Active Entry"
    bl_description = "Apply the selected asset path to the active EFX entry/attribute (or import .efx)"

    def execute(self, context):
        props = context.scene.efx_asset_browser
        if not (0 <= props.active_index < len(props.items)):
            self.report({"WARNING"}, "No asset selected")
            return {"CANCELLED"}
        item = props.items[props.active_index]

        if item.kind == "efx":
            if not os.path.isfile(item.abs_path):
                self.report({"ERROR"}, f"File missing: {item.abs_path}")
                return {"CANCELLED"}
            bpy.ops.efx.import_efx(filepath=item.abs_path)
            self.report({"INFO"}, f"Imported EFX: {item.name}")
            return {"FINISHED"}

        if item.kind not in ("uvs", "mod3", "tex"):
            self.report({"WARNING"}, f"Direct link not supported for .{item.kind}; use Copy Path")
            return {"CANCELLED"}

        attr_obj, field_item = _find_target_attr_and_field(context.active_object, item.kind)
        if field_item is None:
            self.report(
                {"WARNING"},
                f"Select an EFX Entry or matching attribute (e.g. UVSEQUENCE/MESH) to link .{item.kind}",
            )
            return {"CANCELLED"}

        gp = _mhw_game_path(item.game_path)
        field_item.string_value = gp
        if item.tag == "reference":
            self.report(
                {"WARNING"},
                f"Linked REFERENCE asset to {attr_obj.name}.{field_item.ori_name} = {gp} (study only — replace before shipping)",
            )
        else:
            self.report({"INFO"}, f"Linked {attr_obj.name}.{field_item.ori_name} = {gp}")
        return {"FINISHED"}


class EFX_PT_asset_browser(Panel):
    bl_idname = "EFX_PT_asset_browser"
    bl_label = "Asset Browser (Studio)"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "EFX"
    bl_order = 6
    bl_options = {"DEFAULT_CLOSED"}

    def draw(self, context):
        layout = self.layout
        props = context.scene.efx_asset_browser

        # Top filter row
        row = layout.row(align=True)
        row.prop(props, "kind_filter", text="")
        row.prop(props, "tag_filter", text="")
        row.operator("efx.asset_browser_refresh", text="", icon="FILE_REFRESH")
        row.operator("efx.asset_browser_reindex", text="", icon="SORTTIME")

        layout.prop(props, "query", text="", icon="VIEWZOOM")

        f_row = layout.row(align=True)
        if props.kind_filter in ("ALL", "tex", "img"):
            f_row.prop(props, "white_mask_only", toggle=True)
        if props.kind_filter in ("ALL", "mod3"):
            f_row.prop(props, "uv2_only", toggle=True)

        # Pagination bar
        max_page = max(0, (max(1, props.total_count) - 1) // _PAGE_SIZE)
        prow = layout.row(align=True)
        op_prev = prow.operator("efx.asset_browser_page", text="", icon="TRIA_LEFT")
        op_prev.delta = -1
        prow.label(text=f"Page {props.page + 1}/{max_page + 1}  ({props.total_count} hits)")
        op_next = prow.operator("efx.asset_browser_page", text="", icon="TRIA_RIGHT")
        op_next.delta = 1

        # Results list
        layout.template_list(
            "EFX_UL_asset_browser",
            "",
            props,
            "items",
            props,
            "active_index",
            rows=6,
        )

        # Selected asset details + large thumbnail + actions
        if 0 <= props.active_index < len(props.items):
            it = props.items[props.active_index]
            box = layout.box()
            top = box.row(align=True)
            ico = _load_icon_id(it.thumb_path)
            if ico:
                top.template_icon(icon_value=ico, scale=5.0)
            col = top.column(align=True)
            col.label(text=it.name)
            col.label(text=f"Source: {it.source} ({it.tag})")
            col.label(text=it.summary or it.kind.upper())
            col.label(text=_mhw_game_path(it.game_path))

            arow = box.row(align=True)
            link_lbl = "Import EFX" if it.kind == "efx" else "Link to Active"
            arow.operator("efx.asset_browser_link", text=link_lbl, icon="LINKED")
            arow.operator("efx.asset_browser_copy_path", text="Copy Path", icon="COPYDOWN")
            if it.kind in ("mod3", "efx") and not ico:
                arow.operator("efx.asset_browser_preview", text="Preview", icon="RENDER_STILL")


_CLASSES = (
    EFXAssetBrowserItem,
    EFXAssetBrowserProps,
    EFX_UL_asset_browser,
    EFX_OT_asset_browser_refresh,
    EFX_OT_asset_browser_page,
    EFX_OT_asset_browser_reindex,
    EFX_OT_asset_browser_preview,
    EFX_OT_asset_browser_copy_path,
    EFX_OT_asset_browser_link,
    EFX_PT_asset_browser,
)


def register():
    for cls in _CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.Scene.efx_asset_browser = PointerProperty(type=EFXAssetBrowserProps)


def unregister():
    _clear_previews()
    try:
        del bpy.types.Scene.efx_asset_browser
    except AttributeError:
        pass
    for cls in reversed(_CLASSES):
        bpy.utils.unregister_class(cls)
