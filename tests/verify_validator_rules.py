"""Validator rules: vanilla patterns must not FAIL, real breakage must still FAIL.

Run: python tests/verify_validator_rules.py   (needs game_files/chunk_combined)
"""
from __future__ import annotations

import pathlib
import shutil
import sys
import tempfile

STUDIO_DIR = pathlib.Path(__file__).resolve().parent.parent
WS_DIR = STUDIO_DIR.parent.parent
sys.path.insert(0, str(STUDIO_DIR.parent))

from mhw_efx_studio.studio import validator as V  # noqa: E402

CR = WS_DIR / "game_files" / "chunk_combined"
UVS_EFX = CR / "vfx" / "efx" / "wp" / "wp03" / "wp03_000.efx"


def codes(report: dict) -> tuple[set[str], set[str]]:
    return {e["code"] for e in report["errors"]}, {w["code"] for w in report["warnings"]}


def check(files: dict[str, bytes]) -> tuple[set[str], set[str]]:
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="mhw_efx_rules_"))
    try:
        for rel, data in files.items():
            p = tmp / "nativePC" / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)
        return codes(V.validate_vfx_target(tmp))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def swap(data: bytes, old: str, new: str) -> bytes:
    assert len(old) == len(new), (old, new)
    a, b = old.encode(), new.encode()
    assert a in data, f"{old} not in sample"
    return data.replace(a, b)


def first_path(kind: int, play: bool, folder_ok=lambda raw: True):
    """A vanilla weapon .efx with a live layer of this kind: (bytes, entry index, path)."""
    for p in sorted((CR / "vfx" / "efx" / "wp").rglob("*.efx")):
        efx = V.EFXFile.parse(p.read_bytes())
        if bool(efx.play) != play:
            continue
        for i, entry in enumerate(efx.main):
            for blk in getattr(entry, "attr_blocks", None) or ():
                if int(blk.type_hash) != kind:
                    continue
                dec = blk.decode()
                raw = V._clean_raw_path(dec.get("path1") or dec.get("path") or dec.get("uvsPath") or "")
                if raw and folder_ok(raw):
                    return p.read_bytes(), i, raw
    raise AssertionError("no vanilla sample")


def switch_off(data: bytes, index: int) -> bytes:
    efx = V.EFXFile.parse(data)
    efx.eof_ints = [i for i in efx.eof_ints if i != index]
    efx.header.count_eof = len(efx.eof_ints)
    return efx.serialize()


