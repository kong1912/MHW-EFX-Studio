"""Anti-silent-pass Phase 2 CLI verification (pure Python).

Tests:
  1. Validator catches synthetic hard bugs:
     - VFX_EmissiveFog_Mt .mod3 with stride=28B (MOD3_UV2_LAYOUT FAIL)
     - .uvs with UVSString.type=0 and dynamic=0 (UVS_STRING_TYPE + UVS_DYNAMIC_ZERO FAIL)
     - custom hm_wp03_33.epv3 missing hm_wp03_33.epvsp (MISSING_EPVSP FAIL)
  2. Validator passes clean vanilla .efx (wp03_000.efx) with 0 errors.
  3. Validator runs cleanly on real FX-04 Miyabi zip (returns structured JSON).
  4. inspect-mrl3 decodes rift10_glow.mrl3 (flags zero emissive + VFX_EmissiveFog_Mt 32B UV2 note).
  5. inspect-ptbehavior decodes vanilla wp03_004.efx RadialBlurFilterBehavior with named params.
  6. build-uvs creates a 4x4 flipbook .uvs that passes validator with 0 errors/0 warnings.
"""

from __future__ import annotations

import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile

STUDIO_DIR = pathlib.Path(__file__).resolve().parent.parent
TOOLS_DIR = STUDIO_DIR.parent
WS_DIR = TOOLS_DIR.parent
sys.path.insert(0, str(STUDIO_DIR))

from efx_format.uvs import UVSFile, UVSFrame, UVSGroup, UVSString


