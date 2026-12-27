# CLI Reference (`python -m mhw_efx_studio`)

All commands emit deterministic JSON to `stdout` and return exit code `0` on success (`1` on error or validator `FAIL`).

Set `PYTHONPATH` to the parent folder of `mhw_efx_studio/` (e.g. `$env:PYTHONPATH = "tools"` in PowerShell).

---

## Global Options
- `--db <path>`: Override the SQLite asset index path (default: `tools/mhw_efx_studio/cache/index.db`).

---

## 1. Source Management & Indexing

### `sources list`
List all registered asset roots and their indexed asset counts.
```powershell
python -m mhw_efx_studio sources list
```

### `sources add <name> <path>`
Register an extra folder with an explicit safety tag so reference assets never mix with shippable vanilla/custom assets.
- `--tag {vanilla,custom,source,reference}` (default: `custom`)
- `--mode {folder,chunk_vfx}` (default: `folder`)
- `--no-images`: Skip `.png`/`.jpg`/`.tga` raster files.

```powershell
python -m mhw_efx_studio sources add zzz_miyabi study\miyabi_zzz_map\textures --tag source
python -m mhw_efx_studio sources add dimcirui_ref study\dimcirui_research --tag reference --no-images
```

### `sources remove <name>`
Remove a registered source and prune its rows from SQLite.

### `index`
Scan registered sources into SQLite and build cached thumbnails for `.tex`, `.img`, and `.uvs`. Skips unchanged files by `(file_size, mtime_ns)`.
- `--source <name>`: Limit to specific source(s) (repeatable).
- `--force`: Ignore mtime cache and re-index everything.
- `--skip-thumbs`: Index metadata only without decoding `.tex` thumbnails.
- `--workers <N>`: Parallel worker count for `.efx` parsing.

```powershell
python -m mhw_efx_studio index --workers 6
```

### `stats`
Return total indexed asset counts grouped by `kind` and `source`.

---

## 2. Asset Search & Contact Sheets

### `search`
Search indexed assets by metadata, shader, EFX attribute, or path keywords.
- `--kind {tex,img,uvs,mod3,mrl3,efx,epv3}`
- `--source <name>`
- `--tag {vanilla,custom,source,reference}`
- `--query, -q <terms>`: Space-separated terms matching path, filename, summary, shader, or attributes.
- `--min-alpha <0..100>` / `--max-alpha <0..100>`: Filter textures by visible alpha coverage %.
- `--white-mask`: Only low-saturation (`mean_sat < 0.08`) tintable white-RGB mask textures.
- `--uv2-only`: Only `.mod3` meshes with 32-byte `UV1+UV2+BYTE_COLOR` (`0x0f06033f`).
- `--shader <name>`: Filter `.mrl3` by shader name (e.g. `VFX_EmissiveFog_Mt`).
- `--has-attr <name>`: Filter `.efx` by attribute name (e.g. `RIBBONBLADE`, `MESH`, `PTBEHAVIOR`).
- `--limit <N>` (default `30`), `--offset <N>` (default `0`).
- `--contact-sheet <out.png>`: Generate a labeled PNG contact sheet with alpha checkerboard and badges.
- `--cols <N>` (default `6`).

```powershell
python -m mhw_efx_studio search --kind tex --tag vanilla --white-mask --min-alpha 5 --limit 18 --contact-sheet white.png
python -m mhw_efx_studio search --kind mod3 --tag vanilla --uv2-only --contact-sheet uv2_meshes.png --cols 4
python -m mhw_efx_studio search --kind mrl3 --tag vanilla --shader VFX_EmissiveFog_Mt
python -m mhw_efx_studio search --kind efx --tag vanilla --has-attr RIBBONBLADE
```

### `preview <asset_id>`
Generate and cache an on-demand preview thumbnail for a `.mod3` or `.efx` asset by its SQLite `id`.

---

## 3. Cross-Asset Validator & Inspectors

### `validate <target>`
Validate a mod `.zip`, unpacked `nativePC/` directory, or single `.efx`/`.epv3`/`.uvs`/`.mod3`/`.mrl3`/`.tex` file. Exits `0` on `PASS`, `1` on `FAIL`.
- `--strict`: Promote context-dependent warnings to `FAIL`.
- `--chunk-root <dir>`: Override vanilla `chunk_combined` lookup path.
- `--no-premul-check`: Skip decoding additive `.tex` files for zero-alpha RGB leak checks.

See [VALIDATOR_RULES.md](VALIDATOR_RULES.md) for all error and warning codes.

### `inspect-mrl3 <path>`
Decode all materials in an `.mrl3` (shader name, `alphaCoef`, CB floats, linked `.tex` paths, and curated VFX shader gotchas).

### `inspect-ptbehavior <efx_path>`
Decode all `PTBEHAVIOR` blocks in an `.efx` with human-readable parameter names (`PTBEHAVIOR_NAMES`) and curated behavior gotchas.

---

## 4. Deterministic Authoring Helpers

### `build-uvs <out_path> --tex <game_tex_path>`
Create a round-trip-verified `.uvs` file with `UVSString.type = 1` (Diffuse) and `UVSGroup.dynamic = 4` guaranteed.
- `--cols <N>` (default `1`), `--rows <N>` (default `1`)
- `--frames <N>` (default `cols * rows`)
- `--inset <float>` (default `0.0`, e.g. `0.001` half-texel bleed guard)

```powershell
python -m mhw_efx_studio build-uvs out.uvs --tex "vfx/dds/my_mod/spark_4x4.tex" --cols 4 --rows 4 --inset 0.001
```

### `list-presets`
List all curated MHW bone presets, supported `TIML` float track names, and Hermite curve presets.

### `apply-timl-preset <efx_path> <out_path>`
Apply a Hermite `TIML` curve preset to an `.efx` entry and recompute `double_buffer` with round-trip verification.
- `--entry <int>`: Entry index in `efx.main`.
- `--track <name>`: e.g. `Mesh.SizeY`, `Mesh.EmissiveColorRate`, `Billboard3D.ColorRate`, `Billboard3D.SizeScalar`, `ScaleAnim.SizeScalarAdd`.
- `--preset {whip_4beat,snap_in_fade_out,flash_decay,pulse_loop,ramp_up}`
- `--duration <frames>` (default `30.0`), `--scale <float>` (default `1.0`), `--slot {0,1}` (default `1` = life axis).

---

## 5. Dual-Background Preview & Packaging

### `preview-dual <target> <out_png>`
Render side-by-side **Daylight (Training Area)** vs **Dark (Fatalis Studio)** QA preview PNG.
- `--mode fast` (default): For `.efx` files — pure-Python `efx_format.sim` with real decoded `.tex`/`.uvs`, outputs `daylight_contrast`, `dark_contrast`, and `daylight_washout_warning`.
- `--mode eevee`: For `.mod3` files — headless Blender EEVEE 3D render with paired `.mrl3` texture & UVs.
- `--frames <N>` (fast mode, default `48`), `--mod-root <dir>`, `--chunk-root <dir>`.

### `package-zip`
Build a clean installable Blender extension `.zip` into `dist/mhw_efx_studio-0.7.8-studio.zip` (excludes `.git/`, `cache/`, `dist/`, `tests/`, `__pycache__/`).
- `--out <path>`: Optional custom output `.zip` path.
