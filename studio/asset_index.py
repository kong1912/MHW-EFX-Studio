"""SQLite Asset Indexer, Thumbnailer, On-Demand Previews, and Contact Sheets.

Pure Python (zero bpy dependency). Works both from the CLI and inside Blender.
"""

from __future__ import annotations

import concurrent.futures
import json
import math
import os
import pathlib
import sqlite3
import struct
import time
from typing import Any

from .parsers import (
    parse_efx_file_worker,
    parse_efx_meta,
    parse_epv_meta,
    parse_mod3_meta,
    parse_mrl3_meta,
    parse_uvs_meta,
)
from .paths import (
    default_chunk_root,
    index_db_path,
    norm_game_rel,
    strip_known_ext,
    thumbs_dir,
)
from .tex_decode import (
    THUMB_SIZE,
    batch_decode_tex_files,
    decode_raster_image,
    make_uvs_thumbnail,
    parse_tex_header,
    thumb_cache_key,
)

VFX_EXT_TO_KIND = {
    ".tex": "tex",
    ".uvs": "uvs",
    ".mod3": "mod3",
    ".mrl3": "mrl3",
    ".efx": "efx",
    ".epv3": "epv3",
}
IMG_EXTS = {".png", ".jpg", ".jpeg", ".tga"}

SCHEMA_SQL = """
PRAGMA journal_mode=WAL;
PRAGMA synchronous=NORMAL;

CREATE TABLE IF NOT EXISTS sources (
    name TEXT PRIMARY KEY,
    root_path TEXT NOT NULL,
    tag TEXT NOT NULL DEFAULT 'custom',
    mode TEXT NOT NULL DEFAULT 'folder',
    include_images INTEGER NOT NULL DEFAULT 0,
    added_at REAL NOT NULL,
    last_indexed REAL NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS assets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL,
    tag TEXT NOT NULL,
    kind TEXT NOT NULL,
    rel_path TEXT NOT NULL,
    game_path TEXT NOT NULL,
    abs_path TEXT NOT NULL,
    name TEXT NOT NULL,
    file_size INTEGER NOT NULL,
    mtime_ns INTEGER NOT NULL,
    width INTEGER DEFAULT 0,
    height INTEGER DEFAULT 0,
    mips INTEGER DEFAULT 0,
    format_name TEXT DEFAULT '',
    alpha_cov REAL DEFAULT -1,
    mean_sat REAL DEFAULT -1,
    is_white_mask INTEGER DEFAULT 0,
    zero_alpha_max_rgb INTEGER DEFAULT 0,
    has_uv2_bytecolor INTEGER DEFAULT 0,
    uses_emissive_fog INTEGER DEFAULT 0,
    has_zero_emissive INTEGER DEFAULT 0,
    uvs_valid_flags INTEGER DEFAULT 0,
    has_tonemapfilter INTEGER DEFAULT 0,
    entry_count INTEGER DEFAULT 0,
    thumb_path TEXT DEFAULT '',
    summary TEXT DEFAULT '',
    meta_json TEXT NOT NULL DEFAULT '{}',
    UNIQUE(source, rel_path)
);

CREATE INDEX IF NOT EXISTS idx_assets_kind ON assets(kind);
CREATE INDEX IF NOT EXISTS idx_assets_source ON assets(source);
CREATE INDEX IF NOT EXISTS idx_assets_tag ON assets(tag);
CREATE INDEX IF NOT EXISTS idx_assets_game_path ON assets(game_path);
CREATE INDEX IF NOT EXISTS idx_assets_white ON assets(is_white_mask);
CREATE INDEX IF NOT EXISTS idx_assets_uv2 ON assets(has_uv2_bytecolor);
"""


def connect_db(db_path: pathlib.Path | None = None) -> sqlite3.Connection:
    p = pathlib.Path(db_path) if db_path else index_db_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(p))
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA_SQL)
    return conn


