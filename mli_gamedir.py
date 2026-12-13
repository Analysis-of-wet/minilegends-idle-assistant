"""Find the Mini Legends Idle install directory without hard-coded paths.

Resolution order:
  1. an explicit path the caller passed (``--game-dir``)
  2. the ``MLI_GAME_DIR`` environment variable
  3. every Steam library registered in Steam's ``libraryfolders.vdf``

Nothing here writes anything; it only walks a few directories.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

STEAM_APPID = "5449680"
GAME_FOLDER = "Mini Legends Idle"
GAME_EXE = "MiniLegendsIdle.exe"
PCK_NAME = "MiniLegendsIdle.pck"


class GameDirNotFound(RuntimeError):
    """Raised when the game cannot be located."""


def _looks_like_game(path: Path) -> bool:
    return (path / GAME_EXE).is_file() or (path / PCK_NAME).is_file()


def _steam_roots() -> list[Path]:
    """Steam install roots, from the registry and a couple of usual places."""
    roots: list[Path] = []
    try:
        import winreg  # noqa: PLC0415 - Windows only
    except ImportError:
        winreg = None  # type: ignore[assignment]
    if winreg is not None:
        keys = (
            (winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Valve\Steam"),
        )
        for hive, key in keys:
            try:
                with winreg.OpenKey(hive, key) as handle:
                    for name in ("SteamPath", "InstallPath"):
                        try:
                            value, _ = winreg.QueryValueEx(handle, name)
                        except OSError:
                            continue
                        candidate = Path(str(value))
                        if candidate.is_dir() and candidate not in roots:
                            roots.append(candidate)
            except OSError:
                continue
    # registry covers almost everyone; this is only for a portable install that
    # never wrote those keys
    for guess in (r"C:\Program Files (x86)\Steam",):
        candidate = Path(guess)
        if candidate.is_dir() and candidate not in roots:
            roots.append(candidate)
    return roots


def _library_roots(steam_root: Path) -> list[Path]:
    """``steamapps`` parents, including every alternate library."""
    out = [steam_root]
    vdf = steam_root / "steamapps" / "libraryfolders.vdf"
    try:
        text = vdf.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return out
    for match in re.finditer(r'"path"\s+"([^"]+)"', text):
        library = Path(match.group(1).replace("\\\\", "\\"))
        if library.is_dir() and library not in out:
            out.append(library)
    return out


def candidates(explicit: str | None = None) -> list[Path]:
    """Every path worth trying, most specific first."""
    found: list[Path] = []
    for raw in (explicit, os.environ.get("MLI_GAME_DIR")):
        if raw:
            path = Path(raw)
            if path not in found:
                found.append(path)
    for root in _steam_roots():
        for library in _library_roots(root):
            path = library / "steamapps" / "common" / GAME_FOLDER
            if path not in found:
                found.append(path)
    return found


def find_game_dir(explicit: str | None = None) -> Path:
    """Return the game directory or raise GameDirNotFound with a useful message.

    An explicitly supplied path is authoritative: if it is wrong we say so
    instead of silently installing into a different Steam library.
    """
    if explicit:
        path = Path(explicit)
        if _looks_like_game(path):
            return path
        raise GameDirNotFound(
            f"指定的游戏目录无效：{path}\n"
            "该目录里既没有 MiniLegendsIdle.exe 也没有 MiniLegendsIdle.pck。\n"
            "请指向 ...\\steamapps\\common\\Mini Legends Idle 这一层。"
        )
    env = os.environ.get("MLI_GAME_DIR")
    if env:
        path = Path(env)
        if _looks_like_game(path):
            return path
        # an explicitly configured path must never silently fall back to
        # whatever Steam happens to have registered
        raise GameDirNotFound(
            f"环境变量 MLI_GAME_DIR 指向的目录无效：{path}\n"
            "该目录里既没有 MiniLegendsIdle.exe 也没有 MiniLegendsIdle.pck。"
        )
    tried = candidates()
    for path in tried:
        if _looks_like_game(path):
            return path
    detail = "\n".join(f"  - {p}" for p in tried) or "  (没有任何候选路径)"
    raise GameDirNotFound(
        "找不到 Mini Legends Idle 的安装目录。已尝试：\n"
        f"{detail}\n\n"
        "解决办法（任选其一）：\n"
        '  1. 指定路径：--game-dir "D:\\Games\\Steam\\steamapps\\common\\Mini Legends Idle"\n'
        "  2. 设置环境变量 MLI_GAME_DIR 指向同一个目录\n"
        "  3. 确认游戏至少通过 Steam 启动过一次（Steam 才会登记库路径）"
    )


if __name__ == "__main__":
    print(find_game_dir())
