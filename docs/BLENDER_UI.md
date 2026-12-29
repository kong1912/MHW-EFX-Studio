# Blender UI Guide

MHW EFX Studio integrates all new panels directly into the existing **`EFX`** and **`EFX TIML`** View3D sidebar tabs (`N` key).

---

## 1. `Asset Browser (Studio)` (`EFX` tab)

Browse your indexed vanilla, custom, source, and reference VFX assets without leaving Blender.

- **Filters:**
  - **Kind:** `ALL`, `TEX`, `UVS`, `MOD3`, `MRL3`, `EFX`, `EPV3`, `IMG`
  - **Source Tag:** `Vanilla` (default — safe to reuse directly), `Custom`, `Source Art`, `Reference` (study mods only), or `All Tags`
  - **Search box:** Space-separated terms matching filename, path, shader, or EFX attribute
  - **Toggles:** `White-RGB Masks` (tintable low-saturation textures) and `32B UV2+VC Only` (`VFX_EmissiveFog_Mt`-compatible `.mod3` meshes)
- **Buttons:**
  - **Auto-Load:** Automatically loads indexed results when the panel opens (reads your Blender **Default Chunk Root** and shares your workspace cache if available).
  - **Sources (`FILE_FOLDER`):** Expand to inspect registered sources, add custom/source/reference folders via Blender's folder picker (`Add Source Folder...`), or remove a source from the index.
  - **Refresh (`FILE_REFRESH`):** Re-query SQLite with current filters.
  - **Incremental Re-Index (`SORTTIME`):** Scan for new/changed files (uses system Python + Pillow + `TexConv.exe` automatically when Blender Python doesn't bundle Pillow).
  - **Link to Active / Import EFX:**
    - `.uvs` → writes normalized backslash path to `UVSEQUENCE.uvsPath`
    - `.mod3` → writes normalized backslash path to `MESH.mod3Path` / `EMITTERSHAPEMESH.mod3Path`
    - `.tex` → writes to `albedoPath` / `flowmapPath` / `cubemapPath` / `lutPath` (or `MATERIAL` `slotpath_*`)
    - `.efx` → imports the `.efx` file directly into the scene
    - **Safety warning:** Linking a `reference`-tagged asset shows a warning banner reminding you to replace it before shipping.
  - **Copy Path:** Copies the normalized MHW relative path (no extension, backslashes) to clipboard.
  - **Preview:** Generates and caches an on-demand thumbnail for `.mod3` / `.efx` items.

---

## 2. `VFX Validator (Studio)` (`EFX` tab)

Run cross-asset binary and path checks directly from Blender without GUI popups crashing headless runs.

- **Target:** Leave blank to validate the **active imported EFX tree** (checks all referenced `.uvs`/`.mod3`/`.mrl3`/`.tex` against your Chunk Root), or pick any packaged `.zip` or `nativePC/` folder.
- **Strict Mode:** Promotes context-dependent warnings (zero emissive, wide ribbon, `TONEMAPFILTER`/`.shlp`, etc.) to `FAIL`.
- **Validate VFX:** Displays `PASS` / `FAIL` status and lists up to 12 issues inline (use CLI `validate` for full JSON output and additive `.tex` pixel premultiply decoding).

---

## 3. `Bone Picker (Studio)` (`EFX` tab)

Friendly dropdown for `PARENTOPTIONS.jointNo` on the active `EFX_ENTRY` or `PARENTOPTIONS` attribute:

| Joint ID | Name | Typical Use |
|---|---|---|
| `-1` | None / World | World-space or defers to EPV record bone |
| `0` | Root | Ground-level hunter effects |
| `2` | Chest / Sternum | Always-on chest/body aura (doesn't twist like neck) |
| `13` | Waist | Hip/skirt center |
| `30` | Right Hand | Primary weapon swings & `RIBBONBLADE` trails |
| `47` | Left Hand | Dual Blades off-hand / SnS shield hand |
| `200` | Weapon Blade Tip | Weapon-attached tip glows/trails |

---

## 4. `TIML Curve Presets (Studio)` (Dope Sheet / Graph Editor → `EFX TIML` tab)

Author smooth Cubic Hermite (`transition = 3`) TIML curves in 1 click, automatically syncing native Blender F-Curves in the Graph Editor:

- **Tracks:** `Mesh.SizeX/Y/Z`, `Mesh.EmissiveColorRate`, `Mesh.RotationX/Y/Z`, `Billboard3D.SizeScalar/X/Y`, `Billboard3D.ColorRate`, `ScaleAnim.SizeScalarAdd/X/Y/Z`.
- **Presets:**
  - `whip_4beat`: `0 → 1.15 → 1.0 → 0` (snappy overshoot slash whip)
  - `snap_in_fade_out`: `0 → 1.0 → 1.0 → 0`
  - `flash_decay`: `1.0 → 0.35 → 0`
  - `pulse_loop`: `0.6 → 1.2 → 0.6`
  - `ramp_up`: `0 → 1.0`
- **Controls:** `Frames` (duration at 60 fps), `Scale` (value multiplier), `Axis` (`Life` slot 1 vs `Emit` slot 0).
