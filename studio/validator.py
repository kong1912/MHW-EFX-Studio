"""Cross-Asset MHW VFX Validator (pure Python, zero bpy dependency).

Validates a mod .zip, unpacked nativePC/ directory, or single VFX file against
proven MHW: Iceborne invariants:
  Hard FAILs:
    - ZIP CRC corruption / invalid binary headers (MOD3, MRL3, TEX, UVS, EFX, EPV3)
    - UVS with UVSString.type == 0 or zero UVSGroup.dynamic on multi-frame flipbooks
    - Unresolvable .efx/.uvs/.mod3/.mrl3/.tex paths used by a live layer, or double
      backslashes (\\\\)
    - TEX non-PoT (except format 2 VAT _VM.tex)
    - Custom weapon class table hm_wpNN_XX.epv3 missing matching hm_wpNN_XX.epvsp
  Context-dependent WARNs (promoted to FAIL with strict=True):
    - MRL3 on emissive VFX shader with fEmissiveMapFactor == [0, 0, 0]
    - RIBBONBLADE with width * head.size > 200 cm (blowout guard)
    - .shlp files or TONEMAPFILTER (B&W LUT) blocks present
    - LIFE.indefiniteLifespan == 1 in one-shot weapon attack .efx
    - MESH entry carrying a MATERIAL block (overrides .mrl3 textures)
    - VFX_EmissiveFog_Mt with fVertexAlpha on, but no vertex colour in the MOD3
      (hard FAIL for the 28B UV1+UV2 layout, which was invisible in game)
    - Single-frame UVSGroup with dynamic == 0, single-mip TEX (ui/ is skipped)
    - Additive (blendStateType == 2) TEX with non-black RGB where alpha == 0
    - Missing files that nothing live uses: switched-off layers, unused UVS strings
    - Live MESH whose .mod3 is absent from an existing vanilla folder (draws nothing)

Vanilla files (chunk_combined, 2026-12-29) are the reference for what is an error:
they use the "warn" patterns above, so those cannot be proof of a broken mod.
"""

from __future__ import annotations

import pathlib
import re
import struct
import sys
import zipfile
from typing import Any

_STUDIO_PARENT = str(pathlib.Path(__file__).resolve().parent.parent)
if _STUDIO_PARENT not in sys.path:
    sys.path.insert(0, _STUDIO_PARENT)

from efx_format.efxfile import EFXFile
from efx_format.hashes import (
    BILLBOARD2D,
    BILLBOARD3D,
    EMITTERSHAPEMESH,
    LIFE,
    LIGHTNING,
    MATERIAL,
    MESH,
    PLANE,
    RGBWATER,
    RIBBON,
    RIBBONBLADE,
    SHADERSETTINGS,
    STRAINRIBBON,
    TONEMAPFILTER,
    TUBELIGHT,
    TURBULENCE,
    UVSEQUENCE,
)
from efx_format.material.meta import material_type_name
from efx_format.material.mrl3_reader import read_materials
from efx_format.timl import parse_timl
from efx_format.uvs import UVSFile
from epv_format.epv import EPVFile

from .parsers import parse_mod3_meta, parse_uvs_meta
from .paths import default_chunk_root, norm_game_rel, strip_known_ext
from .tex_decode import batch_decode_tex_files, parse_tex_header

_CUSTOM_WP_EPV_RE = re.compile(
    r"^(wp/[^/]+)/epv/(hm_wp\d+(?:mus)?_\d+)\.epv3$", re.IGNORECASE
)
# MOD3 vertex layouts that carry BYTE_COLOR (32B UV1+UV2+colour, 28B UV1+colour).
# Every vanilla VFX_EmissiveFog_Mt material with fVertexAlpha on has one of these.
_VERTEX_COLOUR_BLOCK_TYPES = frozenset({"0x0f06033f", "0x818904dc"})
_UV2_NO_COLOUR_BLOCK_TYPE = "0xa5104ca0"  # 28B, UV1+UV2, no vertex colour
_ALWAYS_ON_NAME_HINTS = ("always", "aura", "idle", "sheath", "gauge", "glow", "stay", "loop", "buf", "buff")


def _clean_raw_path(val: Any) -> str:
    if isinstance(val, bytes):
        val = val.split(b"\x00")[0].decode("ascii", errors="replace")
    return str(val or "").rstrip("\x00").strip()


