"""Anti-silent-pass Phase 4 verification: Dual-BG Preview (Fast + EEVEE), MCP Server, Extension Zip."""

from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys
import zipfile

STUDIO_DIR = pathlib.Path(__file__).resolve().parent.parent
TOOLS_DIR = STUDIO_DIR.parent
WS_DIR = TOOLS_DIR.parent
OUT_DIR = STUDIO_DIR / "cache" / "qa_phase4"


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


def test_mcp_stdio() -> dict:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(TOOLS_DIR) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    reqs = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "search_assets", "arguments": {"kind": "mod3", "tag": "vanilla", "uv2_only": True, "limit": 3}},
        },
    ]
    payload = "\n".join(json.dumps(r) for r in reqs) + "\n"
    proc = subprocess.run(
        [sys.executable, str(STUDIO_DIR / "mcp_server.py")],
        input=payload,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"MCP server failed ({proc.returncode}):\n{proc.stderr}")
    lines = [json.loads(l) for l in proc.stdout.strip().splitlines() if l.strip()]
    assert len(lines) == 3, f"Expected 3 JSON-RPC responses, got {len(lines)}: {lines}"
    assert lines[0]["result"]["serverInfo"]["name"] == "mhw-efx-studio"
    assert len(lines[1]["result"]["tools"]) >= 17
    call_res = json.loads(lines[2]["result"]["content"][0]["text"])
    assert call_res["total"] >= 10, call_res
    return {"tools": len(lines[1]["result"]["tools"]), "uv2_hits": call_res["total"]}


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    # 1. Tier 1 Fast Dual-BG Preview on vanilla wp03_004.efx
    efx_sample = WS_DIR / "game_files" / "chunk_combined" / "vfx" / "efx" / "wp" / "wp03" / "wp03_004.efx"
    fast_png = OUT_DIR / "dual_fast_wp03_004.png"
    res_fast = run_cli("preview-dual", str(efx_sample), str(fast_png), "--mode", "fast", "--frames", "40")
    assert fast_png.is_file() and fast_png.stat().st_size > 2000, res_fast
    assert res_fast["peak_items"] > 0, res_fast

    # 2. Tier 2 EEVEE Dual-BG 3D Preview on a vanilla 32B-UV2+VC .mod3 (must be non-blank!)
    mod3_matches = list((WS_DIR / "game_files" / "chunk_combined" / "vfx").rglob("md_cm_etc000.mod3"))
    assert mod3_matches, "Could not find md_cm_etc000.mod3"
    eevee_png = OUT_DIR / "dual_eevee_md_cm_etc000.png"
    res_eevee = run_cli("preview-dual", str(mod3_matches[0]), str(eevee_png), "--mode", "eevee")
    assert eevee_png.is_file() and eevee_png.stat().st_size > 2000, res_eevee
    import numpy as np
    from PIL import Image
    arr = np.asarray(Image.open(eevee_png).convert("RGB"), dtype=np.float32)
    h, w, _ = arr.shape
    day_std = float(np.std(arr[60:, 20 : w // 2 - 20]))
    dark_std = float(np.std(arr[60:, w // 2 + 20 : w - 20]))
    assert day_std > 3.0 and dark_std > 3.0, f"EEVEE render looks blank! day_std={day_std:.2f}, dark_std={dark_std:.2f}"

    # 3. Thin stdio MCP server test
    mcp_info = test_mcp_stdio()

    # 4. Extension .zip packaging test
    zip_res = run_cli("package-zip")
    zp = pathlib.Path(zip_res["out_zip"])
    assert zp.is_file() and zip_res["files"] > 50, zip_res
    with zipfile.ZipFile(zp, "r") as zf:
        names = zf.namelist()
        assert "blender_manifest.toml" in names, "Missing blender_manifest.toml in zip"
        assert "__init__.py" in names, "Missing __init__.py in zip"
        assert "blender_efx/asset_browser.py" in names, "Missing asset_browser.py in zip"
        assert "studio/validator.py" in names, "Missing validator.py in zip"
        assert not any(n.startswith("cache/") or n.startswith(".git/") or n.startswith("dist/") for n in names), "Leaked cache/.git/dist into zip"

    print(
        f"DETAIL: fast_peak={res_fast['peak_items']} fast_tex={res_fast['decoded_entry_textures']} "
        f"eevee_emi={res_eevee['emissive_strength']} mcp={mcp_info} zip_files={zip_res['files']} zip_md5={zip_res['md5']}"
    )
    print("PASS: Phase 4 verification")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
