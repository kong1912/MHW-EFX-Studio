"""Path resolution and cache layout for MHW EFX Studio (pure Python)."""

from __future__ import annotations

import os
import pathlib


STUDIO_ROOT = pathlib.Path(__file__).resolve().parent.parent


def find_workspace_root() -> pathlib.Path:
    """Locate the mhw-mod workspace root (parent of tools/mhw_efx_studio)."""
    env_ws = os.environ.get("MHW_MOD_WORKSPACE")
    if env_ws:
        p = pathlib.Path(env_ws)
        if p.is_dir():
            return p
    # Expected layout: <workspace>/tools/mhw_efx_studio/studio/paths.py
    cand = STUDIO_ROOT.parent.parent
    if (cand / "game_files" / "chunk_combined").is_dir() or (cand / "tools").is_dir():
        return cand
    return STUDIO_ROOT


def cache_dir() -> pathlib.Path:
    env_c = os.environ.get("MHW_EFX_STUDIO_CACHE")
    d = pathlib.Path(env_c) if env_c else (STUDIO_ROOT / "cache")
    d.mkdir(parents=True, exist_ok=True)
    return d


def index_db_path() -> pathlib.Path:
    return cache_dir() / "index.db"


def thumbs_dir() -> pathlib.Path:
    d = cache_dir() / "thumbs"
    d.mkdir(parents=True, exist_ok=True)
    return d


def default_chunk_root() -> pathlib.Path | None:
    ws = find_workspace_root()
    for rel in ("game_files/chunk_combined", "chunk_combined"):
        p = ws / rel
        if p.is_dir():
            return p
    return None


def find_texconv() -> pathlib.Path | None:
    env_tc = os.environ.get("MHW_TEXCONV_EXE")
    if env_tc and pathlib.Path(env_tc).is_file():
        return pathlib.Path(env_tc)
    ws = find_workspace_root()
    candidates = [
        ws / "tools" / "Mod3-MHW-Importer-master" / "mrl3" / "TexConv.exe",
        ws / "tools" / "TexConv.exe",
        ws / "tools" / "texconv.exe",
    ]
    for c in candidates:
        if c.is_file():
            return c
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