def _has_double_backslash(raw: str) -> bool:
    return "\\\\" in raw


def _live_entry_indices(efx: EFXFile) -> set[int]:
    """Main entries the game can start.

    Without a Play section only direct-trigger (EOF) entries can start: vanilla weapon
    files never have a non-direct entry there. With a Play section, treat all as live.
    """
    if getattr(efx, "play", None):
        return set(range(len(efx.main)))
    return set(getattr(efx, "eof_ints", ()) or ())


def _uvs_sequence_picks(files: dict[str, bytes]) -> dict[str, set[int] | None]:
    """UVS stem -> sequence numbers that live layers in this mod play (None = any)."""
    picks: dict[str, set[int] | None] = {}
    for rel, data in files.items():
        if not rel.lower().endswith(".efx"):
            continue
        try:
            efx = EFXFile.parse(data)
        except Exception:
            continue  # reported as EFX_PARSE later
        live = _live_entry_indices(efx)
        for ei, entry in enumerate(efx.main):
            for blk in getattr(entry, "attr_blocks", None) or ():
                if int(blk.type_hash) != UVSEQUENCE:
                    continue
                try:
                    dec = blk.decode()
                    raw = _clean_raw_path(dec.get("path") or dec.get("uvsPath") or "")
                    seq, jitter = int(dec["sequenceNo"]), int(dec["sequenceNoJitter"])
                except Exception:
                    continue
                stem = strip_known_ext(norm_game_rel(raw)).lower()
                if ei not in live:
                    picks.setdefault(stem, set())
                elif jitter or seq < 0 or picks.get(stem, set()) is None:
                    picks[stem] = None
                else:
                    picks.setdefault(stem, set()).add(seq)
    return picks


def _load_target_files(target: pathlib.Path) -> tuple[dict[str, bytes], str]:
    """Load mod files keyed by normalized game-relative path (under nativePC/)."""
    files: dict[str, bytes] = {}
    if target.is_file() and target.suffix.lower() == ".zip":
        with zipfile.ZipFile(target, "r") as zf:
            bad = zf.testzip()
            if bad is not None:
                raise ValueError(f"ZIP CRC error in member: {bad}")
            for info in zf.infolist():
                if info.is_dir():
                    continue
                rel = norm_game_rel(info.filename)
                files[rel] = zf.read(info.filename)
        return files, "zip"

    if target.is_dir():
        root = target / "nativePC" if (target / "nativePC").is_dir() else target
        for p in sorted(root.rglob("*")):
            if p.is_file():
                rel = norm_game_rel(p.relative_to(root).as_posix())
                files[rel] = p.read_bytes()
        return files, "dir"

    if target.is_file():
        rel = norm_game_rel(target.name)
        files[rel] = target.read_bytes()
        return files, "file"

    raise FileNotFoundError(f"Target not found: {target}")


class _Resolver:
    """Find a referenced file in the mod, an optional mod root, then vanilla."""

    def __init__(
        self,
        bundled: dict[str, bytes],
        chunk_root: pathlib.Path | None,
        mod_root: pathlib.Path | None = None,
    ):
        self.bundled_lower = {k.lower(): k for k in bundled}
        self.bundled = bundled
        self.chunk_root = chunk_root
        self.mod_roots: list[pathlib.Path] = []
        if mod_root is not None:
            mr = pathlib.Path(mod_root)
            if (mr / "nativePC").is_dir():
                self.mod_roots.append(mr / "nativePC")
            if mr.is_dir():
                self.mod_roots.append(mr)

    def resolve(self, raw_rel: str, ext: str) -> tuple[str | None, bytes | None]:
        """Return (origin 'bundled'|'mod'|'vanilla'|None, bytes_or_None)."""
        norm = norm_game_rel(raw_rel)
        if not norm:
            return None, None
        cand = norm if norm.lower().endswith(ext) else (norm + ext)
        hit = self.bundled_lower.get(cand.lower())
        if hit is not None:
            return "bundled", self.bundled[hit]
        for mr in self.mod_roots:
            mp = mr / cand
            if mp.is_file():
                return "mod", mp.read_bytes()
        if self.chunk_root is not None:
            vp = self.chunk_root / cand
            if vp.is_file():
                return "vanilla", vp.read_bytes()
        return None, None

    def in_vanilla_folder(self, raw_rel: str) -> bool:
        """True when the folder is vanilla and the mod bundles nothing in it."""
        folder = norm_game_rel(raw_rel).rpartition("/")[0]
        if not folder or self.chunk_root is None:
            return False
        if any(k.rpartition("/")[0] == folder.lower() for k in self.bundled_lower):
            return False
        return (self.chunk_root / folder).is_dir()

    def exists(self, raw_rel: str, ext: str) -> str | None:
        norm = norm_game_rel(raw_rel)
        if not norm:
            return None
        cand = norm if norm.lower().endswith(ext) else (norm + ext)
        if cand.lower() in self.bundled_lower:
            return "bundled"
        for mr in self.mod_roots:
            if (mr / cand).is_file():
                return "mod"
        if self.chunk_root is not None and (self.chunk_root / cand).is_file():
            return "vanilla"
        return None


