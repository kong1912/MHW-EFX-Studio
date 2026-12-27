# MHW EFX Studio (`0.7.8-studio`)

Direct fork of Dimcirui's **MHW EFX Editor v0.7.8** adding the missing MHW authoring, validation, preview, and AI-bridge capabilities for Monster Hunter: World: Iceborne — verified in both **Blender 4.5.9 LTS** and **Blender 5.3.1**.

## What's Added on Top of `efx_editor` v0.7.8

1. **Asset Indexer, Batch Thumbnailer & Visual Browser** (`studio/asset_index.py`, `blender_efx/asset_browser.py`)
   - Indexes vanilla `chunk_combined/vfx/` (+ `wp`/`pl`/`common` `.epv3`) into SQLite with tagged source-root isolation (`vanilla`, `custom`, `source`, `reference`).
   - Eager `.tex` (all 9 vanilla DXGI formats including BC4/BC5/BC6H/float16 VAT) and `.uvs` grid-overlay thumbnails with metadata badges (`width`, format, mips, alpha %, white-mask `W`, non-premultiply `!PM`, `.mod3` `32B-UV2+VC`).
   - On-demand cached previews for `.mod3` (3D orthographic projection) and `.efx` (particle snapshot).
   - `Asset Browser (Studio)` panel inside Blender's `EFX` sidebar tab with 1-click **Link to Active Entry** (`UVSEQUENCE.uvsPath`, `MESH.mod3Path`, `albedoPath`/`flowmapPath`, or `.efx` import).

2. **Cross-Asset VFX Validator, Gotcha Inspector & Safe `build-uvs`** (`studio/validator.py`, `studio/catalog_inspector.py`, `studio/uvs_builder.py`, `blender_efx/studio_validate.py`)
   - Hard FAIL rules: `VFX_EmissiveFog_Mt` `.mod3` missing 32B `UV1+UV2+BYTE_COLOR` (`0x0f06033f`), `.uvs` `type=0` or `dynamic=0`, unresolved paths or double backslashes, non-PoT / 1-mip `.tex`, non-premultiplied additive `.tex`, missing `.epvsp` for custom weapon `.epv3`.
   - Context-dependent WARN rules (`--strict` promotes to FAIL): zero `fEmissiveMapFactor`, `RIBBONBLADE` `width * head.size > 200 cm`, `.shlp` / `TONEMAPFILTER`, `indefiniteLifespan=1` on non-ribbon attack entries, `MESH + MATERIAL` override.
   - `inspect-mrl3` & `inspect-ptbehavior` wrap `efx_format`'s existing tables with curated MHW VFX gotchas.
   - `build-uvs` guarantees `UVSString.type = 1` and `UVSGroup.dynamic = 4` with round-trip verification.

3. **Authoring Helpers** (`studio/bone_catalog.py`, `studio/timl_presets.py`, `blender_efx/studio_helpers.py`)
   - **Bone Picker (Studio)** in the `EFX` tab for `PARENTOPTIONS.jointNo` (`-1 World`, `2 Chest`, `30 Right Hand`, `47 Left Hand`, `200 Blade Tip`, etc.).
   - **TIML Curve Presets (Studio)** in the `EFX TIML` tab and CLI (`whip_4beat`, `snap_in_fade_out`, `flash_decay`, `pulse_loop`, `ramp_up`), plus a Blender 4.5 compatibility fix in `blender_efx/timl_edit.py`.

4. **Hybrid Dual-Background Previewer & Thin Stdio MCP Server** (`studio/dual_preview.py`, `studio/eevee_preview.py`, `mcp_server.py`)
   - **Fast mode (`--mode fast`):** pure-Python `efx_format.sim` + real decoded `.tex`/`.uvs` rendered side-by-side on Daylight (Training Area) and Dark (Fatalis) backgrounds with daylight-washout contrast telemetry.
   - **EEVEE mode (`--mode eevee`):** headless Blender EEVEE 3D render of `.mod3` + paired `.mrl3` textures side-by-side on Daylight and Dark worlds.
   - **Stdio MCP Server:** zero-dependency JSON-RPC 2.0 server (`python tools/mhw_efx_studio/mcp_server.py`) exposing all 7 tools.

## Quick CLI Usage

```powershell
$env:PYTHONPATH = "tools"
python -m mhw_efx_studio index
python -m mhw_efx_studio search --kind tex --tag vanilla --white-mask --contact-sheet out.png
python -m mhw_efx_studio validate "path/to/mod.zip"
python -m mhw_efx_studio inspect-mrl3 "path/to/mat.mrl3"
python -m mhw_efx_studio inspect-ptbehavior "path/to/fx.efx"
python -m mhw_efx_studio build-uvs out.uvs --tex "vfx/dds/cm/cm_hahen/cm_hahen_005_BM" --cols 4 --rows 4
python -m mhw_efx_studio apply-timl-preset in.efx out.efx --entry 0 --track Mesh.SizeY --preset whip_4beat --duration 24
python -m mhw_efx_studio preview-dual in.efx dual_fast.png --mode fast
python -m mhw_efx_studio preview-dual in.mod3 dual_eevee.png --mode eevee
python -m mhw_efx_studio package-zip
```
