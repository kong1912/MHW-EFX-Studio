# MCP Server Setup (`mcp_server.py`)

MHW EFX Studio ships a zero-dependency **stdio JSON-RPC 2.0 MCP server** (`mcp_server.py`) so AI agents (Antigravity, Claude Code, etc.) can invoke all deterministic Python VFX tools directly without shell quoting issues.

---

## Exposed Tools (7)

| Tool | Purpose |
|---|---|
| `search_assets` | Query indexed vanilla/custom/source/reference VFX assets by kind, tag, keywords, white-mask, 32B UV2, shader, or EFX attribute. |
| `validate_vfx` | Run Cross-Asset VFX Validator on any `.zip`, `nativePC/` folder, or single VFX file (`strict` optional). |
| `inspect_mrl3` | Decode `.mrl3` shaders, CB floats, `alphaCoef`, textures, and curated MHW VFX gotchas. |
| `inspect_ptbehavior` | Decode `PTBEHAVIOR` blocks in an `.efx` with named parameters and curated gotchas. |
| `build_uvs` | Build a round-trip-verified `.uvs` file (`UVSString.type = 1`, `UVSGroup.dynamic = 4`). |
| `apply_timl_preset` | Write a Hermite `TIML` curve preset (`whip_4beat`, `snap_in_fade_out`, `flash_decay`, `pulse_loop`, `ramp_up`) to an `.efx` entry. |
| `render_dual_preview` | Render a Daylight vs Dark preview PNG (`mode: "fast"` for `.efx`, `mode: "eevee"` for `.mod3`). |

---

## Client Configuration Example

Add this entry to your MCP client configuration (e.g. `mcp_config.json` or `.mcp.json`), adjusting paths to your workspace:

```json
{
  "mcpServers": {
    "mhw-efx-studio": {
      "command": "python",
      "args": [
        "C:/Users/ACER/Desktop/mhw-mod/tools/mhw_efx_studio/mcp_server.py"
      ],
      "env": {
        "PYTHONPATH": "C:/Users/ACER/Desktop/mhw-mod/tools"
      }
    }
  }
}
```

## Quick Smoke Test

```powershell
$env:PYTHONPATH = "tools"
'{"jsonrpc":"2.0","id":1,"method":"tools/list"}' | python tools\mhw_efx_studio\mcp_server.py
```
