"""Anti-silent-pass Phase 5 verification: AI-Agent Inspectors, Patchers, TEX Builder, Validator Guards, EEVEE Turntable, and 17-Tool MCP Server."""

from __future__ import annotations

import json
import os
import pathlib
import shutil
import struct
import subprocess
import sys
import tempfile

import numpy as np
from PIL import Image

STUDIO_DIR = pathlib.Path(__file__).resolve().parent.parent
TOOLS_DIR = STUDIO_DIR.parent
WS_DIR = TOOLS_DIR.parent
CR = WS_DIR / "game_files" / "chunk_combined"


def run_cli(*args: str, allow_fail: bool = False) -> tuple[int, dict]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(TOOLS_DIR) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    proc = subprocess.run(
        [sys.executable, "-m", "mhw_efx_studio", *args],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0 and not allow_fail:
        raise RuntimeError(f"CLI failed ({proc.returncode}): {args}\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
    return proc.returncode, json.loads(proc.stdout)


def main() -> int:
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="mhw_efx_p5_"))
    try:
        # 1. inspect-efx & inspect-epv3
        efx_src = CR / "vfx" / "efx" / "wp" / "wp03" / "wp03_000.efx"
        _, ie = run_cli("inspect-efx", str(efx_src))
        assert ie["header"]["entry_count"] > 0 and len(ie["entries"]) == ie["header"]["entry_count"]
        assert any("uvs_path" in (e.get("summary") or {}) for e in ie["entries"])

        epv_src = next((CR / "wp").rglob("*.epv3"))
        _, iepv = run_cli("inspect-epv3", str(epv_src))
        assert iepv["group_count"] > 0 and iepv["record_count"] > 0
        assert any(r["paths"] for g in iepv["groups"] for r in g["records"])

        # 2. patch-efx + diff-efx (field edit + path remap)
        patched_efx = tmp / "patched_wp03.efx"
        target_entry = next(
            e["index"] for e in ie["entries"] if "LIFE" in (e.get("attr_types") or [])
        )
        _, p_res = run_cli(
            "patch-efx",
            str(efx_src),
            str(patched_efx),
            "--patches",
            json.dumps([{"entry": target_entry, "attr": "LIFE", "set": {"keepFrame": 42}}]),
            "--remap",
            "vfx\\uvs\\=vfx\\uvs\\qa_clone\\",
        )
        assert p_res["roundtrip_ok"] and p_res["patches_applied"] >= 1 and p_res["paths_remapped"] >= 1

        _, df = run_cli("diff-efx", str(efx_src), str(patched_efx))
        assert not df["identical"] and df["entry_diff_count"] >= 1
        found_keep = any(
            "LIFE" in (ed.get("field_diffs") or {})
            and (ed["field_diffs"]["LIFE"].get("keepFrame") or {}).get("b") == 42
            for ed in df["entry_diffs"]
        )
        assert found_keep, f"diff-efx did not detect LIFE.keepFrame=42: {df}"

        # 3. recolor-efx (with brightness scale + clear EPV slots)
        recolored_efx = tmp / "recolored_wp03.efx"
        _, rc = run_cli(
            "recolor-efx",
            str(efx_src),
            str(recolored_efx),
            "--rgb",
            "40,210,255",
            "--brightness",
            "1.5",
            "--clear-epv-slots",
        )
        assert rc["roundtrip_ok"] and rc["colors_changed"] > 0

        # 4. patch-mrl3 (CB float + texture string)
        mrl3_src = next((CR / "vfx" / "mod").rglob("*.mrl3"))
        _, m_before = run_cli("inspect-mrl3", str(mrl3_src))
        # Find first material with a texture and a float/float[3..4] param
        patch_param_name = None
        patch_tex_slot = None
        for mat in m_before["materials"]:
            for k, v in (mat.get("params") or {}).items():
                if isinstance(v, (float, list)):
                    patch_param_name = (mat["index"], k, v)
                    break
            for tk in (mat.get("textures") or {}):
                patch_tex_slot = (mat["index"], tk)
                break
            if patch_param_name and patch_tex_slot:
                break
        assert patch_param_name and patch_tex_slot
        patched_mrl3 = tmp / "patched.mrl3"
        mi_p, pk, pv = patch_param_name
        new_pval = [1.25, 2.5, 3.75, 1.0] if isinstance(pv, list) else 2.25
        _, pm = run_cli(
            "patch-mrl3",
            str(mrl3_src),
            str(patched_mrl3),
            "--params",
            json.dumps({pk: new_pval}),
            "--textures",
            json.dumps({patch_tex_slot[1]: "vfx/dds/qa_custom/test_BM"}),
            "--mat-index",
            str(mi_p),
        )
        assert pm["roundtrip_ok"] and pm["params_patched"] and pm["textures_patched"]
        _, m_after = run_cli("inspect-mrl3", str(patched_mrl3))
        assert m_after["materials"][mi_p]["textures"][patch_tex_slot[1]] == r"vfx\dds\qa_custom\test_BM"

        # 5. patch-epv3
        patched_epv = tmp / "patched.epv3"
        g0 = iepv["groups"][0]
        r0 = g0["records"][0]
        _, pe = run_cli(
            "patch-epv3",
            str(epv_src),
            str(patched_epv),
            "--updates",
            json.dumps([{"group_id": g0["group_id"], "record_id": r0["record_id"], "set": {"bone_id": 200}}]),
        )
        assert pe["roundtrip_ok"] and pe["records_updated"] >= 1
        _, iepv2 = run_cli("inspect-epv3", str(patched_epv), "--group", str(g0["group_id"]))
        assert iepv2["groups"][0]["records"][0]["bone_id"] == 200

        # 6. build-tex (PNG with non-black RGB at alpha==0 -> --premul BC7_SRGB + full mip chain -> validates clean!)
        arr = np.zeros((128, 128, 4), dtype=np.uint8)
        arr[..., :3] = 255  # bright white even where alpha == 0!
        yy, xx = np.mgrid[0:128, 0:128]
        dist = np.sqrt((xx - 64) ** 2 + (yy - 64) ** 2)
        arr[..., 3] = np.clip((1.0 - dist / 52.0) * 255.0, 0, 255).astype(np.uint8)
        in_png = tmp / "additive_spark.png"
        Image.fromarray(arr, mode="RGBA").save(in_png)

        out_tex = tmp / "additive_spark_BM.tex"
        _, bt = run_cli("build-tex", str(in_png), str(out_tex), "--format", "BC7_SRGB", "--premul")
        assert bt["roundtrip_ok"] and bt["width"] == 128 and bt["mips"] == 8 and bt["srgb_flag"] == 1
        assert bt["decoded_stats"]["zero_alpha_max_rgb"] <= 16, f"Premul failed: {bt['decoded_stats']}"

        code_vt, vt = run_cli("validate", str(out_tex), "--strict")
        assert code_vt == 0 and vt["status"] == "PASS", f"Built .tex failed strict validate: {vt}"

        # 7. New validator guards: MOD3_MISSING_MRL3 + EFX_TIML_CORRUPT + TEX_SRGB_FLAG_MISMATCH
        mod_dir = tmp / "bad_mod" / "nativePC" / "vfx" / "mod" / "qa_orphan"
        mod_dir.mkdir(parents=True)
        sample_mod3 = next((CR / "vfx" / "mod").rglob("md_cm_etc000.mod3"))
        shutil.copy2(sample_mod3, mod_dir / "orphan_mesh.mod3")

        # Corrupt a TEX u32@0x44 srgb_flag -> 0 on BC7
        bad_tex_bytes = bytearray(out_tex.read_bytes())
        struct.pack_into("<I", bad_tex_bytes, 0x44, 0)
        (mod_dir / "bad_srgb.tex").write_bytes(bytes(bad_tex_bytes))

        code_bm, vbm = run_cli("validate", str(tmp / "bad_mod"), "--strict", allow_fail=True)
        bm_codes = {e["code"] for e in vbm["errors"]}
        assert code_bm != 0 and "MOD3_MISSING_MRL3" in bm_codes and "TEX_SRGB_FLAG_MISMATCH" in bm_codes, bm_codes

        # 8. EEVEE 3-angle turntable preview
        tt_png = tmp / "turntable_3angle.png"
        _, tt = run_cli("preview-dual", str(sample_mod3), str(tt_png), "--mode", "eevee", "--angles", "3")
        assert tt["angles"] == 3 and tt_png.is_file()
        tw, th = Image.open(tt_png).size
        assert tw > th, f"Expected wide 3-column turntable PNG, got {tw}x{th}"

        # 9. Full 17-tool MCP server smoke test (including compact search_assets, list_presets, inspect_efx, diff_efx)
        reqs = "\n".join([
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize"}),
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}),
            json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "list_presets", "arguments": {}}}),
            json.dumps({"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "search_assets", "arguments": {"kind": "tex", "limit": 2}}}),
            json.dumps({"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "inspect_efx", "arguments": {"path": str(efx_src)}}}),
            json.dumps({"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "diff_efx", "arguments": {"path_a": str(efx_src), "path_b": str(patched_efx)}}}),
        ]) + "\n"
        clean_env = {k: v for k, v in os.environ.items() if k.upper() != "PYTHONPATH"}
        proc = subprocess.run([sys.executable, str(STUDIO_DIR / "mcp_server.py")], input=reqs, env=clean_env, capture_output=True, text=True, check=False)
        assert proc.returncode == 0, proc.stderr
        resps = [json.loads(ln) for ln in proc.stdout.strip().splitlines() if ln.strip()]
        tools = resps[1]["result"]["tools"]
        assert len(tools) == 17, f"Expected 17 MCP tools, got {len(tools)}"
        presets_res = json.loads(resps[2]["result"]["content"][0]["text"])
        assert "BC7_SRGB" in presets_res["tex_formats"]
        search_res = json.loads(resps[3]["result"]["content"][0]["text"])
        assert "meta" not in search_res["items"][0], "MCP compact mode should omit bulky meta by default"
        diff_res = json.loads(resps[5]["result"]["content"][0]["text"])
        assert not diff_res["identical"]

        print(
            f"DETAIL: mcp_tools={len(tools)} efx_entries={ie['header']['entry_count']} "
            f"epv_groups={iepv['group_count']} tex_mips={bt['mips']} premul_zero_a={bt['decoded_stats']['zero_alpha_max_rgb']} "
            f"turntable={tw}x{th}"
        )
        print("PASS: Phase 5 AI-Agent verification")
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