def main() -> int:
    # Missing flipbook: FAIL on a live layer, WARN once that layer is switched off
    data, i, raw = first_path(V.UVSEQUENCE, play=False)
    bad = swap(data, raw, raw[:-3] + "zzz")
    e, _ = check({"vfx/efx/t.efx": bad})
    assert "MISSING_UVS" in e, e
    off = bad
    for j, x in enumerate(V.EFXFile.parse(bad).main):
        if any(int(b.type_hash) == V.UVSEQUENCE and V._clean_raw_path(b.decode()["path"]) == raw[:-3] + "zzz"
               for b in (getattr(x, "attr_blocks", None) or ())):
            off = switch_off(off, j)
    e, w = check({"vfx/efx/t.efx": off})
    assert "MISSING_UVS" not in e and "MISSING_UVS" in w, (e, w)

    # With a Play section a non-direct layer can still start: stays FAIL
    data, i, raw = first_path(V.UVSEQUENCE, play=True)
    e, _ = check({"vfx/efx/t.efx": switch_off(swap(data, raw, raw[:-3] + "zzz"), i)})
    assert "MISSING_UVS" in e, e

    # Missing mesh: WARN in a vanilla folder, FAIL in an unknown one or in the mod's own folder
    data, i, raw = first_path(V.MESH, play=False)
    e, w = check({"vfx/efx/t.efx": swap(data, raw, raw[:-3] + "xxx")})
    assert "MISSING_MOD3" not in e and "MISSING_MOD3" in w, (e, w)
    e, _ = check({"vfx/efx/t.efx": swap(data, raw, "q" + raw[1:])})
    assert "MISSING_MOD3" in e, e
    own = V.norm_game_rel(raw).rpartition("/")[0]
    e, _ = check({"vfx/efx/t.efx": swap(data, raw, raw[:-3] + "xxx"), f"{own}/mine.tex": b"TEX\0"})
    assert "MISSING_MOD3" in e, e

    # Flipbooks: multi-frame dynamic=0 and type=0 FAIL, single frame WARN, unused string WARN
    U, S, G, F = V.UVSFile, *(getattr(sys.modules[V.UVSFile.__module__], n) for n in ("UVSString", "UVSGroup", "UVSFrame"))
    ok = r"vfx\dds\cm\cm_hahen\cm_hahen_005_BM"

    def uvs(frames: int, dyn: int, paths: list[str], typ: int = 1) -> bytes:
        fr = [F((k / frames, 0), ((k + 1) / frames, 1)) for k in range(frames)]
        g = G(frames=fr, path_indices=[0], map_count=1, dynamic=dyn, _frame_indices=list(range(frames)))
        return U(groups=[g], strings=[S(path=p, type=typ) for p in paths]).serialize()

    e, w = check({"vfx/uvs/t.uvs": uvs(1, 0, [ok])})
    assert not e and "UVS_DYNAMIC_ZERO" in w, (e, w)
    e, _ = check({"vfx/uvs/t.uvs": uvs(4, 0, [ok])})
    assert "UVS_DYNAMIC_ZERO" in e, e
    e, _ = check({"vfx/uvs/t.uvs": uvs(1, 4, [ok], typ=0)})
    assert "UVS_STRING_TYPE" in e, e
    e, w = check({"vfx/uvs/t.uvs": uvs(1, 4, [ok, r"vfx\dds\nope_BM"])})
    assert "MISSING_TEX" not in e and "MISSING_TEX" in w, (e, w)
    e, _ = check({"vfx/uvs/t.uvs": uvs(1, 4, [r"vfx\dds\nope_BM"])})
    assert "MISSING_TEX" in e, e

    # A missing picture only matters if a live layer plays its sequence
    def two_groups() -> bytes:
        g = [G(frames=[F((0, 0), (1, 1))], path_indices=[k], map_count=1, dynamic=4, _frame_indices=[0]) for k in (0, 1)]
        return U(groups=g, strings=[S(path=p, type=1) for p in (ok, r"vfx\dds\nope_BM")]).serialize()

    for seq, broken in ((0, False), (1, True)):
        data, _, raw = first_path(V.UVSEQUENCE, play=False)
        efx = V.EFXFile.parse(swap(data, raw, raw[:-3] + "zzz"))
        for x in efx.main:
            for b in getattr(x, "attr_blocks", None) or ():
                if int(b.type_hash) == V.UVSEQUENCE:
                    d = b.decode()
                    d.update(sequenceNo=seq, sequenceNoJitter=0)
                    b.encode(d)
        own_uvs = V.norm_game_rel(raw[:-3] + "zzz") + ".uvs"
        e, w = check({"vfx/efx/t.efx": efx.serialize(), own_uvs: two_groups()})
        assert ("MISSING_TEX" in e) == broken and "MISSING_UVS" not in e | w, (seq, e, w)

    # EmissiveFog: every vanilla mesh passes; vertex alpha without vertex colour warns
    seen = 0
    mesh24 = mrl_alpha = None
    for mrl in sorted((CR / "vfx").rglob("*.mrl3")):
        mod = mrl.with_suffix(".mod3")
        if not mod.is_file():
            continue
        mats = [m for m in V.read_materials(mrl.read_bytes()) if "EmissiveFog" in (V.material_type_name(int(m["mmtr_hash"])) or "")]
        if not mats:
            continue
        seen += 1
        e, w = check({"vfx/mod/t.mod3": mod.read_bytes(), "vfx/mod/t.mrl3": mrl.read_bytes()})
        assert "MOD3_UV2_LAYOUT" not in e | w, (str(mrl), e, w)
        types = set(V.parse_mod3_meta(mod.read_bytes())["block_types"])
        if types == {"0xa756f2f9"}:
            mesh24 = mod.read_bytes()
        if any((m["params"] or {}).get("fVertexAlpha") for m in mats):
            mrl_alpha = mrl.read_bytes()
    assert seen > 30 and mesh24 and mrl_alpha, seen
    e, w = check({"vfx/mod/t.mod3": mesh24, "vfx/mod/t.mrl3": mrl_alpha})
    assert "MOD3_UV2_LAYOUT" in w and "MOD3_UV2_LAYOUT" not in e, (e, w)

    print(f"PASS: validator rules ({seen} vanilla EmissiveFog meshes checked)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
