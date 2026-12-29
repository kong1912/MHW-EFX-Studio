# MCP Server Setup (`mcp_server.py`)

MHW EFX Studio ships a zero-dependency **stdio JSON-RPC 2.0 MCP server** (`mcp_server.py`) exposing **17 deterministic VFX tools** so AI agents (Antigravity, Claude Code, OpenCode, etc.) can inspect, author, convert, preview, and validate MHW VFX directly without throwaway scripts or shell quoting issues.

Works out-of-the-box from both `tools/mhw_efx_studio/mcp_server.py` and an installed Blender extension (`extensions/user_default/efx_editor/mcp_server.py`) with no `PYTHONPATH` required.

---

## Exposed Tools (17)

| Category | Tool | Purpose |
|---|---|---|
| **Index & Search** | `search_assets` | Query indexed assets (`compact=true` by default for low token usage, supports `offset`, `min_alpha`, `contact_sheet`). |
| | `manage_index` | `stats`, `list_sources`, `add_source`, `remove_source`, `index`, `preview`. |
| | `list_presets` | Curated MHW bone IDs, TIML track names, Hermite curve presets, and `build_tex` formats. |
| **Inspect & Diff** | `inspect_efx` | Structured `.efx` header, actions, entries (bones, blend mode, life, colors, paths, TIML curves). |
| | `inspect_epv3` | Structured `.epv3` groups, records, bones, paths, colors, and trails. |
| | `diff_efx` | Semantic field-by-field and TIML diff between two `.efx` files. |
| | `inspect_mrl3` | Decode `.mrl3` shaders, CB floats, `alphaCoef`, textures, and curated gotchas. |
| | `inspect_ptbehavior` | Decode `PTBEHAVIOR` blocks in an `.efx` with named parameters and gotchas. |
| **Author & Patch** | `patch_efx` | Declaratively patch `.efx` fields and/or remap paths (clone & repath) with `doubleBuffer` + round-trip check. |
| | `recolor_efx` | Batch-recolor RGBA fields (luminance-preserving tint), scale brightness, optionally clear EPV color slots. |
| | `patch_mrl3` | In-place patch `.mrl3` CB floats/bools/uints and texture slot strings with round-trip check. |
| | `patch_epv3` | Declaratively update `.epv3` records (paths, `bone_id`, position, rotation) and remap paths. |
| | `apply_timl_preset` | Write a Hermite `TIML` curve preset (`whip_4beat`, `snap_in_fade_out`, `flash_decay`, `pulse_loop`, `ramp_up`). |
| **Build Assets** | `build_uvs` | Build a round-trip-verified `.uvs` file (`UVSString.type = 1`, `UVSGroup.dynamic = 4`). |
| | `build_tex` | Convert PNG/TGA/JPG → verified MHW `.tex` (full mip chain, exact header flags, optional `--premul` for additive VFX). |
| **QA & Preview** | `validate_vfx` | Cross-Asset VFX Validator on `.zip`, `nativePC/`, or single file (`strict`, `chunk_root`, `mod_root`). |
| | `render_dual_preview` | Daylight + Dark preview PNG (`mode="fast"` for `.efx`; `mode="eevee"` with `angles=1` or `angles=3` Front/Side/Top turntable for `.mod3`). |

---

## Client Configuration Example

Add this entry to your MCP client configuration (e.g. `mcp_config.json` or `.mcp.json`):

```json
{
  "mcpServers": {
    "mhw-efx-studio": {
      "command": "python",
      "args": [
        "C:/Users/ACER/Desktop/mhw-mod/tools/mhw_efx_studio/mcp_server.py"
      ]
    }
  }
}
```

## Quick Smoke Test

```powershell
'{"jsonrpc":"2.0","id":1,"method":"tools/list"}' | python tools\mhw_efx_studio\mcp_server.py
```
