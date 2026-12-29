# MHW EFX Studio (`0.7.8-studio`)

A Monster Hunter: World: Iceborne VFX authoring suite forked from Dimcirui's **MHW EFX Editor v0.7.8** (`GPL-3.0-or-later`), adding visual asset browsing, cross-asset binary validation, authoring helpers, dual-background previewing, and a deterministic CLI / MCP bridge for AI agents.

Verified in both **Blender 4.5.9 LTS** and **Blender 5.3.1**.

---

## Features Added on Top of MHW EFX Editor v0.7.8

| Module | What It Does | Docs |
|---|---|---|
| **Asset Indexer & Visual Browser** | SQLite index + batch `TexConv` PNG thumbnails for `.tex` (all 9 vanilla DXGI formats incl. BC4/BC5/BC6H/F16 VAT), `.uvs` grid overlays, `.mod3` (`32B-UV2+VC` badge + on-demand 3D wireframe), `.mrl3`, `.efx`, `.epv3`. Tagged source isolation (`vanilla`, `custom`, `source`, `reference`) + 1-click **Link to Active Entry** in Blender. | [BLENDER_UI.md](docs/BLENDER_UI.md), [CLI.md](docs/CLI.md) |
| **Cross-Asset VFX Validator** | Catches proven in-game killers before packaging: `VFX_EmissiveFog_Mt` meshes without the vertex colour their material reads, `.uvs` `type=0`/multi-frame `dynamic=0`, unresolved paths or `\\`, non-PoT/1-mip `.tex`, non-premultiplied additive `.tex`, missing `.epvsp`. Context-dependent warnings (`--strict` promotes to FAIL): zero `fEmissiveMapFactor`, `RIBBONBLADE` width blowout, `.shlp`/`TONEMAPFILTER`, `MESH+MATERIAL` override. | [VALIDATOR_RULES.md](docs/VALIDATOR_RULES.md) |
| **Gotcha Inspector & Safe `build-uvs`** | Wraps `efx_format` `.mrl3` & `PTBEHAVIOR` tables with curated MHW VFX gotchas (`inspect-mrl3`, `inspect-ptbehavior`) and builds round-trip-verified `.uvs` files with `type=1`, `dynamic=4` guaranteed. | [CLI.md](docs/CLI.md) |
| **Bone Picker & TIML Curve Presets** | Named MHW bone dropdown on `PARENTOPTIONS.jointNo` (`-1 World`, `2 Chest`, `30 Right Hand`, `47 Left Hand`, `200 Blade Tip`, etc.) + scriptable Hermite `TIML` curve presets (`whip_4beat`, `snap_in_fade_out`, `flash_decay`, `pulse_loop`, `ramp_up`) in both CLI and `EFX TIML` tab. Includes a Blender 4.5 `ActionChannelbagFCurves.new` compatibility fix. | [BLENDER_UI.md](docs/BLENDER_UI.md), [CLI.md](docs/CLI.md) |
| **Dual-Background Previewer** | Side-by-side **Daylight (Training Area)** vs **Dark (Fatalis Studio)** preview PNGs in two tiers: fast pure-Python (`--mode fast`, real decoded `.tex`/`.uvs` + daylight washout contrast check) and headless Blender EEVEE 3D (`--mode eevee`, textured `.mod3`/`.mrl3`). | [CLI.md](docs/CLI.md) |
| **Stdio MCP Server** | Zero-dependency JSON-RPC 2.0 MCP server (`mcp_server.py`) exposing 7 deterministic tools for Antigravity, Claude Code, and other MCP clients. | [MCP_SETUP.md](docs/MCP_SETUP.md) |

*(Note: Upstream GitHub auto-updater is intentionally disabled in `0.7.8-studio` so upstream releases never overwrite local studio additions.)*

---

## Installation

### Blender Add-on (4.3+ / 4.5.9 LTS / 5.3.1)
1. Build the installable extension `.zip` (or use a release zip):
   ```powershell
   $env:PYTHONPATH = "tools"
   python -m mhw_efx_studio package-zip
   ```
   Output: `dist/mhw_efx_studio-0.7.8-studio.zip`.
2. In Blender: **Edit → Preferences → Get Extensions → (top-right dropdown) Install from Disk…** and select the `.zip`.
   - Disable any older `efx_editor` installation first (Blender cannot load two extensions sharing `bpy.ops.efx.*` at once).
3. In the extension preferences, set **Default Chunk Root** to your unpacked vanilla game folder (e.g. `game_files/chunk_combined`).

### Standalone Python CLI
Requires Python 3.11+ with `Pillow` and `numpy` (plus `TexConv.exe` for `.tex` thumbnailing and additive premultiply checks).

```powershell
# Run from the parent folder containing mhw_efx_studio/
$env:PYTHONPATH = "tools"

# 1. Index vanilla VFX assets (incremental after first run)
python -m mhw_efx_studio index

# 2. Search white-mask textures & build a visual contact sheet
python -m mhw_efx_studio search --kind tex --tag vanilla --white-mask --contact-sheet sheet.png

# 3. Validate a packaged mod zip or nativePC folder
python -m mhw_efx_studio validate "path/to/my_vfx_mod.zip"

# 4. Preview an .efx or .mod3 side-by-side on Daylight vs Dark
python -m mhw_efx_studio preview-dual effect.efx dual_fast.png --mode fast
python -m mhw_efx_studio preview-dual slash.mod3 dual_eevee.png --mode eevee
```

---

## Documentation
- [CLI Reference](docs/CLI.md)
- [Blender UI Guide](docs/BLENDER_UI.md)
- [Validator Rules & Error Codes](docs/VALIDATOR_RULES.md)
- [MCP Server Setup](docs/MCP_SETUP.md)

## Credits & License
- Upstream **MHW EFX Editor v0.7.8** (`efx_format`, `epv_format`, `blender_efx`, `blender_epv`, presets) by **Dimcirui**.
- License: **GPL-3.0-or-later** (see [LICENSE](LICENSE)).