def validate_vfx_target(
    target: str | pathlib.Path,
    strict: bool = False,
    chunk_root: str | pathlib.Path | None = None,
    check_additive_premul: bool = True,
    mod_root: str | pathlib.Path | None = None,
) -> dict[str, Any]:
    """Run all cross-asset VFX checks on a .zip, nativePC dir, or single VFX file."""
    tp = pathlib.Path(target)
    cr = pathlib.Path(chunk_root) if chunk_root else default_chunk_root()
    mr = pathlib.Path(mod_root) if mod_root else None

    errors: list[dict[str, str]] = []
    warnings: list[dict[str, str]] = []

    def add_err(code: str, file: str, msg: str) -> None:
        errors.append({"code": code, "file": file, "message": msg})

    def add_warn(code: str, file: str, msg: str) -> None:
        entry = {"code": code, "file": file, "message": msg}
        if strict:
            errors.append(entry)
        else:
            warnings.append(entry)

    try:
        files, mode = _load_target_files(tp)
    except Exception as exc:
        add_err("ARCHIVE_LOAD", str(tp), str(exc))
        return {
            "status": "FAIL",
            "strict": strict,
            "target": str(tp),
            "mode": "error",
            "error_count": len(errors),
            "warning_count": 0,
            "errors": errors,
            "warnings": warnings,
            "checked": {},
        }

    resolver = _Resolver(files, cr, mod_root=mr)
    counts = {"efx": 0, "epv3": 0, "uvs": 0, "mod3": 0, "mrl3": 0, "tex": 0, "shlp": 0}

    # Track which .tex files are referenced by additive (blendStateType == 2) EFX entries
    additive_tex_refs: dict[str, list[str]] = {}
    # Track which .mod3 files pair with VFX_EmissiveFog_Mt that reads vertex alpha
    mrl3_vertex_alpha_stems: set[str] = set()
    # Cache parsed UVS linked textures
    uvs_linked_tex: dict[str, list[str]] = {}

    # 1. Check .shlp leaks
    for rel in sorted(files):
        if rel.lower().endswith(".shlp"):
            counts["shlp"] += 1
            add_warn("SHLP_PRESENT", rel, "Unrequested .shlp shell file bundled in mod")

    # 2. Check .mrl3 files first (so .mod3 check knows paired shader)
    for rel, data in sorted(files.items()):
        if not rel.lower().endswith(".mrl3"):
            continue
        counts["mrl3"] += 1
        if len(data) < 0x28 or data[:4] != b"MRL\x00":
            add_err("MRL3_HEADER", rel, f"Invalid MRL3 magic or truncated header ({len(data)}B)")
            continue
        try:
            mats = read_materials(data)
        except Exception as exc:
            add_err("MRL3_PARSE", rel, f"Failed to parse MRL3: {exc}")
            continue

        stem = strip_known_ext(rel).lower()
        for mi, m in enumerate(mats):
            sh = int(m["mmtr_hash"])
            sname = material_type_name(sh) or f"0x{sh:08x}"
            is_efog = "EmissiveFog" in sname
            if is_efog and (m.get("params") or {}).get("fVertexAlpha"):
                mrl3_vertex_alpha_stems.add(stem)

            # Check texture references inside MRL3
            for slot, raw_tp in (m.get("textures") or {}).items():
                raw_s = _clean_raw_path(raw_tp)
                if not raw_s:
                    continue
                if _has_double_backslash(raw_s):
                    add_err("DOUBLE_BACKSLASH", rel, f"mat[{mi}].{slot} contains double backslash: {raw_s!r}")
                if resolver.exists(raw_s, ".tex") is None:
                    add_err("MISSING_TEX", rel, f"mat[{mi}].{slot} unresolved .tex: {raw_s}")

            # Check zero emissive on emissive VFX shaders
            if is_efog or "FakeInner" in sname or "VFX_" in sname:
                params = m.get("params") or {}
                for k, v in params.items():
                    if "emissive" in k.lower() and "factor" in k.lower():
                        if isinstance(v, (list, tuple)) and all(abs(float(x)) < 1e-5 for x in v[:3]):
                            add_warn(
                                "MRL3_ZERO_EMISSIVE",
                                rel,
                                f"mat[{mi}] ({sname}) has {k} = {v[:3]} (dim/invisible unless dark layer)",
                            )
                        elif isinstance(v, (int, float)) and abs(float(v)) < 1e-5:
                            add_warn(
                                "MRL3_ZERO_EMISSIVE",
                                rel,
                                f"mat[{mi}] ({sname}) has {k} = 0 (dim/invisible unless dark layer)",
                            )

    # 3. Check .mod3 files
    for rel, data in sorted(files.items()):
        if not rel.lower().endswith(".mod3"):
            continue
        counts["mod3"] += 1
        meta = parse_mod3_meta(data)
        if meta is None:
            add_err("MOD3_HEADER", rel, f"Invalid MOD3 magic or truncated header ({len(data)}B)")
            continue
        if meta["mesh_count"] == 0:
            add_err("MOD3_EMPTY", rel, "MOD3 has 0 meshes (will never draw)")
            continue

        stem = strip_known_ext(rel).lower()
        if resolver.exists(strip_known_ext(rel), ".mrl3") is None:
            add_err("MOD3_MISSING_MRL3", rel, f"MOD3 has no paired .mrl3 ({strip_known_ext(rel)}.mrl3 not found in mod or vanilla)")
        if stem in mrl3_vertex_alpha_stems:
            block_types = {str(bt).lower() for bt in meta["block_types"]}
            if not block_types & _VERTEX_COLOUR_BLOCK_TYPES:
                # The recorded invisible-slash bug is the 28B layout; 24B meshes with the same
                # setting ship in a sword that works in game, so those only warn.
                report = add_err if _UV2_NO_COLOUR_BLOCK_TYPE in block_types else add_warn
                report(
                    "MOD3_UV2_LAYOUT",
                    rel,
                    (
                        "VFX_EmissiveFog_Mt has fVertexAlpha on, but no mesh has vertex colour "
                        f"(blockTypes={meta['block_types']}); vanilla always pairs them. "
                        "If the mesh is invisible in game, add a vertex colour layer or turn fVertexAlpha off"
                    ),
                )

    # 4. Check .uvs files
    sequence_picks = _uvs_sequence_picks(files)
    for rel, data in sorted(files.items()):
        if not rel.lower().endswith(".uvs"):
            continue
        counts["uvs"] += 1
        meta = parse_uvs_meta(data)
        if meta is None:
            add_err("UVS_PARSE", rel, f"Invalid UVS binary ({len(data)}B)")
            continue
        uvs_linked_tex[strip_known_ext(rel).lower()] = meta.get("linked_textures") or []

        bad_types = [t for t in meta["string_types"] if t not in (1, 2, 3, 4, 5)]
        if bad_types:
            add_err(
                "UVS_STRING_TYPE",
                rel,
                f"UVSString.type must be 1..5 (Diffuse=1), found invalid types: {meta['string_types']}",
            )
        elif meta["string_types"] and 1 not in meta["string_types"]:
            add_err(
                "UVS_NO_DIFFUSE_TYPE1",
                rel,
                f"UVS has no Diffuse (type=1) texture string: {meta['string_types']}",
            )

        for gi, (dyn, fcnt) in enumerate(zip(meta["group_dynamics"], meta["frame_counts"])):
            if fcnt == 1 and dyn == 0:
                add_warn(
                    "UVS_DYNAMIC_ZERO",
                    rel,
                    f"UVSGroup[{gi}] is a single frame with dynamic=0 (some vanilla files do this; standard is 4)",
                )
            elif fcnt > 1 and dyn == 0:
                add_err(
                    "UVS_DYNAMIC_ZERO",
                    rel,
                    f"UVSGroup[{gi}] has {fcnt} frames with dynamic=0 (draws solid white square; expected 4)",
                )
            elif fcnt > 1 and dyn != 4:
                add_warn(
                    "UVS_DYNAMIC_NON4",
                    rel,
                    f"UVSGroup[{gi}] animated flipbook ({fcnt} frames) has dynamic={dyn} (standard is 4)",
                )

        # Check linked textures resolve
        u = UVSFile.parse(data)
        # Files outside the mod can also play a replaced vanilla .uvs, so count every group then
        picked = sequence_picks.get(strip_known_ext(rel).lower())
        if cr is not None and (cr / rel).is_file():
            picked = None
        used_strings = {
            int(i)
            for gi, g in enumerate(u.groups)
            if g.frames and (picked is None or gi in picked)
            for i in (g.path_indices or ())
        }
        for si, s in enumerate(u.strings):
            raw_s = _clean_raw_path(s.path)
            if not raw_s:
                continue
            if _has_double_backslash(raw_s):
                add_err("DOUBLE_BACKSLASH", rel, f"UVS string[{si}] contains double backslash: {raw_s!r}")
            if resolver.exists(raw_s, ".tex") is None:
                if si in used_strings:
                    add_err("MISSING_TEX", rel, f"UVS string[{si}] unresolved .tex: {raw_s}")
                else:
                    add_warn("MISSING_TEX", rel, f"UVS string[{si}] unresolved .tex, but no live layer in this mod plays it: {raw_s}")

    # 5. Check .tex headers (dimensions, PoT, mip chains)
    bundled_tex_headers: dict[str, dict[str, Any]] = {}
    for rel, data in sorted(files.items()):
        if not rel.lower().endswith(".tex"):
            continue
        counts["tex"] += 1
        hdr = parse_tex_header(data)
        if hdr is None:
            add_err("TEX_HEADER", rel, f"Invalid TEX magic or truncated header ({len(data)}B)")
            continue
        bundled_tex_headers[rel] = hdr
        is_vat = hdr["format_id"] == 2 or rel.lower().endswith("_vm.tex")
        is_ui = norm_game_rel(rel).lower().startswith("ui/")  # vanilla UI has no mip chains
        if not is_vat:
            if not hdr["is_pot"]:
                add_err("TEX_NON_POT", rel, f"Non-power-of-two VFX texture: {hdr['width']}x{hdr['height']}")
            if not is_ui and hdr["mips"] <= 1 and max(hdr["width"], hdr["height"]) >= 16:
                add_warn(
                    "TEX_SINGLE_MIP",
                    rel,
                    f"1-mip texture ({hdr['width']}x{hdr['height']}) can look blocky/sparkle at distance",
                )
        if hdr["mip0_off"] + hdr["mip0_size"] > len(data):
            add_err(
                "TEX_TRUNCATED",
                rel,
                f"TEX mip0 out of bounds (off={hdr['mip0_off']} + size={hdr['mip0_size']} > {len(data)})",
            )
        if hdr["format_id"] in (30, 31) and hdr["srgb_flag"] == 0:
            add_warn(
                "TEX_SRGB_FLAG_MISMATCH",
                rel,
                f"BC7 texture ({hdr['format_name']}) has u32@0x44 flag=0 (expected 1 for BC7)",
            )
        elif hdr["format_id"] == 26 and hdr["srgb_flag"] != 0:
            add_warn(
                "TEX_SRGB_FLAG_MISMATCH",
                rel,
                f"BC5 normal map has u32@0x44 flag={hdr['srgb_flag']} (expected 0 for linear BC5)",
            )

    # 6. Check .efx files
    for rel, data in sorted(files.items()):
        if not rel.lower().endswith(".efx"):
            continue
        counts["efx"] += 1
        try:
            efx = EFXFile.parse(data)
        except Exception as exc:
            add_err("EFX_PARSE", rel, f"Failed to parse EFX: {exc}")
            continue

        direct_set = set(getattr(efx, "eof_ints", ()) or ())
        lower_name = pathlib.Path(rel).name.lower()
        live = _live_entry_indices(efx)
        looks_always_on = any(h in lower_name for h in _ALWAYS_ON_NAME_HINTS)

        for ei, entry in enumerate(efx.main):
            def add_missing(code: str, msg: str, _live: bool = ei in live) -> None:
                if _live:
                    add_err(code, rel, msg)
                else:
                    add_warn(code, rel, f"{msg} (layer is switched off, so it is never drawn)")

            # Validate TIML integrity when present
            t_bytes = getattr(entry, "timl_bytes", b"") or b""
            t_len = int(getattr(entry, "timl_length", 0))
            if t_len != len(t_bytes):
                add_err(
                    "EFX_TIML_CORRUPT",
                    rel,
                    f"Entry[{ei}] timl_length ({t_len}) != actual timl_bytes length ({len(t_bytes)})",
                )
            elif t_bytes:
                try:
                    if parse_timl(t_bytes) is None:
                        add_err("EFX_TIML_CORRUPT", rel, f"Entry[{ei}] TIML block failed to parse ({len(t_bytes)}B)")
                except Exception as exc:
                    add_err("EFX_TIML_CORRUPT", rel, f"Entry[{ei}] TIML parse error: {exc}")

            blocks = getattr(entry, "attr_blocks", None)
            if not blocks:
                continue

            entry_is_additive = False
            entry_has_mesh = False
            entry_has_material = False
            entry_has_ribbonblade = any(int(b.type_hash) == RIBBONBLADE for b in blocks)
            entry_uvs_paths: list[str] = []
            entry_tex_paths: list[str] = []

            for blk in blocks:
                h = int(blk.type_hash)
                if h == TONEMAPFILTER:
                    add_warn("EFX_TONEMAPFILTER", rel, f"Entry[{ei}] contains TONEMAPFILTER (B&W/screen LUT)")

                try:
                    dec = blk.decode()
                except Exception:
                    dec = None
                if not isinstance(dec, dict):
                    continue

                if h == SHADERSETTINGS:
                    if int(dec.get("blendStateType", 0)) == 2:
                        entry_is_additive = True

                elif h == LIFE:
                    if (
                        int(dec.get("indefiniteLifespan", 0)) == 1
                        and ei in direct_set
                        and not looks_always_on
                        and not entry_has_ribbonblade
                    ):
                        add_warn(
                            "EFX_INDEFINITE_LIFE",
                            rel,
                            f"Direct-trigger Entry[{ei}] has indefiniteLifespan=1 in non-always-on file",
                        )

                elif h == RIBBONBLADE:
                    w = float(dec.get("width", 0.0) or 0.0)
                    head = dec.get("head")
                    hsize = float(head.get("size", 1.0)) if isinstance(head, dict) else 1.0
                    eff_w = abs(w * hsize)
                    if eff_w > 200.0:
                        add_warn(
                            "RIBBONBLADE_BLOWOUT",
                            rel,
                            f"Entry[{ei}] RIBBONBLADE width({w:.1f}) * head.size({hsize:.2f}) = {eff_w:.1f} cm > 200 cm",
                        )
                    raw_p = _clean_raw_path(dec.get("path") or dec.get("flowmapPath") or "")
                    if raw_p:
                        if _has_double_backslash(raw_p):
                            add_err("DOUBLE_BACKSLASH", rel, f"Entry[{ei}] RIBBONBLADE flowmap double backslash: {raw_p!r}")
                        if resolver.exists(raw_p, ".tex") is None:
                            add_missing("MISSING_TEX", f"Entry[{ei}] RIBBONBLADE unresolved flowmap .tex: {raw_p}")
                        else:
                            entry_tex_paths.append(strip_known_ext(norm_game_rel(raw_p)).lower())

                elif h == UVSEQUENCE:
                    raw_p = _clean_raw_path(dec.get("path") or dec.get("uvsPath") or "")
                    if raw_p:
                        if _has_double_backslash(raw_p):
                            add_err("DOUBLE_BACKSLASH", rel, f"Entry[{ei}] UVSEQUENCE double backslash: {raw_p!r}")
                        origin, udata = resolver.resolve(raw_p, ".uvs")
                        if origin is None:
                            add_missing("MISSING_UVS", f"Entry[{ei}] unresolved .uvs: {raw_p}")
                        else:
                            entry_uvs_paths.append(strip_known_ext(norm_game_rel(raw_p)).lower())
                            if origin in ("vanilla", "mod") and udata:
                                um = parse_uvs_meta(udata)
                                if um:
                                    uvs_linked_tex[strip_known_ext(norm_game_rel(raw_p)).lower()] = (
                                        um.get("linked_textures") or []
                                    )

                elif h in (MESH, EMITTERSHAPEMESH):
                    if h == MESH:
                        entry_has_mesh = True
                    # MESH and EMITTERSHAPEMESH store the .mod3 path in 'path1' (path2 is optional .pl)
                    for key in ("path1", "mod3Path", "modPath", "modelPath", "path"):
                        raw_p = _clean_raw_path(dec.get(key) or "")
                        if raw_p:
                            if _has_double_backslash(raw_p):
                                add_err("DOUBLE_BACKSLASH", rel, f"Entry[{ei}] MESH double backslash: {raw_p!r}")
                            if resolver.exists(raw_p, ".mod3") is None:
                                msg = f"Entry[{ei}] unresolved .mod3: {raw_p}"
                                if ei in live and resolver.in_vanilla_folder(raw_p):
                                    add_warn(
                                        "MISSING_MOD3",
                                        rel,
                                        f"{msg} (draws nothing: fine if hidden on purpose, else fix the path)",
                                    )
                                else:
                                    add_missing("MISSING_MOD3", msg)
                            break

                elif h == MATERIAL:
                    entry_has_material = True
                    for b in dec.get("blocks") or ():
                        for st in b.get("sets") or ():
                            if int(st.get("type", 0)) == 128:
                                raw_p = _clean_raw_path(st.get("path") or "")
                                if raw_p:
                                    if _has_double_backslash(raw_p):
                                        add_err("DOUBLE_BACKSLASH", rel, f"Entry[{ei}] MATERIAL double backslash: {raw_p!r}")
                                    if resolver.exists(raw_p, ".tex") is None:
                                        add_missing("MISSING_TEX", f"Entry[{ei}] MATERIAL unresolved .tex: {raw_p}")
                                    else:
                                        entry_tex_paths.append(strip_known_ext(norm_game_rel(raw_p)).lower())

                elif h == TURBULENCE:
                    raw_p = _clean_raw_path(dec.get("path") or "")
                    if raw_p:
                        if _has_double_backslash(raw_p):
                            add_err("DOUBLE_BACKSLASH", rel, f"Entry[{ei}] TURBULENCE double backslash: {raw_p!r}")
                        if resolver.exists(raw_p, ".tfa") is None:
                            add_missing("MISSING_TFA", f"Entry[{ei}] TURBULENCE unresolved .tfa: {raw_p}")

                elif h in (
                    BILLBOARD2D, BILLBOARD3D, PLANE, RIBBON,
                    STRAINRIBBON, LIGHTNING, TUBELIGHT, RGBWATER, TONEMAPFILTER,
                ):
                    for key in ("path", "flowmapPath", "albedoPath", "cubemapPath", "lutPath"):
                        raw_p = _clean_raw_path(dec.get(key) or "")
                        if raw_p:
                            if _has_double_backslash(raw_p):
                                add_err("DOUBLE_BACKSLASH", rel, f"Entry[{ei}] {key} double backslash: {raw_p!r}")
                            if resolver.exists(raw_p, ".tex") is None:
                                add_missing("MISSING_TEX", f"Entry[{ei}] {key} unresolved .tex: {raw_p}")
                            else:
                                entry_tex_paths.append(strip_known_ext(norm_game_rel(raw_p)).lower())
                            break

            if entry_has_mesh and entry_has_material:
                add_warn(
                    "MESH_MATERIAL_OVERRIDE",
                    rel,
                    f"Entry[{ei}] has both MESH and MATERIAL blocks (MATERIAL overrides the mesh's own .mrl3 textures)",
                )

            if entry_is_additive:
                ref_label = f"{rel}#entry[{ei}]"
                for ukey in entry_uvs_paths:
                    for lt in uvs_linked_tex.get(ukey, ()):
                        tk = strip_known_ext(norm_game_rel(lt)).lower()
                        additive_tex_refs.setdefault(tk, []).append(ref_label)
                for tk in entry_tex_paths:
                    additive_tex_refs.setdefault(tk, []).append(ref_label)

    # 7. Check .epv3 files + custom weapon table .epvsp pairing
    for rel, data in sorted(files.items()):
        if not rel.lower().endswith(".epv3"):
            continue
        counts["epv3"] += 1
        try:
            epv = EPVFile.parse(data)
        except Exception as exc:
            add_err("EPV3_PARSE", rel, f"Failed to parse EPV3: {exc}")
            continue

        for g in epv.groups:
            seen_rids: set[int] = set()
            for r in g.records:
                rid_i = int(r.recordID)
                if rid_i in seen_rids:
                    add_warn(
                        "EPV3_DUPLICATE_RECORD_ID",
                        rel,
                        f"Group {g.groupID} has duplicate recordID {rid_i}",
                    )
                seen_rids.add(rid_i)
                paths = getattr(r, "packed_path", None)
                if paths is None:
                    paths = getattr(r, "packed_paths", ()) or ()
                elif isinstance(paths, (str, bytes)):
                    paths = (paths,)
                for raw_p in paths:
                    raw_s = _clean_raw_path(raw_p)
                    if not raw_s:
                        continue
                    if _has_double_backslash(raw_s):
                        add_err("DOUBLE_BACKSLASH", rel, f"EPV record {r.recordID} double backslash: {raw_s!r}")
                    if resolver.exists(raw_s, ".efx") is None:
                        add_err("MISSING_EFX", rel, f"EPV record {r.recordID} unresolved .efx: {raw_s}")

        m = _CUSTOM_WP_EPV_RE.match(rel)
        if m:
            wp_dir, stem = m.group(1), m.group(2)
            epvsp_rel = f"{wp_dir}/sound/{stem}.epvsp"
            if resolver.exists(epvsp_rel, ".epvsp") is None:
                add_err(
                    "MISSING_EPVSP",
                    rel,
                    f"Custom weapon EPV3 table requires matching sound table: {epvsp_rel}",
                )

    # 8. Check additive premultiply on bundled .tex used by blendStateType==2 entries
    if check_additive_premul and additive_tex_refs:
        import tempfile

        tex_to_check: list[tuple[str, pathlib.Path, dict[str, Any]]] = []
        rel_by_key: dict[str, str] = {}
        tmp_dir = pathlib.Path(tempfile.mkdtemp(prefix="mhw_efx_val_"))
        try:
            idx = 0
            for rel, hdr in bundled_tex_headers.items():
                tk = strip_known_ext(rel).lower()
                if tk in additive_tex_refs:
                    idx += 1
                    key = f"v{idx:04d}"
                    tmp_tex = tmp_dir / f"{key}.tex"
                    tmp_tex.write_bytes(files[rel])
                    tex_to_check.append((key, tmp_tex, hdr))
                    rel_by_key[key] = rel
            if tex_to_check:
                decoded = batch_decode_tex_files(tex_to_check)
                for key, stats in decoded.items():
                    if int(stats.get("zero_alpha_max_rgb", 0)) > 16:
                        rel = rel_by_key[key]
                        users = ", ".join(additive_tex_refs[strip_known_ext(rel).lower()][:3])
                        add_warn(
                            "ADDITIVE_NON_PREMUL",
                            rel,
                            (
                                f"Additive texture has bright RGB (max={stats['zero_alpha_max_rgb']}) where alpha==0 "
                                f"(can glow as a pale rectangle; many vanilla textures do this; used by {users})"
                            ),
                        )
        finally:
            import shutil
            shutil.rmtree(tmp_dir, ignore_errors=True)

    status = "PASS" if len(errors) == 0 else "FAIL"
    return {
        "status": status,
        "strict": strict,
        "target": str(tp),
        "mode": mode,
        "chunk_root": str(cr) if cr else None,
        "error_count": len(errors),
        "warning_count": len(warnings),
        "checked": counts,
        "errors": errors,
        "warnings": warnings,
    }
