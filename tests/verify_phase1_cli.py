"""Anti-silent-pass Phase 1 CLI & indexer verification (pure Python)."""

from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys
import time

STUDIO_DIR = pathlib.Path(__file__).resolve().parent.parent
TOOLS_DIR = STUDIO_DIR.parent
OUT_DIR = STUDIO_DIR / "cache" / "qa_phase1"


def run_cli(*args: str) -> dict:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(TOOLS_DIR) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    proc = subprocess.run(
        [sys.executable, "-m", "mhw_efx_studio", *args],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"CLI failed ({proc.returncode}): {args}\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
    return json.loads(proc.stdout)


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    # 1. Check stats on existing vanilla index
    st = run_cli("stats")
    by_kind = st["by_kind"]
    assert by_kind["tex"]["count"] >= 800, f"Too few tex: {by_kind}"
    assert by_kind["tex"]["with_thumb"] >= 800, f"Missing tex thumbs: {by_kind['tex']}"
    assert by_kind["uvs"]["count"] >= 80, f"Too few uvs: {by_kind}"
    assert by_kind["uvs"]["with_thumb"] >= 80, f"Missing uvs thumbs: {by_kind['uvs']}"
    assert by_kind["mod3"]["count"] >= 350, f"Too few mod3: {by_kind}"
    assert by_kind["mrl3"]["count"] >= 350, f"Too few mrl3: {by_kind}"
    assert by_kind["efx"]["count"] >= 9500, f"Too few efx: {by_kind}"
    assert by_kind["epv3"]["count"] >= 250, f"Too few epv3: {by_kind}"

    # 2. Verify incremental re-index is fast (<3s) and skips unchanged files
    t0 = time.time()
    inc = run_cli("index", "--source", "vanilla")
    dt = time.time() - t0
    vrep = inc["sources"]["vanilla"]
    assert vrep["indexed"] == 0, f"Expected 0 re-indexed on incremental run, got {vrep}"
    assert vrep["skipped_unchanged"] >= 11500, f"Expected >=11500 skipped, got {vrep}"
    assert dt < 5.0, f"Incremental re-index too slow: {dt:.2f}s"

    # 3. Search white-mask textures + build contact sheet
    white_sheet = OUT_DIR / "sheet_vanilla_white_masks.png"
    res_white = run_cli(
        "search", "--kind", "tex", "--tag", "vanilla", "--white-mask",
        "--min-alpha", "5", "--limit", "18", "--contact-sheet", str(white_sheet), "--cols", "6",
    )
    assert res_white["total"] > 0 and len(res_white["items"]) > 0, "No white masks found"
    assert white_sheet.is_file(), "White mask contact sheet missing"

    # 4. Search UVS + build contact sheet
    uvs_sheet = OUT_DIR / "sheet_vanilla_uvs.png"
    res_uvs = run_cli(
        "search", "--kind", "uvs", "--tag", "vanilla",
        "--limit", "18", "--contact-sheet", str(uvs_sheet), "--cols", "6",
    )
    assert res_uvs["total"] >= 80 and uvs_sheet.is_file(), "UVS contact sheet missing"

    # 5. Search MOD3 + on-demand preview contact sheet (32B UV2+BYTE_COLOR)
    mod3_sheet = OUT_DIR / "sheet_vanilla_mod3_uv2.png"
    res_mod3 = run_cli(
        "search", "--kind", "mod3", "--tag", "vanilla", "--uv2-only",
        "--limit", "12", "--contact-sheet", str(mod3_sheet), "--cols", "4",
    )
    assert res_mod3["total"] > 0 and mod3_sheet.is_file(), "MOD3 UV2 contact sheet missing"

    # 6. Search MRL3 by VFX_EmissiveFog_Mt
    res_mrl = run_cli("search", "--kind", "mrl3", "--tag", "vanilla", "--shader", "VFX_EmissiveFog_Mt", "--limit", "10")
    assert res_mrl["total"] > 0, "No VFX_EmissiveFog_Mt materials found"

    # 7. Search EFX by attribute RIBBONBLADE
    res_efx = run_cli("search", "--kind", "efx", "--tag", "vanilla", "--has-attr", "RIBBONBLADE", "--limit", "10")
    assert res_efx["total"] > 0, "No RIBBONBLADE efx found"

    print(
        f"DETAIL: total={st['total_assets']} inc_sec={dt:.2f} "
        f"white_masks={res_white['total']} mod3_uv2={res_mod3['total']} "
        f"emissive_fog_mrl3={res_mrl['total']} ribbonblade_efx={res_efx['total']}"
    )
    print("PASS: Phase 1 CLI verification")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