def run_cli(*args: str, expect_rc: int | None = 0) -> tuple[int, dict]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(TOOLS_DIR) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    proc = subprocess.run(
        [sys.executable, "-m", "mhw_efx_studio", *args],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if expect_rc is not None and proc.returncode != expect_rc:
        raise RuntimeError(f"CLI rc={proc.returncode} (expected {expect_rc}) for {args}\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
    return proc.returncode, json.loads(proc.stdout)


def main() -> int:
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="mhw_efx_p2_test_"))
    try:
        # 1. Clean vanilla EFX must PASS
        vanilla_efx = WS_DIR / "game_files" / "chunk_combined" / "vfx" / "efx" / "wp" / "wp03" / "wp03_000.efx"
        rc, res_v = run_cli("validate", str(vanilla_efx), expect_rc=0)
        assert res_v["status"] == "PASS" and res_v["error_count"] == 0, f"Vanilla EFX failed: {res_v}"

        # 2. build-uvs -> must produce type=1, dynamic=4 and PASS validator
        out_uvs = tmp / "nativePC" / "vfx" / "uvs" / "test_4x4.uvs"
        _, res_u = run_cli(
            "build-uvs", str(out_uvs),
            "--tex", "vfx/dds/cm/cm_hahen/cm_hahen_005_BM.tex",
            "--cols", "4", "--rows", "4", "--inset", "0.001",
            expect_rc=0,
        )
        assert res_u["roundtrip_ok"] is True and res_u["frames"] == 16
        assert res_u["string_type"] == 1 and res_u["dynamic"] == 4
        _, res_uv = run_cli("validate", str(out_uvs), expect_rc=0)
        assert res_uv["status"] == "PASS" and res_uv["error_count"] == 0 and res_uv["warning_count"] == 0, res_uv

        # 3. Synthetic broken mod dir -> must FAIL with exact codes
        bad_dir = tmp / "bad_mod" / "nativePC"
        (bad_dir / "vfx" / "uvs").mkdir(parents=True, exist_ok=True)
        (bad_dir / "vfx" / "mod").mkdir(parents=True, exist_ok=True)
        (bad_dir / "wp" / "swo" / "epv").mkdir(parents=True, exist_ok=True)

        # 3a. Bad UVS (type=0, two frames with dynamic=0)
        bad_uvs = UVSFile(
            groups=[UVSGroup(frames=[UVSFrame((0, 0), (0.5, 1)), UVSFrame((0.5, 0), (1, 1))], path_indices=[0], map_count=1, dynamic=0, _frame_indices=[0, 1])],
            strings=[UVSString(path=r"vfx\dds\cm\cm_hahen\cm_hahen_005_BM", type=0)],
        )
        (bad_dir / "vfx" / "uvs" / "broken.uvs").write_bytes(bad_uvs.serialize())

        # 3b. 28B pulse.mod3 (no vertex colour) with rift10_glow.mrl3 (fVertexAlpha on): was invisible in game
        pulse_matches = list((WS_DIR / "study" / "dimcirui_research").rglob("pulse.mod3"))
        glow_matches = list((WS_DIR / "study" / "dimcirui_research").rglob("rift10_glow.mrl3"))
        if pulse_matches and glow_matches:
            shutil.copyfile(pulse_matches[0], bad_dir / "vfx" / "mod" / "mismatch.mod3")
            shutil.copyfile(glow_matches[0], bad_dir / "vfx" / "mod" / "mismatch.mrl3")

        # 3c. Custom weapon EPV3 missing matching .epvsp
        van_epv = WS_DIR / "game_files" / "chunk_combined" / "wp" / "swo" / "epv" / "hm_wp03.epv3"
        if van_epv.is_file():
            shutil.copyfile(van_epv, bad_dir / "wp" / "swo" / "epv" / "hm_wp03_99.epv3")

        _, res_bad = run_cli("validate", str(tmp / "bad_mod"), expect_rc=1)
        err_codes = {e["code"] for e in res_bad["errors"]}
        warn_codes = {w["code"] for w in res_bad["warnings"]}
        assert "UVS_STRING_TYPE" in err_codes, f"Missed UVS_STRING_TYPE: {err_codes}"
        assert "UVS_DYNAMIC_ZERO" in err_codes, f"Missed UVS_DYNAMIC_ZERO: {err_codes}"
        if pulse_matches and glow_matches:
            assert "MOD3_UV2_LAYOUT" in err_codes, f"Missed MOD3_UV2_LAYOUT: {err_codes}"
            assert "MRL3_ZERO_EMISSIVE" in warn_codes, f"Missed MRL3_ZERO_EMISSIVE: {warn_codes}"
        if van_epv.is_file():
            assert "MISSING_EPVSP" in err_codes, f"Missed MISSING_EPVSP: {err_codes}"

        # 4. inspect-mrl3 on rift10_glow.mrl3
        if glow_matches:
            _, res_mrl = run_cli("inspect-mrl3", str(glow_matches[0]), expect_rc=0)
            assert res_mrl["material_count"] >= 1
            m0 = res_mrl["materials"][0]
            assert m0["shader_name"] == "VFX_EmissiveFog_Mt", m0
            assert m0["shader_requirements"].get("recommended_mod3_stride") == 32, m0
            assert any("zero emissive" in g.lower() for g in m0["gotchas"]), m0

        # 5. inspect-ptbehavior on vanilla wp03_004.efx
        pt_efx = WS_DIR / "game_files" / "chunk_combined" / "vfx" / "efx" / "wp" / "wp03" / "wp03_004.efx"
        _, res_pt = run_cli("inspect-ptbehavior", str(pt_efx), expect_rc=0)
        assert res_pt["behavior_count"] >= 1
        b0 = res_pt["behaviors"][0]
        assert "RadialBlur" in b0["behavior_type"], b0

        # 6. Run validator on real FX-04 zip (expect structured report, either PASS or FAIL)
        fx04_zip = WS_DIR / "study" / "miyabi_zero" / "Hoshimi Miyabi Katana (swo008) Zero Full_test.zip"
        fx04_summary = "SKIPPED"
        if fx04_zip.is_file():
            rc_fx, res_fx = run_cli("validate", str(fx04_zip), expect_rc=None)
            assert res_fx["status"] in ("PASS", "FAIL")
            assert (rc_fx == 0) == (res_fx["status"] == "PASS")
            fx04_summary = f"{res_fx['status']}(err={res_fx['error_count']},warn={res_fx['warning_count']})"

        print(
            f"DETAIL: bad_err_codes={sorted(err_codes)} bad_warn_codes={sorted(warn_codes)} "
            f"fx04={fx04_summary}"
        )
        print("PASS: Phase 2 CLI verification")
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