def ensure_default_sources(conn: sqlite3.Connection) -> None:
    row = conn.execute("SELECT COUNT(*) AS c FROM sources").fetchone()
    if row["c"] == 0:
        chunk = default_chunk_root()
        if chunk is not None:
            conn.execute(
                """
                INSERT OR IGNORE INTO sources(name, root_path, tag, mode, include_images, added_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                ("vanilla", str(chunk), "vanilla", "chunk_vfx", 0, time.time()),
            )
            conn.commit()


def add_source(
    name: str,
    root_path: str | pathlib.Path,
    tag: str = "custom",
    mode: str = "folder",
    include_images: bool = True,
    db_path: pathlib.Path | None = None,
) -> dict[str, Any]:
    rp = pathlib.Path(root_path).resolve()
    if not rp.is_dir():
        raise FileNotFoundError(f"Source directory not found: {rp}")
    conn = connect_db(db_path)
    try:
        ensure_default_sources(conn)
        conn.execute(
            """
            INSERT INTO sources(name, root_path, tag, mode, include_images, added_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(name) DO UPDATE SET
                root_path=excluded.root_path,
                tag=excluded.tag,
                mode=excluded.mode,
                include_images=excluded.include_images
            """,
            (name, str(rp), tag, mode, 1 if include_images else 0, time.time()),
        )
        conn.commit()
        return {
            "name": name,
            "root_path": str(rp),
            "tag": tag,
            "mode": mode,
            "include_images": bool(include_images),
        }
    finally:
        conn.close()


def remove_source(name: str, db_path: pathlib.Path | None = None) -> dict[str, Any]:
    conn = connect_db(db_path)
    try:
        c1 = conn.execute("DELETE FROM assets WHERE source = ?", (name,)).rowcount
        c2 = conn.execute("DELETE FROM sources WHERE name = ?", (name,)).rowcount
        conn.commit()
        return {"removed_source": bool(c2), "removed_assets": c1}
    finally:
        conn.close()


def list_sources(db_path: pathlib.Path | None = None) -> list[dict[str, Any]]:
    conn = connect_db(db_path)
    try:
        ensure_default_sources(conn)
        rows = conn.execute(
            """
            SELECT s.*, COALESCE(a.cnt, 0) AS asset_count
            FROM sources s
            LEFT JOIN (SELECT source, COUNT(*) AS cnt FROM assets GROUP BY source) a
              ON a.source = s.name
            ORDER BY CASE WHEN s.tag = 'vanilla' THEN 0 ELSE 1 END, s.name
            """
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def _collect_source_files(
    root: pathlib.Path, mode: str, include_images: bool
) -> list[tuple[str, pathlib.Path, str]]:
    """Return list of (kind, abs_path, rel_path)."""
    found: list[tuple[str, pathlib.Path, str]] = []
    if not root.is_dir():
        return found

    if mode == "chunk_vfx":
        vfx_dir = root / "vfx"
        if vfx_dir.is_dir():
            for dirpath, _dirs, files in os.walk(vfx_dir):
                dp = pathlib.Path(dirpath)
                for fn in files:
                    ext = os.path.splitext(fn)[1].lower()
                    kind = VFX_EXT_TO_KIND.get(ext)
                    if kind:
                        fp = dp / fn
                        rel = norm_game_rel(fp.relative_to(root).as_posix())
                        found.append((kind, fp, rel))
        for sub in ("wp", "pl", "common"):
            sdir = root / sub
            if not sdir.is_dir():
                continue
            for dirpath, _dirs, files in os.walk(sdir):
                dp = pathlib.Path(dirpath)
                for fn in files:
                    if fn.lower().endswith(".epv3"):
                        fp = dp / fn
                        rel = norm_game_rel(fp.relative_to(root).as_posix())
                        found.append(("epv3", fp, rel))
    else:
        for dirpath, dirs, files in os.walk(root):
            # Skip hidden/cache folders
            dirs[:] = [d for d in dirs if not d.startswith(".") and d != "__pycache__"]
            dp = pathlib.Path(dirpath)
            for fn in files:
                ext = os.path.splitext(fn)[1].lower()
                kind = VFX_EXT_TO_KIND.get(ext)
                if not kind and include_images and ext in IMG_EXTS:
                    kind = "img"
                if kind:
                    fp = dp / fn
                    rel = norm_game_rel(fp.relative_to(root).as_posix())
                    found.append((kind, fp, rel))
    return found


_SHORT_FMT = {
    "BC7_UNORM_SRGB": "BC7s",
    "BC7_UNORM": "BC7",
    "BC1_UNORM_SRGB": "BC1s",
    "BC1_UNORM": "BC1",
    "BC4_UNORM": "BC4",
    "BC4_SNORM": "BC4s",
    "BC5_UNORM": "BC5",
    "BC6H_UF16": "BC6H",
    "R8G8B8A8_UNORM_SRGB": "RGBA8s",
    "R8G8B8A8_UNORM": "RGBA8",
    "R16G16B16A16_FLOAT": "F16",
}


def _build_summary(kind: str, row_data: dict[str, Any], meta: dict[str, Any]) -> str:
    if kind in ("tex", "img"):
        w, h = row_data["width"], row_data["height"]
        dim = f"{w}" if w == h else f"{w}x{h}"
        fn = _SHORT_FMT.get(row_data["format_name"], row_data["format_name"])
        parts = [dim, fn]
        if kind == "tex":
            parts.append(f"{row_data['mips']}m")
        if row_data["alpha_cov"] >= 0:
            parts.append(f"a{row_data['alpha_cov']:.0f}%")
        if row_data["is_white_mask"]:
            parts.append("W")
        if row_data["zero_alpha_max_rgb"] > 16:
            parts.append("!PM")
        return " ".join(parts)
    if kind == "uvs":
        flag_str = "OK" if row_data["uvs_valid_flags"] else "CHK_FLAGS"
        return f"{meta.get('group_count', 0)}g/{meta.get('total_frames', 0)}f {flag_str}"
    if kind == "mod3":
        uv2 = " 32B-UV2+VC" if row_data["has_uv2_bytecolor"] else f" stride={meta.get('strides', [])}"
        return f"{meta.get('mesh_count', 0)}m {meta.get('total_verts', 0)}v{uv2}"
    if kind == "mrl3":
        sh = ",".join((meta.get("shader_names") or [])[:2])
        em = " ZERO_EMI" if row_data["has_zero_emissive"] else ""
        return f"{meta.get('material_count', 0)}mat {sh}{em}".strip()
    if kind == "efx":
        tags = []
        if meta.get("has_mesh"):
            tags.append("MESH")
        if meta.get("has_ribbon"):
            tags.append("RIBBON")
        if meta.get("timl_entries", 0) > 0:
            tags.append(f"TIML:{meta['timl_entries']}")
        if meta.get("has_tonemapfilter"):
            tags.append("TONEMAP")
        return f"{meta.get('entry_count', 0)}e/{meta.get('direct_count', 0)}d " + " ".join(tags)
    if kind == "epv3":
        return f"{meta.get('group_count', 0)}g {meta.get('record_count', 0)}rec {len(meta.get('ref_efx', []))}efx"
    return ""


def index_sources(
    source_names: list[str] | None = None,
    force: bool = False,
    skip_thumbs: bool = False,
    workers: int | None = None,
    db_path: pathlib.Path | None = None,
) -> dict[str, Any]:
    """Scan registered sources into SQLite with incremental mtime/size skip and eager .tex/.uvs thumbs."""
    t0 = time.time()
    conn = connect_db(db_path)
    try:
        ensure_default_sources(conn)
        if source_names:
            placeholders = ",".join("?" for _ in source_names)
            src_rows = conn.execute(
                f"SELECT * FROM sources WHERE name IN ({placeholders})", source_names
            ).fetchall()
        else:
            src_rows = conn.execute("SELECT * FROM sources ORDER BY name").fetchall()

        report: dict[str, Any] = {"sources": {}, "elapsed_sec": 0.0}
        max_workers = workers if workers is not None else max(1, min(8, (os.cpu_count() or 4)))

        for src in src_rows:
            sname = src["name"]
            stag = src["tag"]
            sroot = pathlib.Path(src["root_path"])
            smode = src["mode"]
            inc_img = bool(src["include_images"])

            existing: dict[str, tuple[int, int, str]] = {}
            if not force:
                for r in conn.execute(
                    "SELECT rel_path, file_size, mtime_ns, thumb_path FROM assets WHERE source = ?",
                    (sname,),
                ):
                    existing[r["rel_path"]] = (r["file_size"], r["mtime_ns"], r["thumb_path"] or "")

            files = _collect_source_files(sroot, smode, inc_img)
            seen_rels: set[str] = set()
            changed: list[tuple[str, pathlib.Path, str, int, int]] = []
            skipped = 0

            for kind, fp, rel in files:
                seen_rels.add(rel)
                try:
                    st = fp.stat()
                except OSError:
                    continue
                prev = existing.get(rel)
                if prev is not None and prev[0] == st.st_size and prev[1] == st.st_mtime_ns:
                    if kind not in ("tex", "img", "uvs") or skip_thumbs or (prev[2] and pathlib.Path(prev[2]).is_file()):
                        skipped += 1
                        continue
                changed.append((kind, fp, rel, st.st_size, st.st_mtime_ns))

            # Prune deleted files
            removed = 0
            if existing:
                stale = [r for r in existing if r not in seen_rels]
                for i in range(0, len(stale), 500):
                    chunk = stale[i : i + 500]
                    ph = ",".join("?" for _ in chunk)
                    conn.execute(f"DELETE FROM assets WHERE source = ? AND rel_path IN ({ph})", [sname, *chunk])
                    removed += len(chunk)

            # Group changed files by kind for batching
            tex_items: list[tuple[str, pathlib.Path, dict[str, Any]]] = []
            tex_meta_by_rel: dict[str, tuple[str, pathlib.Path, int, int, dict[str, Any]]] = {}
            uvs_pending: list[tuple[pathlib.Path, str, int, int, dict[str, Any]]] = []
            efx_pending: list[tuple[pathlib.Path, str, int, int]] = []
            rows_to_upsert: list[tuple] = []

            def _make_row(
                kind: str,
                fp: pathlib.Path,
                rel: str,
                fsize: int,
                mtime_ns: int,
                meta: dict[str, Any],
                thumb: str = "",
                width: int = 0,
                height: int = 0,
                mips: int = 0,
                format_name: str = "",
                alpha_cov: float = -1.0,
                mean_sat: float = -1.0,
                is_white_mask: int = 0,
                zero_alpha_max_rgb: int = 0,
                has_uv2_bytecolor: int = 0,
                uses_emissive_fog: int = 0,
                has_zero_emissive: int = 0,
                uvs_valid_flags: int = 0,
                has_tonemapfilter: int = 0,
                entry_count: int = 0,
            ) -> tuple:
                rd = {
                    "width": width,
                    "height": height,
                    "mips": mips,
                    "format_name": format_name,
                    "alpha_cov": alpha_cov,
                    "is_white_mask": is_white_mask,
                    "zero_alpha_max_rgb": zero_alpha_max_rgb,
                    "has_uv2_bytecolor": has_uv2_bytecolor,
                    "has_zero_emissive": has_zero_emissive,
                    "uvs_valid_flags": uvs_valid_flags,
                }
                summary = _build_summary(kind, rd, meta)
                # Strip bulky sample_rects from stored meta_json after thumb is built
                store_meta = {k: v for k, v in meta.items() if k != "sample_rects"}
                return (
                    sname,
                    stag,
                    kind,
                    rel,
                    strip_known_ext(rel),
                    str(fp),
                    fp.name,
                    fsize,
                    mtime_ns,
                    width,
                    height,
                    mips,
                    format_name,
                    alpha_cov,
                    mean_sat,
                    is_white_mask,
                    zero_alpha_max_rgb,
                    has_uv2_bytecolor,
                    uses_emissive_fog,
                    has_zero_emissive,
                    uvs_valid_flags,
                    has_tonemapfilter,
                    entry_count,
                    thumb,
                    summary,
                    json.dumps(store_meta, ensure_ascii=False),
                )

            for kind, fp, rel, fsize, mtime_ns in changed:
                if kind == "tex":
                    try:
                        hdr = parse_tex_header(fp.read_bytes())
                    except Exception:
                        hdr = None
                    if not hdr:
                        continue
                    key = thumb_cache_key(sname, rel, mtime_ns, fsize)
                    tex_meta_by_rel[rel] = (key, fp, fsize, mtime_ns, hdr)
                    if not skip_thumbs:
                        tex_items.append((key, fp, hdr))
                elif kind == "img":
                    key = thumb_cache_key(sname, rel, mtime_ns, fsize)
                    info = decode_raster_image(key, fp) if not skip_thumbs else None
                    if info:
                        rows_to_upsert.append(
                            _make_row(
                                "img", fp, rel, fsize, mtime_ns, info,
                                thumb=info.get("thumb_path", ""),
                                width=info["width"], height=info["height"], mips=1,
                                format_name=info["format_name"],
                                alpha_cov=info["alpha_cov"], mean_sat=info["mean_sat"],
                                is_white_mask=1 if info["is_white_mask"] else 0,
                                zero_alpha_max_rgb=info["zero_alpha_max_rgb"],
                            )
                        )
                    else:
                        rows_to_upsert.append(_make_row("img", fp, rel, fsize, mtime_ns, {}))
                elif kind == "uvs":
                    try:
                        meta = parse_uvs_meta(fp.read_bytes())
                    except Exception:
                        meta = None
                    if meta:
                        uvs_pending.append((fp, rel, fsize, mtime_ns, meta))
                elif kind == "mod3":
                    try:
                        meta = parse_mod3_meta(fp.read_bytes())
                    except Exception:
                        meta = None
                    if meta:
                        rows_to_upsert.append(
                            _make_row(
                                "mod3", fp, rel, fsize, mtime_ns, meta,
                                has_uv2_bytecolor=1 if meta["has_uv2_bytecolor"] else 0,
                                entry_count=meta["mesh_count"],
                            )
                        )
                elif kind == "mrl3":
                    try:
                        meta = parse_mrl3_meta(fp.read_bytes())
                    except Exception:
                        meta = None
                    if meta:
                        rows_to_upsert.append(
                            _make_row(
                                "mrl3", fp, rel, fsize, mtime_ns, meta,
                                uses_emissive_fog=1 if meta["uses_emissive_fog"] else 0,
                                has_zero_emissive=1 if meta["has_zero_emissive"] else 0,
                                entry_count=meta["material_count"],
                            )
                        )
                elif kind == "epv3":
                    try:
                        meta = parse_epv_meta(fp.read_bytes())
                    except Exception:
                        meta = None
                    if meta:
                        rows_to_upsert.append(
                            _make_row(
                                "epv3", fp, rel, fsize, mtime_ns, meta,
                                entry_count=meta["record_count"],
                            )
                        )
                elif kind == "efx":
                    efx_pending.append((fp, rel, fsize, mtime_ns))

            # Batch-decode all .tex files via TexConv.exe
            tex_decoded = batch_decode_tex_files(tex_items) if tex_items else {}
            tex_thumb_lookup: dict[str, str] = {}
            for r in conn.execute(
                "SELECT game_path, thumb_path FROM assets WHERE kind = 'tex' AND thumb_path != ''"
            ):
                tex_thumb_lookup[r["game_path"].lower()] = r["thumb_path"]

            for rel, (key, fp, fsize, mtime_ns, hdr) in tex_meta_by_rel.items():
                dec = tex_decoded.get(key) or {}
                meta = dict(hdr)
                meta.update({k: v for k, v in dec.items() if k != "thumb_path"})
                thumb = dec.get("thumb_path", "")
                if thumb:
                    tex_thumb_lookup[strip_known_ext(rel).lower()] = thumb
                rows_to_upsert.append(
                    _make_row(
                        "tex", fp, rel, fsize, mtime_ns, meta,
                        thumb=thumb,
                        width=hdr["width"], height=hdr["height"], mips=hdr["mips"],
                        format_name=hdr["format_name"],
                        alpha_cov=float(dec.get("alpha_cov", -1.0)),
                        mean_sat=float(dec.get("mean_sat", -1.0)),
                        is_white_mask=1 if dec.get("is_white_mask") else 0,
                        zero_alpha_max_rgb=int(dec.get("zero_alpha_max_rgb", 0)),
                    )
                )

            # Build .uvs thumbnails linked over their .tex thumbnails
            for fp, rel, fsize, mtime_ns, meta in uvs_pending:
                thumb = ""
                if not skip_thumbs:
                    key = thumb_cache_key(sname, rel, mtime_ns, fsize)
                    base_thumb = None
                    for lt in meta.get("linked_textures") or ():
                        cand = tex_thumb_lookup.get(strip_known_ext(lt).lower())
                        if cand:
                            base_thumb = cand
                            break
                    thumb = make_uvs_thumbnail(key, meta, base_thumb) or ""
                valid_flags = 1 if meta.get("valid_flags", meta["all_type_1"] and meta["all_dyn_4"]) else 0
                rows_to_upsert.append(
                    _make_row(
                        "uvs", fp, rel, fsize, mtime_ns, meta,
                        thumb=thumb,
                        uvs_valid_flags=valid_flags,
                        entry_count=meta["total_frames"],
                    )
                )

            # Parse .efx files in parallel when there are many
            efx_errors: list[str] = []
            if efx_pending:
                if len(efx_pending) >= 120 and max_workers > 1:
                    path_list = [str(x[0]) for x in efx_pending]
                    by_path: dict[str, dict[str, Any] | None] = {}
                    with concurrent.futures.ProcessPoolExecutor(max_workers=max_workers) as pool:
                        for pstr, meta, err in pool.map(parse_efx_file_worker, path_list, chunksize=64):
                            by_path[pstr] = meta
                            if err and len(efx_errors) < 5:
                                efx_errors.append(f"{os.path.basename(pstr)}: {err}")
                    for fp, rel, fsize, mtime_ns in efx_pending:
                        meta = by_path.get(str(fp))
                        if meta:
                            rows_to_upsert.append(
                                _make_row(
                                    "efx", fp, rel, fsize, mtime_ns, meta,
                                    has_tonemapfilter=1 if meta["has_tonemapfilter"] else 0,
                                    entry_count=meta["entry_count"],
                                )
                            )
                else:
                    for fp, rel, fsize, mtime_ns in efx_pending:
                        try:
                            meta = parse_efx_meta(fp.read_bytes())
                        except Exception as exc:
                            meta = None
                            if len(efx_errors) < 5:
                                efx_errors.append(f"{fp.name}: {type(exc).__name__}: {exc}")
                        if meta:
                            rows_to_upsert.append(
                                _make_row(
                                    "efx", fp, rel, fsize, mtime_ns, meta,
                                    has_tonemapfilter=1 if meta["has_tonemapfilter"] else 0,
                                    entry_count=meta["entry_count"],
                                )
                            )

            if rows_to_upsert:
                conn.executemany(
                    """
                    INSERT INTO assets (
                        source, tag, kind, rel_path, game_path, abs_path, name,
                        file_size, mtime_ns, width, height, mips, format_name,
                        alpha_cov, mean_sat, is_white_mask, zero_alpha_max_rgb,
                        has_uv2_bytecolor, uses_emissive_fog, has_zero_emissive,
                        uvs_valid_flags, has_tonemapfilter, entry_count,
                        thumb_path, summary, meta_json
                    ) VALUES (
                        ?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?
                    )
                    ON CONFLICT(source, rel_path) DO UPDATE SET
                        tag=excluded.tag,
                        kind=excluded.kind,
                        game_path=excluded.game_path,
                        abs_path=excluded.abs_path,
                        name=excluded.name,
                        file_size=excluded.file_size,
                        mtime_ns=excluded.mtime_ns,
                        width=excluded.width,
                        height=excluded.height,
                        mips=excluded.mips,
                        format_name=excluded.format_name,
                        alpha_cov=excluded.alpha_cov,
                        mean_sat=excluded.mean_sat,
                        is_white_mask=excluded.is_white_mask,
                        zero_alpha_max_rgb=excluded.zero_alpha_max_rgb,
                        has_uv2_bytecolor=excluded.has_uv2_bytecolor,
                        uses_emissive_fog=excluded.uses_emissive_fog,
                        has_zero_emissive=excluded.has_zero_emissive,
                        uvs_valid_flags=excluded.uvs_valid_flags,
                        has_tonemapfilter=excluded.has_tonemapfilter,
                        entry_count=excluded.entry_count,
                        thumb_path=CASE WHEN excluded.thumb_path != '' THEN excluded.thumb_path ELSE assets.thumb_path END,
                        summary=excluded.summary,
                        meta_json=excluded.meta_json
                    """,
                    rows_to_upsert,
                )

            conn.execute("UPDATE sources SET last_indexed = ? WHERE name = ?", (time.time(), sname))
            conn.commit()
            report["sources"][sname] = {
                "tag": stag,
                "total_found": len(files),
                "indexed": len(rows_to_upsert),
                "skipped_unchanged": skipped,
                "removed": removed,
                "tex_thumbnails_built": len(tex_decoded),
                "efx_parse_errors": efx_errors,
            }

        report["elapsed_sec"] = round(time.time() - t0, 2)
        report["stats"] = get_stats(db_path=db_path)
        return report
    finally:
        conn.close()


def get_stats(db_path: pathlib.Path | None = None) -> dict[str, Any]:
    conn = connect_db(db_path)
    try:
        ensure_default_sources(conn)
        by_kind = {
            r["kind"]: {"count": r["c"], "with_thumb": r["t"]}
            for r in conn.execute(
                "SELECT kind, COUNT(*) AS c, SUM(CASE WHEN thumb_path != '' THEN 1 ELSE 0 END) AS t FROM assets GROUP BY kind"
            )
        }
        by_source = {
            r["source"]: {"tag": r["tag"], "count": r["c"]}
            for r in conn.execute("SELECT source, tag, COUNT(*) AS c FROM assets GROUP BY source, tag")
        }
        total = sum(v["count"] for v in by_kind.values())
        return {"total_assets": total, "by_kind": by_kind, "by_source": by_source}
    finally:
        conn.close()


def search_assets(
    kind: str | None = None,
    source: str | None = None,
    tag: str | None = None,
    query: str | None = None,
    min_alpha: float | None = None,
    max_alpha: float | None = None,
    white_mask: bool | None = None,
    uv2_only: bool = False,
    shader: str | None = None,
    has_attr: str | None = None,
    limit: int = 50,
    offset: int = 0,
    db_path: pathlib.Path | None = None,
) -> dict[str, Any]:
    conn = connect_db(db_path)
    try:
        ensure_default_sources(conn)
        where = ["1=1"]
        params: list[Any] = []
        if kind:
            where.append("kind = ?")
            params.append(kind.lower())
        if source:
            where.append("source = ?")
            params.append(source)
        if tag:
            where.append("tag = ?")
            params.append(tag)
        if min_alpha is not None:
            where.append("alpha_cov >= ?")
            params.append(float(min_alpha))
        if max_alpha is not None:
            where.append("alpha_cov >= 0 AND alpha_cov <= ?")
            params.append(float(max_alpha))
        if white_mask is True:
            where.append("is_white_mask = 1")
        elif white_mask is False:
            where.append("is_white_mask = 0")
        if uv2_only:
            where.append("has_uv2_bytecolor = 1")
        if shader:
            where.append("meta_json LIKE ?")
            params.append(f"%{shader}%")
        if has_attr:
            where.append("meta_json LIKE ?")
            params.append(f'%"{has_attr.upper()}"%')
        if query:
            for tok in query.strip().split():
                where.append("(rel_path LIKE ? OR name LIKE ? OR summary LIKE ? OR meta_json LIKE ?)")
                pat = f"%{tok}%"
                params.extend([pat, pat, pat, pat])

        where_sql = " AND ".join(where)
        total = conn.execute(f"SELECT COUNT(*) AS c FROM assets WHERE {where_sql}", params).fetchone()["c"]
        rows = conn.execute(
            f"""
            SELECT * FROM assets
            WHERE {where_sql}
            ORDER BY CASE WHEN tag='vanilla' THEN 0 ELSE 1 END, kind, rel_path
            LIMIT ? OFFSET ?
            """,
            [*params, int(limit), int(offset)],
        ).fetchall()

        items = []
        for r in rows:
            d = dict(r)
            try:
                d["meta"] = json.loads(d.pop("meta_json", "{}"))
            except Exception:
                d["meta"] = {}
            items.append(d)
        return {"total": int(total), "count": len(items), "offset": int(offset), "items": items}
    finally:
        conn.close()


def render_mod3_preview_thumb(mod3_path: pathlib.Path, out_path: pathlib.Path, size: int = THUMB_SIZE) -> str | None:
    """Fast pure-Python orthographic wireframe/vertex silhouette thumbnail for a .mod3 file."""
    from PIL import Image, ImageDraw

    try:
        data = mod3_path.read_bytes()
        if len(data) < 0x58 or data[:4] != b"MOD\x00":
            return None
        _nb, n_meshes, _nmat = struct.unpack_from("<HHH", data, 6)
        _bo, _go, _mo, mesh_off, vert_off, face_off = struct.unpack_from("<6Q", data, 0x30)
        if not n_meshes or not mesh_off or not vert_off:
            return None

        pts: list[tuple[float, float, float]] = []
        edges: list[tuple[int, int]] = []

        for i in range(n_meshes):
            base = mesh_off + i * 0x50
            if base + 0x50 > len(data):
                break
            _sf, vcount, _gid, _mid = struct.unpack_from("<HHHH", data, base)
            bsize = data[base + 0x0E]
            v_start = struct.unpack_from("<I", data, base + 0x10)[0]
            v_buf_off = struct.unpack_from("<I", data, base + 0x14)[0]
            f_off = struct.unpack_from("<I", data, base + 0x1C)[0]
            f_cnt = struct.unpack_from("<I", data, base + 0x20)[0]
            if bsize < 12 or vcount == 0:
                continue
            v_base = vert_off + v_buf_off + v_start * bsize
            if v_base + vcount * bsize > len(data):
                continue

            pt_offset = len(pts)
            step = max(1, vcount // 800)
            for vi in range(0, vcount, step):
                x, y, z = struct.unpack_from("<fff", data, v_base + vi * bsize)
                if math.isfinite(x) and math.isfinite(y) and math.isfinite(z):
                    pts.append((x, y, z))

            # Sample wireframe edges when step == 1 and face buffer is valid
            if step == 1 and face_off and f_cnt >= 3:
                f_base = face_off + f_off * 2
                if f_base + f_cnt * 2 <= len(data):
                    tri_step = max(1, (f_cnt // 3) // 600)
                    for ti in range(0, f_cnt - 2, 3 * tri_step):
                        ra, rb, rc = struct.unpack_from("<HHH", data, f_base + ti * 2)
                        a = ra - v_start if ra >= v_start else ra
                        b = rb - v_start if rb >= v_start else rb
                        c = rc - v_start if rc >= v_start else rc
                        if 0 <= a < vcount and 0 <= b < vcount and 0 <= c < vcount:
                            edges.append((pt_offset + a, pt_offset + b))
                            edges.append((pt_offset + b, pt_offset + c))
                            edges.append((pt_offset + c, pt_offset + a))

        if not pts:
            return None

        # Slight 3/4 isometric rotation around Y and X so flat planes and rings read cleanly
        cy, sy = math.cos(0.55), math.sin(0.55)
        cx, sx = math.cos(0.35), math.sin(0.35)
        proj = []
        for x, y, z in pts:
            rx = x * cy + z * sy
            rz = -x * sy + z * cy
            ry = y * cx - rz * sx
            proj.append((rx, ry))

        xs = [p[0] for p in proj]
        ys = [p[1] for p in proj]
        min_x, max_x = min(xs), max(xs)
        min_y, max_y = min(ys), max(ys)
        span = max(max_x - min_x, max_y - min_y, 1e-4)
        pad = 14
        scale = (size - 2 * pad) / span
        mid_x = 0.5 * (min_x + max_x)
        mid_y = 0.5 * (min_y + max_y)

        def to_px(px: float, py: float) -> tuple[int, int]:
            u = int(round(size * 0.5 + (px - mid_x) * scale))
            v = int(round(size * 0.5 - (py - mid_y) * scale))
            return u, v

        im = Image.new("RGBA", (size, size), (18, 22, 30, 255))
        draw = ImageDraw.Draw(im)
        if edges:
            for a, b in edges:
                draw.line([to_px(*proj[a]), to_px(*proj[b])], fill=(95, 210, 255, 220), width=1)
        else:
            for px, py in proj:
                u, v = to_px(px, py)
                draw.rectangle([u, v, u + 1, v + 1], fill=(95, 210, 255, 230))

        out_path.parent.mkdir(parents=True, exist_ok=True)
        im.save(out_path, "PNG", optimize=True)
        return str(out_path)
    except Exception:
        return None


def render_efx_preview_thumb(efx_path: pathlib.Path, out_path: pathlib.Path, size: int = THUMB_SIZE) -> str | None:
    """Fast on-demand particle snapshot thumbnail via efx_format.sim (pure Python)."""
    from PIL import Image, ImageDraw

    try:
        from efx_format.efxfile import EFXFile
        from efx_format.sim.scene import from_efx_file
        from efx_format.sim.state import Vec3, ViewContext

        efx = EFXFile.parse(efx_path.read_bytes())
        root_indices = list(getattr(efx, "eof_ints", ()) or ()) or [0]
        scenes = []
        for ri in root_indices[:16]:
            if 0 <= ri < len(efx.main):
                try:
                    sc = from_efx_file(efx, root_index=ri)
                    for tmpl in getattr(sc, "templates", {}).values():
                        for _h, blk in getattr(tmpl, "blocks", ()):
                            if isinstance(blk, dict) and blk.get("brightness") == 0:
                                blk["brightness"] = 1.0
                    scenes.append(sc)
                except Exception:
                    pass

        view = ViewContext(
            cam_pos=Vec3(0.0, 120.0, 350.0),
            cam_right=Vec3(1.0, 0.0, 0.0),
            cam_up=Vec3(0.0, 1.0, 0.0),
            cam_forward=Vec3(0.0, 0.0, -1.0),
        )
        points = []
        for f in range(36):
            for sc in scenes:
                sc.step()
            if f in (6, 12, 18, 24, 30):
                for sc in scenes:
                    for it in sc.build_render(view):
                        if getattr(it, "kind", "NONE") == "NONE":
                            continue
                        pos = getattr(it, "pos", None)
                        col = getattr(it, "color", (1.0, 1.0, 1.0, 1.0))
                        sz_obj = getattr(it, "size", None)
                        rad = max(abs(float(sz_obj.x)), abs(float(sz_obj.y)), 6.0) if hasattr(sz_obj, "x") else float(sz_obj or 10.0)
                        if pos is not None:
                            points.append((float(pos.x), float(pos.y), rad, col))

        im = Image.new("RGBA", (size, size), (16, 18, 24, 255))
        draw = ImageDraw.Draw(im)
        if not points:
            draw.text((12, size // 2 - 6), "EFX (no sim pts)", fill=(160, 170, 190, 255))
        else:
            xs = [p[0] for p in points]
            ys = [p[1] for p in points]
            span = max(max(xs) - min(xs), max(ys) - min(ys), 60.0)
            cx = 0.5 * (min(xs) + max(xs))
            cy = 0.5 * (min(ys) + max(ys))
            scale = (size - 24) / span
            for x, y, rad, col in points[:800]:
                u = int(round(size * 0.5 + (x - cx) * scale))
                v = int(round(size * 0.5 - (y - cy) * scale))
                r_px = max(2, min(18, int(round(rad * scale * 0.35))))
                rgb = tuple(max(0, min(255, int(round(c * 255)))) for c in col[:3])
                if rgb == (0, 0, 0):
                    rgb = (180, 220, 255)
                draw.ellipse([u - r_px, v - r_px, u + r_px, v + r_px], fill=(*rgb, 140))

        out_path.parent.mkdir(parents=True, exist_ok=True)
        im.save(out_path, "PNG", optimize=True)
        return str(out_path)
    except Exception:
        return None


def ensure_preview(asset_id: int, db_path: pathlib.Path | None = None) -> str | None:
    """Generate and cache an on-demand preview thumbnail for a .mod3 or .efx asset."""
    conn = connect_db(db_path)
    try:
        r = conn.execute("SELECT * FROM assets WHERE id = ?", (int(asset_id),)).fetchone()
        if not r:
            return None
        existing = r["thumb_path"] or ""
        if existing and pathlib.Path(existing).is_file():
            return existing
        fp = pathlib.Path(r["abs_path"])
        if not fp.is_file():
            return None
        key = thumb_cache_key(r["source"], r["rel_path"], r["mtime_ns"], r["file_size"])
        out_path = thumbs_dir() / f"{r['kind']}_{key}.png"
        built = None
        if r["kind"] == "mod3":
            built = render_mod3_preview_thumb(fp, out_path)
        elif r["kind"] == "efx":
            built = render_efx_preview_thumb(fp, out_path)
        if built:
            conn.execute("UPDATE assets SET thumb_path = ? WHERE id = ?", (built, int(asset_id)))
            conn.commit()
        return built
    finally:
        conn.close()


def render_contact_sheet(
    items: list[dict[str, Any]],
    out_path: str | pathlib.Path,
    cols: int = 6,
    tile: int = 160,
    title: str = "MHW EFX Studio - Asset Contact Sheet",
    db_path: pathlib.Path | None = None,
) -> pathlib.Path:
    """Build a labeled PNG contact sheet with alpha checkerboard and metadata badges."""
    from PIL import Image, ImageDraw

    out = pathlib.Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    n = len(items)
    cols = max(1, min(cols, max(1, n)))
    rows = max(1, math.ceil(n / cols))
    pad = 10
    header_h = 34
    label_h = 40
    cell_w = tile + pad
    cell_h = tile + label_h + pad
    W = pad + cols * cell_w
    H = header_h + pad + rows * cell_h

    sheet = Image.new("RGB", (W, H), (22, 25, 31))
    draw = ImageDraw.Draw(sheet)
    draw.rectangle([0, 0, W, header_h], fill=(32, 37, 46))
    draw.text((12, 10), f"{title}  ({n} items)", fill=(235, 240, 250))

    # Build checkerboard once
    checker = Image.new("RGBA", (tile, tile), (36, 40, 48, 255))
    cdraw = ImageDraw.Draw(checker)
    sq = 12
    for yy in range(0, tile, sq):
        for xx in range(0, tile, sq):
            if ((xx // sq) + (yy // sq)) % 2 == 0:
                cdraw.rectangle([xx, yy, xx + sq - 1, yy + sq - 1], fill=(54, 59, 70, 255))

    for idx, it in enumerate(items):
        r = idx // cols
        c = idx % cols
        x0 = pad + c * cell_w
        y0 = header_h + pad + r * cell_h

        tpath = it.get("thumb_path") or ""
        if (not tpath or not pathlib.Path(tpath).is_file()) and it.get("kind") in ("mod3", "efx") and it.get("id"):
            tpath = ensure_preview(it["id"], db_path=db_path) or ""

        if tpath and pathlib.Path(tpath).is_file():
            try:
                th = Image.open(tpath).convert("RGBA").resize((tile, tile), Image.Resampling.BILINEAR)
                comp = Image.alpha_composite(checker, th).convert("RGB")
                sheet.paste(comp, (x0, y0))
            except Exception:
                sheet.paste(checker.convert("RGB"), (x0, y0))
        else:
            sheet.paste(checker.convert("RGB"), (x0, y0))
            draw.text((x0 + 10, y0 + tile // 2 - 6), f"[{it.get('kind', '?').upper()}]", fill=(180, 190, 210))

        # Source tag badge (top-left)
        tag = it.get("tag", "")
        badge_col = (40, 130, 80) if tag == "vanilla" else ((150, 95, 35) if tag == "reference" else (55, 105, 175))
        draw.rectangle([x0 + 2, y0 + 2, x0 + 62, y0 + 16], fill=badge_col)
        draw.text((x0 + 5, y0 + 3), (tag or "asset")[:8].upper(), fill=(255, 255, 255))

        # Border + labels
        draw.rectangle([x0, y0, x0 + tile - 1, y0 + tile - 1], outline=(75, 84, 100), width=1)
        name = str(it.get("name") or it.get("rel_path") or "")
        if len(name) > 23:
            name = name[:20] + "..."
        summ = str(it.get("summary") or "")
        if len(summ) > 25:
            summ = summ[:22] + "..."
        draw.text((x0 + 2, y0 + tile + 4), name, fill=(230, 236, 245))
        draw.text((x0 + 2, y0 + tile + 20), summ, fill=(145, 195, 235))

    sheet.save(out, "PNG", optimize=True)
    return out
