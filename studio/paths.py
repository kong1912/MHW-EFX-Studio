"""Path resolution and cache layout for MHW EFX Studio (pure Python)."""

from __future__ import annotations

import os
import pathlib
import shutil


STUDIO_ROOT = pathlib.Path(__file__).resolve().parent.parent


def _blender_config_dir() -> pathlib.Path | None:
    """Return Blender's CONFIG dir when running inside Blender, or nearby portable/AppData config."""
    try:
        import bpy

        cfg = bpy.utils.user_resource("CONFIG")
        if cfg:
            return pathlib.Path(cfg)
    except Exception:
        pass
    # When running as a subprocess from an installed extension (.../<ver>/extensions/<repo>/<id>),
    # the sibling config directory sits at .../<ver>/config.
    for anc in STUDIO_ROOT.parents:
        cand = anc / "config"
        if cand.is_dir() and (anc / "extensions").is_dir():
            return cand
        if anc.name.lower() in ("blender", "tools", "mhw-mod"):
            break
    return None


def _read_blender_config_txt(filename: str) -> str:
    cfg = _blender_config_dir()
    if cfg is not None:
        p = cfg / filename
        if p.is_file():
            try:
                val = p.read_text(encoding="utf-8").strip()
                if val:
                    return val
            except Exception:
                pass
    return ""


def _configured_chunk_root() -> pathlib.Path | None:
    """Resolve user-configured Chunk Root from env, active Blender scene, or Blender preferences."""
    env_cr = os.environ.get("MHW_CHUNK_ROOT", "").strip()
    if env_cr:
        p = pathlib.Path(env_cr)
        if p.is_dir():
            return p

    try:
        import bpy

        sc = getattr(getattr(bpy, "context", None), "scene", None)
        sc_root = str(getattr(sc, "efx_chunk_root", "") or "").strip()
        if sc_root:
            p = pathlib.Path(bpy.path.abspath(sc_root))
            if p.is_dir():
                return p
    except Exception:
        pass

    for cfg_name in ("efx_editor_chunk_root.txt", "efx_editor_chunk_root_alt.txt"):
        val = _read_blender_config_txt(cfg_name)
        if val:
            p = pathlib.Path(val)
            if p.is_dir():
                return p

    return None


def find_workspace_root() -> pathlib.Path:
    """Locate the mhw-mod workspace root (parent of tools/mhw_efx_studio or ancestor of chunk root)."""
    env_ws = os.environ.get("MHW_MOD_WORKSPACE")
    if env_ws:
        p = pathlib.Path(env_ws)
        if p.is_dir():
            return p

    # Walk parents of STUDIO_ROOT (covers both tools/mhw_efx_studio and portable Blender inside tools/)
    for cand in list(STUDIO_ROOT.parents)[:5]:
        if (cand / "game_files" / "chunk_combined").is_dir() or (cand / "tools" / "mhw_efx_studio").is_dir():
            return cand

    # Derive workspace root from configured Blender Chunk Root (e.g. <ws>/game_files/chunk_combined)
    cr = _configured_chunk_root()
    if cr is not None:
        for cand in [cr, *list(cr.parents)[:3]]:
            if (cand / "tools").is_dir() or (cand / "game_files" / "chunk_combined").is_dir():
                return cand

    return STUDIO_ROOT


def cache_dir() -> pathlib.Path:
    env_c = os.environ.get("MHW_EFX_STUDIO_CACHE", "").strip()
    if env_c:
        d = pathlib.Path(env_c)
        d.mkdir(parents=True, exist_ok=True)
        return d

    cfg_cache = _read_blender_config_txt("efx_editor_studio_cache.txt")
    if cfg_cache:
        d = pathlib.Path(cfg_cache)
        d.mkdir(parents=True, exist_ok=True)
        return d

    # Direct repo checkout (tools/mhw_efx_studio) keeps its cache locally inside STUDIO_ROOT/cache
    if (STUDIO_ROOT / ".git").exists() or STUDIO_ROOT.name == "mhw_efx_studio":
        d = STUDIO_ROOT / "cache"
        d.mkdir(parents=True, exist_ok=True)
        return d

    # Installed Blender extension: share an existing workspace studio cache if present
    ws = find_workspace_root()
    ws_cache = ws / "tools" / "mhw_efx_studio" / "cache"
    if (ws_cache / "index.db").is_file():
        ws_cache.mkdir(parents=True, exist_ok=True)
        return ws_cache

    # Otherwise persist in Blender's CONFIG folder so extension upgrades keep the index
    cfg = _blender_config_dir()
    if cfg is not None:
        d = cfg / "mhw_efx_studio_cache"
        d.mkdir(parents=True, exist_ok=True)
        return d

    d = STUDIO_ROOT / "cache"
    d.mkdir(parents=True, exist_ok=True)
    return d


def index_db_path() -> pathlib.Path:
    return cache_dir() / "index.db"


def thumbs_dir() -> pathlib.Path:
    d = cache_dir() / "thumbs"
    d.mkdir(parents=True, exist_ok=True)
    return d


def default_chunk_root() -> pathlib.Path | None:
    cr = _configured_chunk_root()
    if cr is not None:
        return cr
    ws = find_workspace_root()
    for rel in ("game_files/chunk_combined", "chunk_combined"):
        p = ws / rel
        if p.is_dir():
            return p
    return None


def find_texconv() -> pathlib.Path | None:
    env_tc = os.environ.get("MHW_TEXCONV_EXE", "").strip()
    if env_tc and pathlib.Path(env_tc).is_file():
        return pathlib.Path(env_tc)

    cfg_tc = _read_blender_config_txt("efx_editor_texconv_path.txt")
    if cfg_tc and pathlib.Path(cfg_tc).is_file():
        return pathlib.Path(cfg_tc)

    ws = find_workspace_root()
    candidates = [
        ws / "tools" / "Mod3-MHW-Importer-master" / "mrl3" / "TexConv.exe",
        ws / "tools" / "TexConv.exe",
        ws / "tools" / "texconv.exe",
        STUDIO_ROOT / "TexConv.exe",
    ]
    for c in candidates:
        if c.is_file():
            return c

    for exe_name in ("TexConv", "texconv", "TexConv.exe", "texconv.exe"):
        found = shutil.which(exe_name)
        if found:
            return pathlib.Path(found)

    return None


def norm_game_rel(path: str) -> str:
    """Normalize a game-relative asset path (forward slashes, no leading slash)."""
    s = path.replace("\\", "/").strip().lstrip("/")
    if s.lower().startswith("nativepc/"):
        s = s[9:]
    return s


def strip_known_ext(rel_path: str) -> str:
    """Strip .tex/.uvs/.mod3/.mrl3/.efx/.epv3 to get MHW internal reference path."""
    lower = rel_path.lower()
    for ext in (".tex", ".uvs", ".mod3", ".mrl3", ".efx", ".epv3", ".png", ".jpg", ".tga", ".dds"):
        if lower.endswith(ext):
            return rel_path[: -len(ext)]
    return rel_path
