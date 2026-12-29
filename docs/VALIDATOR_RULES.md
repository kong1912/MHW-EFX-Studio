# Cross-Asset VFX Validator Rules

The validator (`studio/validator.py`, CLI `validate`, Blender `VFX Validator (Studio)`) separates **proven binary/in-game killers (always FAIL)** from **context-dependent checks (WARN by default, FAIL with `--strict`)**.

---

## Hard Errors (Always `FAIL`, Exit Code `1`)

| Code | Asset | Condition | Why It Breaks In Game / Fix |
|---|---|---|---|
| `ARCHIVE_LOAD` | `.zip` / dir | ZIP CRC failure or unreadable path | Re-pack the archive cleanly. |
| `MOD3_HEADER` / `MOD3_EMPTY` | `.mod3` | Invalid `MOD\0` magic or `mesh_count == 0` | Export parent `.mod3` collection (not `LOD ALL`). |
| `MOD3_MISSING_MRL3` | `.mod3` | Bundled `.mod3` has no matching `.mrl3` in mod or vanilla | Bundle the paired `.mrl3` alongside the `.mod3` so the mesh has a valid material. |
| `MOD3_UV2_LAYOUT` | `.mod3` | Paired with `VFX_EmissiveFog_Mt`, but `stride != 32` or `blockType != 0x0f06033f` | `VFX_EmissiveFog_Mt` meshes missing `UV1 + UV2 + BYTE_COLOR` (32 B) render **completely invisible** in MHW. Add a second UV map + vertex color layer and re-export. |
| `EFX_TIML_CORRUPT` | `.efx` | `timl_length != len(timl_bytes)` or unparseable TIML block | Corrupted TIML causes silent missing animations or invisible mesh layers. Rebuild TIML cleanly. |
| `UVS_PARSE` | `.uvs` | Invalid `UVS\0` binary | Rebuild via `build-uvs` or Blender UVS Editor. |
| `UVS_STRING_TYPE` / `UVS_NO_DIFFUSE_TYPE1` | `.uvs` | `UVSString.type == 0` or no Diffuse (`type=1`) string | Draws a **solid white square** in game. Set `UVSString.type = 1`. |
| `UVS_DYNAMIC_ZERO` | `.uvs` | Non-empty `UVSGroup` has `dynamic == 0` | Draws a **solid white square** in game. Set `UVSGroup.dynamic = 4`. |
| `TEX_HEADER` / `TEX_TRUNCATED` | `.tex` | Bad `TEX\0` magic or mip0 exceeds file length | Re-encode with `TexConv` + valid MHW `.tex` template. |
| `TEX_NON_POT` | `.tex` | Non-power-of-two dimensions (exempt: format 2 VAT `_VM.tex`) | Resize to power-of-two (e.g. `256`, `512`, `1024`). |
| `TEX_SINGLE_MIP` | `.tex` | `mips <= 1` on texture ≥ 16 px (exempt: VAT `_VM.tex`) | 1-mip VFX textures look blocky and sparkle at distance. Generate a full mip chain. |
| `ADDITIVE_NON_PREMUL` | `.tex` | Used by `blendStateType == 2` (Additive) entry and `max(RGB where alpha==0) > 16` | Additive blending ignores alpha; non-black transparent texels glow as a pale rectangle. Premultiply RGB by alpha (`RGB = 0` where `alpha = 0`). |
| `DOUBLE_BACKSLASH` | `.efx`/`.uvs`/`.mrl3`/`.epv3` | Path contains `\\` | Normalize single backslashes (`vfx\uvs\...`). |
| `MISSING_TEX` / `MISSING_UVS` / `MISSING_MOD3` / `MISSING_EFX` / `MISSING_TFA` | Any | Referenced path not found in mod bundle, `mod_root`, or vanilla `chunk_combined` | Broken path draws a solid plain square or invisible layer. Bundle the file or fix the relative path. |
| `MISSING_EPVSP` | `.epv3` | Custom weapon class table `wp/<class>/epv/hm_wpNN_XX.epv3` lacks `wp/<class>/sound/hm_wpNN_XX.epvsp` | Copy vanilla `hm_wpNN.epvsp` to `hm_wpNN_XX.epvsp`. |

---

## Context-Dependent Warnings (`WARN` by Default, `FAIL` with `--strict`)

| Code | Asset | Condition | Notes |
|---|---|---|---|
| `MRL3_ZERO_EMISSIVE` | `.mrl3` | Emissive VFX shader (`VFX_EmissiveFog_Mt`, etc.) has `fEmissiveMapFactor == [0, 0, 0]` | Intentional on dark/void layers; causes dim/invisible slashes if meant to glow. |
| `RIBBONBLADE_BLOWOUT` | `.efx` | `width * head.size > 200 cm` | Effective ribbon width exceeds 2 m and can fill the screen; verify in Dual-BG preview. |
| `UVS_DYNAMIC_NON4` | `.uvs` | Animated multi-frame group has `dynamic` other than `4` (and `!= 0`) | Standard MHW flipbooks use `dynamic = 4`. |
| `SHLP_PRESENT` | `.shlp` | Mod bundles `.shlp` shell files | Flagged so unrequested projectile/shell edits don't sneak into pure-VFX builds. |
| `EFX_TONEMAPFILTER` | `.efx` | Entry contains `TONEMAPFILTER` | Screen-wide B&W / LUT color-grade filter; verify it is intentional. |
| `EFX_INDEFINITE_LIFE` | `.efx` | Direct-trigger entry has `indefiniteLifespan = 1` in a non-always-on, non-`RIBBONBLADE` file | One-shot attack calls with `indefiniteLifespan = 1` never stop playing in game. |
| `MESH_MATERIAL_OVERRIDE` | `.efx` | Entry has both `MESH` and `MATERIAL` blocks | A pasted `MATERIAL` block overrides the mesh's own `.mrl3` textures (remove `MATERIAL` unless overriding intentionally). |
| `TEX_SRGB_FLAG_MISMATCH` | `.tex` | BC7 (`30`/`31`) with `u32@0x44 == 0` or BC5 (`26`) with `u32@0x44 != 0` | Ensure BC7 has flag `1` and BC5 linear normal maps have flag `0` (handled automatically by `build-tex`). |
| `EPV3_DUPLICATE_RECORD_ID` | `.epv3` | Two records inside the same `.epv3` group share the same `recordID` | Duplicate record IDs can shadow or conflict in game. |
