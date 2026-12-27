"""Anti-silent-pass Phase 3 CLI verification (pure Python)."""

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
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="mhw_efx_p3_test_"))
    try:
        # 1. list-presets
        lp = run_cli("list-presets")
        assert len(lp["bones"]) >= 10, lp
        assert "Mesh.SizeY" in lp["timl_tracks"]
        assert "whip_4beat" in lp["curve_presets"]

        # 2. apply-timl-preset on a real vanilla .efx and verify round-trip + validator PASS
        src_efx = WS_DIR / "game_files" / "chunk_combined" / "vfx" / "efx" / "wp" / "wp03" / "wp03_000.efx"
        out_efx = tmp / "wp03_000_whip.efx"
        res = run_cli(
            "apply-timl-preset",
            str(src_efx),
            str(out_efx),
            "--entry", "0",
            "--track", "Mesh.SizeY",
            "--preset", "whip_4beat",
            "--duration", "24",
            "--scale", "1.5",
            "--slot", "1",
        )
        assert res["roundtrip_ok"] is True and res["keyframe_count"] == 4, res
        assert out_efx.is_file() and out_efx.stat().st_size > 0

        # Validate patched EFX
        vres = run_cli("validate", str(out_efx))
        assert vres["status"] == "PASS" and vres["error_count"] == 0, vres

        print(f"DETAIL: bones={len(lp['bones'])} tracks={len(lp['timl_tracks'])} timl_bytes={res['timl_bytes']}")
        print("PASS: Phase 3 CLI verification")
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
