#!/usr/bin/env python3
"""Mini Legends Idle 挂机助手 —— 外部客户端（带实时面板）。

结构参照 Deskrawl-Assistant：游戏内只留一个「窄接口执行器」（bridge，
以 autoload 形式注入 pck），所有策略、规则、调度、日志都在这个外部程序里。

    MLIAssistant.exe run        # 【推荐】挂机模式：守护游戏 + 自动分解/换装/推图 + 实时面板
    MLIAssistant.exe status     # 查看游戏内实时状态
    MLIAssistant.exe bag        # 列出背包
    MLIAssistant.exe salvage    # 立即分解一批
    MLIAssistant.exe watch      # 常驻（无面板）
    MLIAssistant.exe install    # 注入 bridge 到游戏 pck
    MLIAssistant.exe uninstall  # 还原官方 pck
    MLIAssistant.exe rules      # 查看/修改规则
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

# flat layout: this script sits next to mli_pck_patch.py
TOOLS_DIR = Path(__file__).resolve().parent
if getattr(sys, "frozen", False):          # PyInstaller one-file build
    TOOLS_DIR = Path(sys.executable).resolve().parent

from mli_gamedir import GAME_EXE, PCK_NAME, GameDirNotFound, find_game_dir

STEAM_URI = f"steam://run/{__import__('mli_gamedir').STEAM_APPID}"
PATCH_SCRIPT = TOOLS_DIR / "mli_pck_patch.py"
PACK_TOOL = TOOLS_DIR / "MLIPackTool.exe"

# ---- 助手自身版本与更新检查 -------------------------------------------
APP_VERSION = "0.4.39"          # 源码运行时的兜底版本；打包后优先读 VERSION.txt
GITHUB_REPO = "Analysis-of-wet/minilegends-idle-assistant"
RELEASES_PAGE = f"https://github.com/{GITHUB_REPO}/releases"
LATEST_RELEASE_API = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
_UPDATE_LOCK = threading.Lock()
_UPDATE_APPLY_LOCK = threading.Lock()
_MAIN_WINDOW: Any = None


def app_version() -> str:
    """当前助手版本：打包进 exe 的 VERSION.txt > exe 同目录 VERSION.txt > 内置常量。"""
    candidates: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", "")
    if meipass:
        candidates.append(Path(meipass) / "VERSION.txt")
    if getattr(sys, "frozen", False):
        candidates.append(Path(sys.executable).resolve().parent / "VERSION.txt")
    candidates.append(Path(__file__).resolve().parent / "VERSION.txt")
    for path in candidates:
        try:
            text = path.read_text(encoding="utf-8-sig").strip()
        except OSError:
            continue
        match = re.search(r"(\d+\.\d+(?:\.\d+)?)", text)
        if match:
            return match.group(1)
    return APP_VERSION


def _version_tuple(text: Any) -> tuple[int, int, int]:
    match = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?", str(text or ""))
    if not match:
        return (0, 0, 0)
    return tuple(int(x or 0) for x in match.groups())  # type: ignore[return-value]


def _fetch_latest_release(timeout: float = 8.0) -> tuple[dict[str, Any] | None, str]:
    """请求 GitHub latest release；先直连（不走系统代理），失败再走系统代理。"""
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "MLIAssistant-UpdateCheck",
    }
    last_err = ""
    for use_proxy in (False, True):
        try:
            if use_proxy:
                opener = urllib.request.build_opener()
            else:
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            req = urllib.request.Request(LATEST_RELEASE_API, headers=headers)
            with opener.open(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            if isinstance(data, dict):
                return data, ""
            last_err = "响应格式异常"
        except Exception as exc:  # noqa: BLE001 - 网络错误种类很多，统一转成提示
            last_err = str(exc)
    return None, last_err


def check_for_update() -> dict[str, Any]:
    """检查 GitHub Releases 最新版本，只做提示，不自动下载/替换。"""
    current = app_version()
    data, err = _fetch_latest_release()
    if data is None:
        return {"ok": False, "current": current, "error": f"无法连接 GitHub：{err}"}
    tag = str(data.get("tag_name") or "").strip()
    latest = tag.lstrip("vV") or str(data.get("name") or "").strip().lstrip("vV")
    if not latest:
        return {"ok": False, "current": current, "error": "最新发布缺少版本号"}
    has_update = _version_tuple(latest) > _version_tuple(current)
    assets = data.get("assets") or []
    zip_url = ""
    zip_sha256 = ""
    zip_size = 0
    sha256_url = ""
    for asset in assets:
        if not isinstance(asset, dict):
            continue
        name = str(asset.get("name") or "")
        lower = name.lower()
        if lower.endswith(".zip"):
            zip_url = str(asset.get("browser_download_url") or "")
            zip_size = int(asset.get("size") or 0)
            digest = str(asset.get("digest") or "")
            if digest.lower().startswith("sha256:"):
                zip_sha256 = digest.split(":", 1)[1].strip()
        elif lower.endswith(".zip.sha256"):
            sha256_url = str(asset.get("browser_download_url") or "")
    url = str(data.get("html_url") or RELEASES_PAGE)
    if not url.startswith(RELEASES_PAGE):
        url = RELEASES_PAGE
    notes = str(data.get("body") or "").strip()
    if len(notes) > 900:
        notes = notes[:900].rstrip() + "…"
    return {
        "ok": True,
        "current": current,
        "latest": latest,
        "tag": tag,
        "has_update": has_update,
        "url": url,
        "zip_url": zip_url,
        "zip_sha256": zip_sha256,
        "zip_sha256_url": sha256_url,
        "zip_size": zip_size,
        "name": str(data.get("name") or tag),
        "published_at": str(data.get("published_at") or ""),
        "notes": notes,
        "checked_at": time.time(),
    }


def update_check_and_store() -> dict[str, Any]:
    """执行一次更新检查并写入 STATE，供面板 /api 读取。"""
    with _UPDATE_LOCK:
        result = check_for_update()
        STATE["update"] = result
    if result.get("ok") and result.get("has_update"):
        latest = str(result.get("latest") or "")
        if STATE.get("_update_logged") != latest:
            STATE["_update_logged"] = latest
            log_line(f"发现助手新版本 v{latest}（当前 v{result.get('current')}）："
                     f"{result.get('url') or RELEASES_PAGE}")
    return result


def start_update_check_async() -> None:
    def _worker() -> None:
        try:
            time.sleep(2.0)
            update_check_and_store()
        except Exception:
            pass

    threading.Thread(target=_worker, daemon=True).start()


# ---- 自动更新：下载、校验、替换、重启 ---------------------------------

def update_dir() -> Path:
    path = data_root() / "data" / "update"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _set_update_progress(phase: str, percent: float | None = None,
                         message: str = "", error: str = "") -> None:
    STATE["update_progress"] = {
        "phase": phase,
        "percent": percent,
        "message": message,
        "error": error,
        "at": time.time(),
    }


def _http_opener(use_proxy: bool):
    if use_proxy:
        return urllib.request.build_opener()
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _fetch_small_text(url: str, timeout: float = 10.0) -> str:
    last = ""
    candidates = [
        (url, False),
        (url, True),
        ("https://gh-proxy.com/" + url, False),
        ("https://ghproxy.net/" + url, False),
    ]
    for cand_url, use_proxy in candidates:
        try:
            req = urllib.request.Request(cand_url, headers={"User-Agent": "MLIAssistant-Updater"})
            with _http_opener(use_proxy).open(req, timeout=timeout) as resp:
                return resp.read(8192).decode("utf-8", "replace")
        except Exception as exc:  # noqa: BLE001
            last = str(exc)
    raise RuntimeError(f"下载校验文件失败：{last}")


def _fetch_sha256_asset(info: dict[str, Any]) -> str:
    """直接下载官方 .sha256 资产（比 API 元数据更新，可避开缓存滞后）。"""
    url = str(info.get("zip_sha256_url") or "")
    if not url:
        return ""
    try:
        text = _fetch_small_text(url, timeout=8.0)
    except RuntimeError:
        return ""
    match = re.search(r"\b([0-9a-fA-F]{64})\b", text)
    return match.group(1).lower() if match else ""


def _resolve_sha256(info: dict[str, Any]) -> str:
    sha = str(info.get("zip_sha256") or "").strip().lower()
    if re.fullmatch(r"[0-9a-f]{64}", sha):
        return sha
    asset_sha = _fetch_sha256_asset(info)
    if asset_sha:
        return asset_sha
    raise RuntimeError("发布信息里缺少 SHA-256 校验值")


def _resolve_download(url: str, use_proxy: bool,
                      timeout: float = 12.0) -> tuple[str, int, int]:
    """用 Range: bytes=0-0 探测最终地址、总大小与是否支持分段。"""
    req = urllib.request.Request(
        url, headers={"User-Agent": "MLIAssistant-Updater", "Range": "bytes=0-0"})
    with _http_opener(use_proxy).open(req, timeout=timeout) as resp:
        final = resp.geturl()
        status = int(getattr(resp, "status", None) or resp.getcode() or 0)
        content_range = resp.headers.get("Content-Range") or ""
        total = 0
        match = re.search(r"/(\d+)\s*$", content_range)
        if match:
            total = int(match.group(1))
        elif status == 200:
            clen = resp.headers.get("Content-Length") or ""
            if clen.isdigit():
                total = int(clen)
        try:
            resp.read(1)
        except Exception:
            pass
        return final, total, status


def _fetch_single(url: str, use_proxy: bool, total: int, dest: Path) -> None:
    req = urllib.request.Request(url, headers={"User-Agent": "MLIAssistant-Updater"})
    done = 0
    last_report = 0.0
    with _http_opener(use_proxy).open(req, timeout=30) as resp, open(dest, "wb") as fh:
        while True:
            chunk = resp.read(65536)
            if not chunk:
                break
            fh.write(chunk)
            done += len(chunk)
            now = time.time()
            if now - last_report > 0.4:
                last_report = now
                pct = min(99.9, done * 100.0 / max(1, total))
                _set_update_progress("downloading", pct,
                                     f"{done / 1048576:.1f}/{total / 1048576:.1f} MB")


def _fetch_parallel(final_url: str, use_proxy: bool, total: int, dest: Path,
                    connections: int = 24, chunk_size: int = 1024 * 1024) -> None:
    import concurrent.futures

    parts_dir = dest.parent / (dest.name + ".parts")
    if parts_dir.exists():
        shutil.rmtree(parts_dir, ignore_errors=True)
    parts_dir.mkdir(parents=True, exist_ok=True)
    n_parts = max(1, (total + chunk_size - 1) // chunk_size)
    ranges: list[tuple[int, int, int]] = []
    for i in range(n_parts):
        start = i * chunk_size
        end = min(total - 1, start + chunk_size - 1)
        ranges.append((i, start, end))
    lock = threading.Lock()
    done_bytes = 0
    last_report = [0.0]

    def report(force: bool = False) -> None:
        now = time.time()
        if not force and now - last_report[0] < 0.4:
            return
        last_report[0] = now
        pct = min(99.9, done_bytes * 100.0 / max(1, total))
        _set_update_progress("downloading", pct,
                             f"{done_bytes / 1048576:.1f}/{total / 1048576:.1f} MB")

    def fetch_part(idx: int, start: int, end: int) -> None:
        nonlocal done_bytes
        path = parts_dir / f"part_{idx:03d}"
        expected = end - start + 1
        tries = 0
        while True:
            have = path.stat().st_size if path.exists() else 0
            if have >= expected:
                return
            try:
                headers = {
                    "User-Agent": "MLIAssistant-Updater",
                    "Range": f"bytes={start + have}-{end}",
                }
                req = urllib.request.Request(final_url, headers=headers)
                with _http_opener(use_proxy).open(req, timeout=25) as resp:
                    status = int(getattr(resp, "status", None) or resp.getcode() or 0)
                    if status != 206:
                        raise RuntimeError(f"HTTP {status}（不支持分段）")
                    with open(path, "ab" if have > 0 else "wb") as fh:
                        while True:
                            chunk = resp.read(65536)
                            if not chunk:
                                break
                            fh.write(chunk)
                            with lock:
                                done_bytes += len(chunk)
                            report()
                got = path.stat().st_size if path.exists() else 0
                if got >= expected:
                    return
                raise RuntimeError(f"分片不完整 {got}/{expected}")
            except Exception:
                tries += 1
                if tries >= 5:
                    raise
                time.sleep(1.0 + tries * 0.5)

    with concurrent.futures.ThreadPoolExecutor(
            max_workers=max(1, min(connections, n_parts))) as pool:
        futures = [pool.submit(fetch_part, i, s, e) for i, s, e in ranges]
        for future in concurrent.futures.as_completed(futures):
            future.result()
    report(force=True)
    with open(dest, "wb") as out:
        for i, _, _ in ranges:
            part = parts_dir / f"part_{i:03d}"
            with open(part, "rb") as src:
                shutil.copyfileobj(src, out, 1024 * 1024)
    shutil.rmtree(parts_dir, ignore_errors=True)


def _extract_zip_safe(zip_path: Path, dest_dir: Path) -> None:
    import zipfile

    base = dest_dir.resolve()
    with zipfile.ZipFile(zip_path) as zf:
        for info in zf.infolist():
            name = info.filename.replace("\\", "/")
            if not name or name.endswith("/"):
                continue
            target = (dest_dir / name).resolve()
            try:
                target.relative_to(base)
            except ValueError as exc:
                raise RuntimeError("更新包包含非法路径") from exc
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info) as src, open(target, "wb") as dst:
                shutil.copyfileobj(src, dst)


def _download_and_verify_update(info: dict[str, Any], work_dir: Path) -> Path:
    """下载 zip → 校验 SHA-256 → 解压到 staging；返回 staging 目录。"""
    url = str(info.get("zip_url") or "")
    if not url:
        raise RuntimeError("最新发布里没有 zip 下载地址")
    expected_sha = _resolve_sha256(info)
    expected_size = int(info.get("zip_size") or 0)
    latest = str(info.get("latest") or "update")
    dest = work_dir / f"MLIAssistant-{latest}.zip"
    if dest.exists():
        try:
            dest.unlink()
        except OSError:
            pass
    candidates: list[tuple[str, bool, str]] = [
        (url, False, "GitHub 直连"),
        (url, False, "GitHub 直连重试"),
        (url, True, "GitHub 直连(系统代理)"),
        ("https://gh-proxy.com/" + url, False, "gh-proxy 镜像"),
        ("https://ghproxy.net/" + url, False, "ghproxy 镜像"),
    ]
    errors: list[str] = []
    for cand_url, use_proxy, label in candidates:
        try:
            _set_update_progress("downloading", 0, f"连接下载源（{label}）…")
            final, total, status = _resolve_download(cand_url, use_proxy, timeout=15.0)
            if total <= 0:
                raise RuntimeError("无法获取文件大小")
            # 不因 API 元数据里的旧大小直接拒绝：GitHub Actions 可能刚好覆盖了
            # 同名资产（API 摘要缓存最长 60 秒），最终以 SHA-256 与官方 .sha256
            # 资产复核为准。
            if status == 206:
                _fetch_parallel(final, use_proxy, total, dest)
            else:
                _fetch_single(cand_url, use_proxy, total, dest)
            _set_update_progress("verifying", 100, "校验 SHA-256…")
            digest = hashlib.sha256()
            with open(dest, "rb") as fh:
                for block in iter(lambda: fh.read(1024 * 1024), b""):
                    digest.update(block)
            got = digest.hexdigest().lower()
            if got != expected_sha:
                # CI/发布流程刚替换资产时 API 摘要可能滞后；用官方 .sha256
                # 资产或重新拉取一次最新元数据确认。
                fresh = _fetch_sha256_asset(info)
                if not (fresh and got == fresh):
                    try:
                        refreshed = check_for_update()
                    except Exception:
                        refreshed = {}
                    fresh2 = str(refreshed.get("zip_sha256") or "").lower()
                    fresh = fresh2 if (refreshed.get("ok") and fresh2 and got == fresh2) else ""
                if not (fresh and got == fresh):
                    raise RuntimeError(f"SHA-256 不一致（{got[:12]}…）")
                expected_sha = fresh
            _set_update_progress("extracting", 100, "解压更新包…")
            staging = work_dir / "staging"
            if staging.exists():
                shutil.rmtree(staging, ignore_errors=True)
            staging.mkdir(parents=True, exist_ok=True)
            _extract_zip_safe(dest, staging)
            for required in ("MLIAssistant.exe", "MLIPackTool.exe"):
                p = staging / required
                if not p.is_file() or p.stat().st_size < 100000:
                    raise RuntimeError(f"更新包缺少 {required}")
            return staging
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{label}：{exc}")
            for p in dest.parent.glob(dest.name + "*"):
                try:
                    p.unlink()
                except OSError:
                    pass
            continue
    raise RuntimeError("；".join(errors[-3:]) if errors else "下载失败")


def _ps_quote(value: Any) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def _write_updater_script(staging: Path, install_dir: Path, work_dir: Path) -> Path:
    script = work_dir / "apply_update.ps1"
    log_path = work_dir / "update.log"
    exe_path = install_dir / "MLIAssistant.exe"
    lines = [
        "$ErrorActionPreference = 'Stop'",
        f"$src = {_ps_quote(staging)}",
        f"$dst = {_ps_quote(install_dir)}",
        f"$exe = {_ps_quote(exe_path)}",
        f"$log = {_ps_quote(log_path)}",
        "function Log($m){ try { Add-Content -LiteralPath $log -Value ((Get-Date).ToString('yyyy-MM-dd HH:mm:ss') + ' ' + $m) -Encoding UTF8 } catch {} }",
        "try {",
        "  Log 'waiting for old process to exit'",
        "  $deadline = (Get-Date).AddSeconds(45)",
        "  while ((Get-Date) -lt $deadline) {",
        "    $unlocked = $false",
        "    try { $fs = [IO.File]::Open($exe,'Open','ReadWrite','None'); $fs.Close(); $unlocked = $true } catch { $unlocked = $false }",
        "    $running = @(Get-Process -Name 'MLIAssistant' -ErrorAction SilentlyContinue)",
        "    if ($unlocked -and $running.Count -eq 0) { break }",
        "    Start-Sleep -Milliseconds 500",
        "  }",
        "  Start-Sleep -Milliseconds 1500",
        "  Log 'copying new files'",
        "  Get-ChildItem -LiteralPath $src -Recurse -File | ForEach-Object {",
        "    $rel = $_.FullName.Substring($src.Length).TrimStart('\\')",
        "    $target = Join-Path $dst $rel",
        "    $dir = Split-Path -Parent $target",
        "    if (-not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Force -Path $dir | Out-Null }",
        "    for ($i = 0; $i -lt 10; $i++) {",
        "      try { Copy-Item -LiteralPath $_.FullName -Destination $target -Force; break } catch { if ($i -eq 9) { throw }; Start-Sleep -Milliseconds 500 }",
        "    }",
        "  }",
        "  Log 'starting updated assistant'",
        "  $p = Start-Process -FilePath $exe -WorkingDirectory $dst -PassThru",
        "  Start-Sleep -Seconds 2",
        "  if ($p.HasExited) {",
        "    Log ('first start exited code ' + $p.ExitCode + '; retrying in 2s')",
        "    Start-Sleep -Seconds 2",
        "    Start-Process -FilePath $exe -WorkingDirectory $dst | Out-Null",
        "  }",
        "  try { Remove-Item -LiteralPath $src -Recurse -Force } catch {}",
        "  Log 'update applied'",
        "} catch {",
        "  Log ('FAILED: ' + $_.Exception.Message)",
        "  try { Start-Process -FilePath $exe -WorkingDirectory $dst } catch {}",
        "}",
    ]
    script.write_text("\r\n".join(lines) + "\r\n", encoding="utf-8-sig")
    return script


def start_update_install() -> dict[str, Any]:
    """面板点“自动更新并重启”时调用：后台下载/校验/替换/重启。"""
    if not _UPDATE_APPLY_LOCK.acquire(blocking=False):
        return {"ok": False, "error": "更新正在进行中"}
    STATE["update_install_running"] = True
    _set_update_progress("starting", 0, "检查最新版本…")

    def worker() -> None:
        try:
            info = update_check_and_store()
            if not (info.get("ok") and info.get("has_update")):
                raise RuntimeError(str(info.get("error") or "当前已是最新版本"))
            latest = str(info.get("latest") or "")
            log_line(f"开始自动更新：v{info.get('current')} → v{latest}")
            base_dir = update_dir()
            for child in base_dir.iterdir():
                if child.is_dir() and child.name.startswith("v") and child.name != f"v{latest}":
                    shutil.rmtree(child, ignore_errors=True)
            work_dir = base_dir / f"v{latest}"
            if work_dir.exists():
                shutil.rmtree(work_dir, ignore_errors=True)
            work_dir.mkdir(parents=True, exist_ok=True)
            staging = _download_and_verify_update(info, work_dir)
            script = _write_updater_script(staging, TOOLS_DIR, work_dir)
            _set_update_progress("applying", 100, "正在替换并重启助手…")
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | \
                getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            subprocess.Popen(
                ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
                 "-WindowStyle", "Hidden", "-File", str(script)],
                creationflags=flags, close_fds=True,
                cwd=str(work_dir))
            log_line(f"更新包已下载并校验完成，准备替换并重启到 v{latest}")
            time.sleep(0.8)
            STATE["stop_requested"] = True

            def _close_window() -> None:
                time.sleep(0.6)
                win = _MAIN_WINDOW
                if win is not None:
                    try:
                        win.destroy()
                    except Exception:
                        pass

            threading.Thread(target=_close_window, daemon=True).start()
        except Exception as exc:  # noqa: BLE001
            _set_update_progress("error", 0, "", error=str(exc))
            log_line(f"自动更新失败：{exc}")
        finally:
            STATE["update_install_running"] = False
            try:
                _UPDATE_APPLY_LOCK.release()
            except RuntimeError:
                pass

    threading.Thread(target=worker, daemon=True).start()
    return {"ok": True, "message": "开始下载更新，完成后会自动重启助手"}


_game_dir: Path | None = None


def game_dir() -> Path:
    """The game install directory (explicit --game-dir -> env -> Steam libraries)."""
    global _game_dir
    if _game_dir is None:
        try:
            _game_dir = find_game_dir()
        except GameDirNotFound as exc:
            raise SystemExit(str(exc)) from exc
    return _game_dir


def pck_path() -> Path:
    return game_dir() / PCK_NAME


def pck_backup() -> Path:
    return game_dir() / (PCK_NAME + ".bak")


# ------------------------------------------------------------ achievements

BONUS_FALLBACK = {
    "damage": "伤害",
    "health": "生命",
    "defense": "防御",
    "movement_speed": "移动速度",
    "shield_percent": "护盾",
    "healthy_target_damage_bonus": "对高生命值敌人的伤害",
    "wounded_target_damage_bonus": "对受伤敌人的伤害",
    "critical_damage": "暴击伤害",
    "pet_healing": "宠物治疗",
}

_ACH_META: dict[str, Any] | None = None


def _zh(value: Any) -> str:
    if isinstance(value, list) and len(value) > 2 and value[2]:
        return str(value[2])
    if isinstance(value, list) and value:
        return str(value[0])
    if isinstance(value, str):
        return value
    return ""


def _fmt_num(value: Any) -> str:
    try:
        fv = float(value)
    except (TypeError, ValueError):
        return str(value)
    return str(int(fv)) if fv == int(fv) else ("%g" % fv)


def _achievement_requirement(ui: dict[str, str], metric: str,
                             target: Any) -> str:
    simple = ("level", "ascension", "floor", "species", "trophies", "kills",
              "rank", "arena", "wins", "rare", "epic", "legend", "mythic",
              "mounts", "mountlevel", "rareset", "epicset")
    if metric in simple and ui.get(metric):
        template = ui[metric]
        try:
            return template % int(float(target))
        except (TypeError, ValueError):
            return template
    if metric == "maxepic":
        return ui.get("maxepic") or "史诗宠物满级"
    if metric == "gear":
        mapping = {
            "1": ui.get("gear1") or "全套传说装备",
            "2": ui.get("gear2") or "全套卓越装备",
            "3": ui.get("gear3") or "全套神话装备",
            "4": ui.get("gear4") or "全套卓越神话装备",
        }
        return mapping.get(_fmt_num(target)) or "全套高品质装备"
    if metric == "rush":
        return ui.get("rush") or "60秒内通关任一噩梦关卡"
    if metric.startswith("stage") and metric[5:].isdigit():
        return "通关难度%s第%s关" % (int(metric[5:]) + 1, _fmt_num(target))
    return "%s ≥ %s" % (metric, _fmt_num(target))


def _format_bonus(bonus: dict[str, Any], gallery: dict[str, str]) -> str:
    parts = []
    for key in sorted(bonus or {}):
        label = gallery.get(key) or BONUS_FALLBACK.get(key, key)
        value = bonus[key]
        try:
            fv = float(value)
            parts.append("%s +%g%%" % (label, fv))
        except (TypeError, ValueError):
            parts.append("%s +%s" % (label, value))
    return " / ".join(parts)


def achievement_metadata() -> dict[str, Any]:
    """Load achievement titles / Steam list / Chinese labels from the game pck.

    The game keeps these in data/achievement-titles.json, data/achievements.json
    and localization/*.json; reading them from the pack (instead of hard-coding)
    keeps the panel and auto-claim in sync when the game adds new titles.
    """
    global _ACH_META
    if _ACH_META is not None:
        return _ACH_META
    base: dict[str, Any] = {"titles": {}, "groups": [], "steam": [],
                            "gallery": {}, "error": ""}
    try:
        import mli_pck_patch as _pck
        files = _pck.read_pck_files(str(pck_path()), [
            "data/achievement-titles.json",
            "localization/achievement-titles.json",
            "localization/title-gallery.json",
            "data/achievements.json",
        ])
        raw_titles = json.loads(files["data/achievement-titles.json"].decode("utf-8"))
        raw_ui = json.loads(files["localization/achievement-titles.json"].decode("utf-8"))
        raw_gallery = json.loads(files["localization/title-gallery.json"].decode("utf-8"))
        raw_steam = json.loads(files["data/achievements.json"].decode("utf-8"))
        ui = {str(k): _zh(v) for k, v in raw_ui.items()}
        gallery = {str(k): _zh(v) for k, v in raw_gallery.items()}
        groups = [{"key": g, "name": ui.get(g) or g}
                  for g in ("hero", "campaign", "pit", "collection")]
        titles: dict[str, dict[str, Any]] = {}
        for tid, row in raw_titles.items():
            if not isinstance(row, dict):
                continue
            group = str(row.get("group", ""))
            if group and not any(x["key"] == group for x in groups):
                groups.append({"key": group, "name": ui.get(group) or group})
            metric = str(row.get("metric", ""))
            target = row.get("target", 0)
            bonus = row.get("bonus") if isinstance(row.get("bonus"), dict) else {}
            names = row.get("names") or []
            titles[str(tid)] = {
                "id": str(tid),
                "name": _zh(names) or str(tid),
                "group": group,
                "group_name": ui.get(group) or group,
                "metric": metric,
                "target": target,
                "grade": int(row.get("grade") or 1),
                "bonus": bonus,
                "bonus_text": _format_bonus(bonus, gallery),
                "requirement": _achievement_requirement(ui, metric, target),
            }
        steam = []
        for row in raw_steam.get("achievements", []) if isinstance(raw_steam, dict) else []:
            if isinstance(row, dict) and row.get("id"):
                steam.append({
                    "id": str(row["id"]),
                    "name": str(row.get("name") or row["id"]),
                    "desc": str(row.get("description") or ""),
                })
        base.update({"titles": titles, "groups": groups, "steam": steam,
                     "gallery": gallery})
    except BaseException as exc:
        base["error"] = str(exc)
    _ACH_META = base
    return base


def build_achievement_state(progress: dict[str, Any], owned_ids: list[Any],
                            bonuses: dict[str, Any],
                            steam_progress: dict[str, Any],
                            pending_id: str = "") -> dict[str, Any]:
    """Merge live game achievement progress with the title definitions."""
    meta = achievement_metadata()
    if meta.get("error"):
        return {"available": False, "error": meta.get("error")}
    progress = progress if isinstance(progress, dict) else {}
    bonuses = bonuses if isinstance(bonuses, dict) else {}
    steam_progress = steam_progress if isinstance(steam_progress, dict) else {}
    owned = {str(x) for x in (owned_ids or [])}
    titles_out: list[dict[str, Any]] = []
    claimable: list[dict[str, Any]] = []
    groups_out = {g["key"]: {"key": g["key"], "name": g["name"],
                             "owned": 0, "total": 0, "claimable": 0}
                  for g in meta["groups"]}
    for tid, row in meta["titles"].items():
        try:
            cur = float(progress.get(row["metric"], 0) or 0)
        except (TypeError, ValueError):
            cur = 0.0
        try:
            target = float(row["target"])
        except (TypeError, ValueError):
            target = 0.0
        reached = target > 0 and cur >= target
        claimed = tid in owned
        ready = bool(reached and not claimed)
        if claimed:
            status = "claimed"
        elif ready:
            status = "ready"
        else:
            status = "locked"
        percent = 0.0 if target <= 0 else max(0.0, min(100.0, cur / target * 100.0))
        item = {
            "id": tid,
            "name": row["name"],
            "group": row["group"],
            "group_name": row["group_name"],
            "metric": row["metric"],
            "cur": cur,
            "cur_text": _fmt_num(cur),
            "target": target,
            "target_text": _fmt_num(row["target"]),
            "percent": round(percent, 1),
            "requirement": row["requirement"],
            "bonus_text": row["bonus_text"],
            "grade": row["grade"],
            "state": status,
            "pending": tid == pending_id,
        }
        titles_out.append(item)
        grp = groups_out.setdefault(row["group"], {
            "key": row["group"], "name": row["group_name"],
            "owned": 0, "total": 0, "claimable": 0})
        grp["total"] += 1
        if claimed:
            grp["owned"] += 1
        elif ready:
            grp["claimable"] += 1
            claimable.append({
                "id": tid, "name": row["name"], "group": row["group"],
                "group_name": row["group_name"], "requirement": row["requirement"],
                "bonus_text": row["bonus_text"], "grade": row["grade"],
            })
    owned_count = sum(1 for t in titles_out if t["state"] == "claimed")
    group_list = list(groups_out.values())
    in_progress = sorted(
        (t for t in titles_out if t["state"] == "locked"),
        key=lambda t: t["percent"], reverse=True)[:12]
    steam_items: list[dict[str, Any]] = []
    meta_steam = meta.get("steam") or []
    if meta_steam:
        for row in meta_steam:
            steam_items.append({"id": row["id"], "name": row["name"],
                                "desc": row["desc"],
                                "done": bool(steam_progress.get(row["id"]))})
    else:
        for aid, done in steam_progress.items():
            steam_items.append({"id": str(aid), "name": str(aid), "desc": "",
                                "done": bool(done)})
    steam_items.sort(key=lambda x: (x["done"], x["name"]))
    steam_done = sum(1 for x in steam_items if x["done"])
    return {
        "available": True,
        "total": len(titles_out),
        "owned": owned_count,
        "titles": titles_out,
        "claimable": claimable,
        "groups": group_list,
        "in_progress": in_progress,
        "bonuses": bonuses,
        "bonuses_text": _format_bonus(bonuses, meta.get("gallery") or {}) or "—",
        "steam": {"done": steam_done, "total": len(steam_items),
                  "items": steam_items},
        "pending": pending_id,
        "updated_at": time.time(),
    }


_MUSEUM_ORDERS: dict[str, Any] | None = None


def museum_orders_meta() -> dict[str, Any]:
    """Load museum order requirements from the game pck (cached)."""
    global _MUSEUM_ORDERS
    if _MUSEUM_ORDERS is not None:
        return _MUSEUM_ORDERS
    orders: dict[str, Any] = {}
    try:
        import mli_pck_patch as _pck
        files = _pck.read_pck_files(str(pck_path()), ["data/museum-orders.json"])
        data = json.loads(files["data/museum-orders.json"].decode("utf-8"))
        raw = data.get("orders") if isinstance(data, dict) else data
        if isinstance(raw, list):
            orders = {str(o.get("id")): o for o in raw
                      if isinstance(o, dict) and o.get("id")}
        elif isinstance(raw, dict):
            orders = raw
    except BaseException:
        orders = {}
    _MUSEUM_ORDERS = orders
    return orders


RARITY_ORDER = {"Common": 0, "Uncommon": 1, "Rare": 2, "Epic": 3, "Legendary": 4, "Excellent": 5}

DEFAULT_RULES: dict[str, Any] = {
    "host": "127.0.0.1",
    "port": 8766,
    "rarity_cap": "Common",
    "keep_rarity": "Epic",       # 这一档及以上永不分解（传奇级必须留着）
    "respect_loot_filter": True, # True=只分解游戏筛选说「分解」的；False=只看稀有度上限
    "interval_seconds": 5,
    "batch_size": 10,
    "trigger": "occupancy",   # occupancy | bag_full | always
    "occupancy_threshold": 0.8,   # 背包+仓库占用率阈值
    "auto": True,
    "auto_enter": True,      # 角色未加载时自动点游戏自己的「进入世界」
    "auto_equip": True,      # 自动换上战斗力更高的装备
    "auto_equip_storage": True,   # 仓库里（背包满时掉落溢出）有更好的装备也取出来换
    "storage_equip_interval_seconds": 60,  # 扫描仓库装备的间隔
    "auto_guild_claim": True,     # 公会契约完成后自动领取，并自动解 Guild Seal 验证
    "auto_guild_task": True,      # 自动识别“在指定关卡击杀”类公会契约并前往对应关卡完成
    "auto_guild_reroll_cursed": True,  # 遇到需要诅咒关卡的公会委托时用每日免费次数自动更换
    "auto_museum": False,    # 自动点亮（当前游戏版本服务端未落地，默认关）
    "museum_reserve_orders": 1,   # 没有博物馆捐赠契约时，至少留几个可捐展品不点亮（留给公会契约；0=不留）
    "auto_museum_upgrade": False,  # 自动强化到门槛再点亮（要花钱，默认关）
    "museum_upgrade_max_gold": 50000,   # 每轮强化预算（金币）
    "museum_upgrade_max_stones": 60,    # 每轮强化预算（石头）
    "museum_upgrade_max_items": 1,      # 每轮最多强化几个展品
    "equip_min_gain": 0.0,   # 至少提升多少战力才换
    "equip_smart": True,     # 按当前角色总属性评估 DPS/EHP，综合更优就换（关闭则退回只看战力）
    "equip_power_tolerance_pct": 0.0,   # 旧版智能换装允许的战力回撤比例（兼容保留）
    "equip_eval_dps_weight": 0.75,        # DPS/EHP 综合评分里 DPS 权重
    "equip_eval_ehp_weight": 0.25,        # DPS/EHP 综合评分里 EHP 权重
    "equip_eval_min_score_gain_pct": 1.0, # 综合评分至少提升多少 % 才换
    "equip_eval_min_dps_ratio": 0.98,     # 换装后 DPS 不低于当前的比例
    "equip_eval_min_ehp_ratio": 0.85,     # 换装后 EHP 不低于当前的比例
    "equip_eval_interval_seconds": 60,    # 重新扫描背包/仓库装备的间隔
    "equip_eval_enemy_defense": 6000.0,   # 评估破甲时参考的敌人防御（当前关卡 7 约 6094）
    "auto_sell": True,       # 自动出售普通级装备卖钱（背包 + 仓库）
    "auto_clean_storage": True,  # 占用高时把仓库里低稀有度旧装备取出卖给商店腾出仓库
    "sell_rarity": "Common", # 出售到这一档（含）：默认只卖普通（Common）
    "sell_interval_seconds": 20,  # 背包里可卖装备的检查间隔
    "auto_sell_excess_materials": True,  # 背包紧张时卖多余锻造石腾格子
    "material_keep_common": 1000,   # 背包里保留的普通锻造石数量（10 组 × 100）
    "material_keep_uncommon": 300,  # 背包里保留的罕见锻造石数量
    "material_keep_rare": 100,      # 背包里保留的稀有锻造石数量
    "auto_stage": True,      # 自动推图 / 阵亡后回退
    "defeat_back_after": 3,  # 连续阵亡几次后回退一图
    "push_stall_minutes": 3,      # 本关击杀数多久没涨就判定卡住
    "push_retry_minutes": 120,     # 回退挂机后多久再试推图（默认 2 小时）
    "push_retry_power_gain": 0.03, # 战力涨这么多就提前再试（3%）
    "lock_stage": 0,         # >0 时锁定刷这一关
    "xp_farm_stage": 0,      # >0 时冷却期/挂机改刷这一关（xp-bench 选出）；0=最高已通关
    "auto_xp_bench": False,  # 等级/战力明显变化后自动重跑 xp-bench 并应用最优关
    "xp_bench_seconds": 20,  # 自动重测时每关采样秒数
    "auto_hunt": True,       # 冷却挂机时自动去能推进狩猎图鉴物种升阶的关卡刷怪
    "auto_difficulty": True, # 当前难度通关 107 且更高难度已解锁时自动切换难度
    "gold_priority": False,  # 刷金币优先：跳过推图/首领巡回，持续刷金币效率最高的关卡
    "gold_farm_stage": 0,    # 金币优先模式挂机关卡（gold-bench 实测选出）
    "gold_bench_seconds": 20,  # 自动金币关实测每关采样秒数
    "auto_ascend": False,    # 等级封顶且金币/飞升石足够时自动回城飞升（走游戏自带飞升流程）
    "auto_guild_upgrade": True,  # 用公会代币把已解锁的永久能力升级点满
    "guild_upgrade_interval_seconds": 60,  # 检查公会能力升级的间隔
    "auto_mail_claim": True,     # 定期刷新邮箱并领取未领邮件（公会契约阶段奖励等）
    "mail_check_interval_seconds": 180,    # 检查/领取邮箱的间隔
    "auto_claim_achievements": True,  # 成就称号达成条件后自动领取（永久叠加属性加成）
    "achievement_check_interval_seconds": 60,  # 成就进度与领取检查间隔
    "auto_pvp": True,        # 每日 PvP 斗兽场：自动消耗入场券挑最弱对手对决并领取结算
    "pvp_interval_seconds": 900,  # 自动 PvP 检查间隔
    "auto_start_game": True, # 游戏没开就自动启动
    "restart_game": True,    # 游戏崩了自动重启
    "auto_open_panel": False,  # run 模式是否自动打开浏览器面板（双击 exe 走原生窗口，不需要浏览器）
}

HUNT_SPECIES_NAMES: dict[str, str] = {
    "alpha_boar": "Tuskcrown Boar",
    "ancrail": "Aetherstone Sentinel",
    "aristider": "Glacierclub Brute",
    "ascuash": "Obsidian Emberling",
    "averaska": "Frostwing Raptor",
    "blue_slime": "Dewdrop Slime",
    "blue_slime_76": "Dewdrop Slime",
    "blue_slime_roots": "Dewdrop Slime",
    "boar": "Bristleback Boar",
    "boreal_serpent": "Aurorafang Serpent",
    "bragmar": "Magmaeye Brute",
    "cenizar": "Cinderveil Wraith",
    "cheeorn": "Stormhorn Ram",
    "corzarraiz": "Rootcrown Stag",
    "crabgerlo": "Abyssclaw Crab",
    "crimson_spider": "Bloodsilk Spider",
    "croker": "Ironjaw Crocodile",
    "cursed_bee": "Hexsting Wasp",
    "cyclops": "One-Eye Ravager",
    "dark_snow_wolf": "Duskfrost Wolf",
    "dobberus": "Twinfang Hellhound",
    "drankanto": "Ashenwing Tyrant",
    "elemtice": "Winterheart Colossus",
    "ent": "Oldbark Guardian",
    "enthree": "Hollowheart Elder",
    "escarabroble": "Oakshield Beetle",
    "esporon": "Blightcap Shroom",
    "farolin": "Wispflame Lantern",
    "forest_shark": "Briarfin Devourer",
    "forest_shark_minion": "Briarfin Pup",
    "forest_tarantula": "Mossfang Tarantula",
    "frost_mantis": "Rimescythe Mantis",
    "ghoul": "Gravefeast Ghoul",
    "giant_bat": "Nightveil Bat",
    "giant_earthworm": "Earthmaw Worm",
    "giant_earthworm_desert": "Sandcoil Worm",
    "giant_earthworm_guard": "Ironcoil Worm",
    "giant_earthworm_roots": "Rootcoil Worm",
    "goblin": "Scrapblade Goblin",
    "goblin_elite": "Ironfang Chieftain",
    "great_guard": "Elderwood Warden",
    "green_slime": "Mossdrop Slime",
    "green_slime_76": "Mossdrop Slime",
    "green_slime_roots": "Mossdrop Slime",
    "grey_rat": "Dusktail Rat",
    "gussnar": "Dunemaw Burrower",
    "ice_bastion": "Frostshell Bastion",
    "king_cobra": "Dunecrown Cobra",
    "king_cobra_small": "Dunecrown Hatchling",
    "latroger": "Mossjaw Salamander",
    "mamoohresth": "Rimehorn Mammoth",
    "mantle": "Wraithfin Ray",
    "marquesa": "Silkwing Moth",
    "mini_stone_golem": "Runestone Golem",
    "molelopo": "Sporeclaw Mole",
    "mutant_bee": "Blightwing Wasp",
    "mutant_wolf": "Blightfang Wolf",
    "mutant_wolf_guard": "Blightfang Wolf",
    "obeliceks": "Frostspire Overlord",
    "peekee": "Needlethorn Cactus",
    "purple_slime": "Amethyst Slime",
    "purple_slime_76": "Amethyst Slime",
    "purple_slime_roots": "Amethyst Slime",
    "purple_slime_small": "Amethyst Droplet",
    "purple_slime_small_76": "Amethyst Droplet",
    "rey_slime": "Gelcrown Monarch",
    "rey_slime_purple": "Royal Amethyst Slime",
    "rey_slime_small": "Royal Amethyst Droplet",
    "rocke": "Stonegaze Cyclops",
    "sandstorm": "Dunewind Revenant",
    "scoripion": "Azuresting Scorpion",
    "skeleton": "Bonebound Warrior",
    "skeleton_archer": "Bonebound Archer",
    "snow_gorilla": "Frostknuckle Ape",
    "snuling": "Snowstone Hurler",
    "spider": "Venomfang Spider",
    "spiderest": "Jadeweb Matriarch",
    "spiderest_hatchling": "Jadeweb Hatchling",
    "theembr": "Embercore Brazier",
    "troll": "Boulderhide Troll",
    "warg": "Bloodfang Warg",
    "young_orc": "Ironhide Whelp",
    "zombie": "Rotwalker",
}


CURRENT_AUTO: Any = None  # 当前正在运行的 Automation 实例（面板暂停时用它中止重测子进程）

# 运行时状态（面板与自动化共享）
STATE: dict[str, Any] = {
    "rules": {},
    "connected": False,
    "loaded": False,
    "status": {},
    "gear": [],
    "stage": {},
    "bag": [],
    "events": [],
    "last_error": "",
    "started_at": time.time(),
    "game_running": False,
    "automation": True,
    "restarts": 0,
    "achievements": {},
    "achievement_pending": "",
}


# ------------------------------------------------------------------ paths

APP_DIR_NAME = "MiniLegendsIdleAssistant"
# pre-release builds used a Chinese folder name; copy it over once so an
# existing user keeps their rules and logs after upgrading
LEGACY_DIR_NAMES = ("MiniLegendsIdle助手",)

_data_root_cache: Path | None = None


def data_root() -> Path:
    global _data_root_cache
    if _data_root_cache is not None:
        return _data_root_cache
    override = os.environ.get("MLI_ASSISTANT_DATA_DIR")
    if override:
        _data_root_cache = Path(override).expanduser().resolve()
        return _data_root_cache
    local = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
    root = local / APP_DIR_NAME
    if not root.exists():
        # only the rules travel: crash dumps and logs from the old folder are
        # debugging leftovers, not something a new install should inherit
        for legacy_name in LEGACY_DIR_NAMES:
            legacy = local / legacy_name
            if not legacy.is_dir():
                continue
            try:
                (root / "config").mkdir(parents=True, exist_ok=True)
                old_rules = legacy / "config" / "rules.json"
                if old_rules.is_file():
                    shutil.copy2(old_rules, root / "config" / "rules.json")
            except OSError:
                pass
            break
    _data_root_cache = root
    return root


def rules_file() -> Path:
    return data_root() / "config" / "rules.json"


def runtime_dir() -> Path:
    return data_root() / "data" / "runtime"


def log_file() -> Path:
    return runtime_dir() / "assistant.log"


def load_rules() -> dict[str, Any]:
    rules = dict(DEFAULT_RULES)
    path = rules_file()
    if path.exists():
        try:
            rules.update(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            pass
    return rules


def save_rules(rules: dict[str, Any]) -> None:
    path = rules_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(rules, ensure_ascii=False, indent=2), encoding="utf-8")


def xp_bench_meta_file() -> Path:
    return runtime_dir() / "xp_bench_meta.json"


def load_xp_bench_meta() -> dict[str, Any]:
    try:
        data = json.loads(xp_bench_meta_file().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def gold_bench_meta_file() -> Path:
    return runtime_dir() / "gold_bench_meta.json"


def load_gold_bench_meta() -> dict[str, Any]:
    try:
        data = json.loads(gold_bench_meta_file().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def panel_icons_dir() -> Path:
    """物品图标图集目录（打包版优先用 exe 内置资源，其次同级 assets，最后运行时目录）。"""
    candidates: list[Path] = []
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", "")
        if meipass:
            candidates.append(Path(meipass) / "assets" / "panel_icons")
        base = Path(sys.executable).resolve().parent
    else:
        base = Path(__file__).resolve().parent
    candidates.append(base / "assets" / "panel_icons")
    candidates.append(runtime_dir() / "panel_icons")
    for cand in candidates:
        if (cand / "tiles.json").is_file() and (cand / "material_tiles.json").is_file():
            return cand
    return candidates[0]


def difficulty_state_file() -> Path:
    return runtime_dir() / "difficulty_state.json"


def load_saved_difficulty() -> int | None:
    try:
        data = json.loads(difficulty_state_file().read_text(encoding="utf-8"))
        return int(data.get("difficulty"))
    except (OSError, ValueError, TypeError):
        return None


def save_difficulty(diff: int) -> None:
    try:
        path = difficulty_state_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"difficulty": int(diff), "at": time.time()}),
                        encoding="utf-8")
    except OSError:
        pass


def hunting_rosters_file() -> Path:
    return runtime_dir() / "hunting_rosters.json"


def load_hunting_rosters() -> dict[int, dict[str, int]]:
    """关卡 -> 刷怪物种构成（{stage: {species: 数量}}），供自动狩猎选关。"""
    try:
        data = json.loads(hunting_rosters_file().read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return {}
    raw = data.get("rosters") if isinstance(data, dict) and isinstance(data.get("rosters"), dict) else data
    out: dict[int, dict[str, int]] = {}
    if isinstance(raw, dict):
        for k, v in raw.items():
            try:
                stage = int(k)
            except (TypeError, ValueError):
                continue
            if isinstance(v, dict):
                comp: dict[str, int] = {}
                for sp, n in v.items():
                    try:
                        comp[str(sp)] = int(float(n))
                    except (TypeError, ValueError):
                        continue
                if comp:
                    out[stage] = comp
    return out


def save_hunting_rosters(rosters: dict[int, dict[str, int]]) -> None:
    try:
        path = hunting_rosters_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"rosters": {str(k): v for k, v in rosters.items()}},
                                   ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


def museum_bad_orders_file() -> Path:
    return runtime_dir() / "museum_bad_orders.json"


def load_museum_bad_orders() -> dict[str, float]:
    """已确认服务器不认的博物馆展品冷却（跨重启保留，避免恢复/重启后又逐个等 12 秒）。"""
    try:
        data = json.loads(museum_bad_orders_file().read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return {}
    now = time.time()
    out: dict[str, float] = {}
    if isinstance(data, dict):
        for k, v in data.items():
            try:
                exp = float(v)
            except (TypeError, ValueError):
                continue
            if exp > now:
                out[str(k)] = exp
    return out


def save_museum_bad_orders(bad: dict[str, float]) -> None:
    now = time.time()
    try:
        path = museum_bad_orders_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({k: v for k, v in bad.items() if v > now},
                                   ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


def user_pause_file() -> Path:
    return runtime_dir() / "user_pause.flag"


def mark_user_paused(paused: bool) -> None:
    """记录用户手动暂停（面板按钮），避免经验重测子进程结束后擅自恢复。"""
    try:
        path = user_pause_file()
        if paused:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("1", encoding="utf-8")
        elif path.exists():
            path.unlink()
    except OSError:
        pass


def user_paused() -> bool:
    return user_pause_file().exists()


def push_retry_file() -> Path:
    return runtime_dir() / "push_retry.json"


def load_push_retry() -> tuple[float, float]:
    """上次回退挂机排的下次推图时间和当时的战力；助手重启后继续生效。"""
    try:
        data = json.loads(push_retry_file().read_text(encoding="utf-8"))
        return (float(data.get("next_push_at", 0.0)),
                float(data.get("power", 0.0) or 0.0))
    except (OSError, ValueError, TypeError):
        return 0.0, 0.0


def save_push_retry(next_push_at: float, power: float | None = None) -> None:
    try:
        path = push_retry_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        if power is None:
            power = load_push_retry()[1]
        path.write_text(json.dumps({"next_push_at": next_push_at, "power": power}),
                        encoding="utf-8")
    except OSError:
        pass


def log_line(message: str) -> None:
    stamp = datetime.now().strftime("%H:%M:%S")
    line = f"[{stamp}] {message}"
    print(line, flush=True)
    events = STATE["events"]
    events.append(line)
    if len(events) > 400:
        del events[:-400]
    try:
        path = log_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")
    except OSError:
        pass


# ----------------------------------------------------------------- bridge

class BridgeError(RuntimeError):
    pass


class Bridge:
    """Thin line-JSON client for the in-game bridge."""

    def __init__(self, host: str = "127.0.0.1", port: int = 8766, timeout: float = 8.0):
        self.host = host
        self.port = port
        self.timeout = timeout
        self._sock: socket.socket | None = None
        self._buf = b""

    def connect(self) -> None:
        self.close()
        try:
            self._sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
        except OSError as exc:
            raise BridgeError(
                f"连不上游戏内 bridge（{self.host}:{self.port}）：{exc}；游戏是否已启动并已注入？"
            ) from exc
        self._sock.settimeout(self.timeout)

    def close(self) -> None:
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None

    def call(self, cmd: str, **kwargs: Any) -> dict[str, Any]:
        if self._sock is None:
            self.connect()
        assert self._sock is not None
        payload = {"cmd": cmd}
        payload.update(kwargs)
        try:
            self._sock.sendall((json.dumps(payload) + "\n").encode("utf-8"))
        except OSError as exc:
            raise BridgeError(f"发送失败：{exc}") from exc
        while b"\n" not in self._buf:
            try:
                chunk = self._sock.recv(65536)
            except OSError as exc:
                raise BridgeError(f"接收失败：{exc}") from exc
            if not chunk:
                raise BridgeError("bridge 已断开")
            self._buf += chunk
        line, self._buf = self._buf.split(b"\n", 1)
        try:
            return json.loads(line.decode("utf-8"))
        except ValueError as exc:
            raise BridgeError(f"bridge 返回的不是合法 JSON：{exc}") from exc


# ---------------------------------------------------------------- helpers

def open_bridge(rules: dict[str, Any]) -> Bridge:
    bridge = Bridge(rules["host"], int(rules["port"]))
    bridge.connect()
    return bridge


_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _run_hidden(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
    """隐藏窗口地跑系统命令，避免无控制台 exe 里闪出 cmd 窗口。"""
    kwargs.setdefault("creationflags", _NO_WINDOW)
    return subprocess.run(cmd, **kwargs)  # type: ignore[call-overload]


def game_running() -> bool:
    try:
        out = _run_hidden(["tasklist", "/FI", f"IMAGENAME eq {GAME_EXE}"],
                          capture_output=True, text=True).stdout
        return GAME_EXE.lower() in out.lower()
    except OSError:
        return False


def launch_game() -> bool:
    try:
        os.startfile(STEAM_URI)  # type: ignore[attr-defined]
        return True
    except Exception:
        try:
            _run_hidden(["cmd", "/c", "start", "", STEAM_URI], capture_output=True)
            return True
        except Exception:
            return False


def kill_game() -> None:
    try:
        _run_hidden(["taskkill", "/F", "/IM", GAME_EXE], capture_output=True)
    except OSError:
        pass
    clear_crash_reports()


def game_logs_dir() -> Path:
    return Path(os.environ.get("APPDATA", "")) / "Reysher Games" / "Mini Legends Idle" / "logs"


def clear_crash_reports() -> int:
    """Remove the game's pending diagnostic reports.

    The game has two independent "send us a report" prompts, and both are
    re-offered on every launch until they are answered or deleted:

      * previous session closed uncleanly -> logs/crash-*.txt
      * engine native error               -> logs/native/<version>/native-*.txt
        ("The game recorded a native error. Send N technical report(s)")

    An unattended session would otherwise stare at the same dialog forever.
    We keep a copy in our own data dir (the player can still send it by hand)
    and remove the game's copy so the next launch starts clean.
    """
    logs = game_logs_dir()
    removed = 0

    keep = runtime_dir() / "crash"
    try:
        keep.mkdir(parents=True, exist_ok=True)
        for report in logs.glob("crash-*.txt"):
            try:
                (keep / report.name).write_bytes(report.read_bytes())
                report.unlink()
                removed += 1
            except OSError:
                pass
    except OSError:
        pass

    native_root = logs / "native"
    keep_native = runtime_dir() / "native"
    try:
        if native_root.is_dir():
            for report in native_root.rglob("native-*.txt"):
                try:
                    dest = keep_native / report.relative_to(native_root)
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_bytes(report.read_bytes())
                    report.unlink()
                    removed += 1
                except (OSError, ValueError):
                    pass
    except OSError:
        pass

    if removed:
        log_line(f"已清理 {removed} 份待上报的诊断报告（副本在 {runtime_dir()}）")
    return removed


def format_status(data: dict[str, Any]) -> str:
    if not data.get("loaded"):
        return "游戏内角色尚未加载（还在大厅？）"
    occupancy = float(data.get("occupancy", 0.0))
    lines = [
        f"背包      : {data.get('bag_used')}/{data.get('bag_cap')}",
        f"仓库      : {data.get('storage_used')}/{data.get('storage_cap')}",
        f"总占用率  : {occupancy * 100:.1f}%",
        f"金币      : {data.get('gold')}",
        f"物品实例  : {data.get('instances')}",
        f"稀有度上限: {data.get('cap')}",
    ]
    materials = data.get("materials") or {}
    if materials:
        pretty = ", ".join(f"{k}={v}" for k, v in materials.items())
        lines.append(f"锻造石    : {pretty}")
    return "\n".join(lines)


def gear_suggestions(gear: list[dict[str, Any]], min_gain: float) -> list[dict[str, Any]]:
    """Slots where a bag item clearly beats the worn one.

    The delta comes from the game's own combat-power comparison, so level
    requirements, buffs and item views are already accounted for.
    """
    out = []
    for row in gear:
        cand = row.get("candidate") or {}
        if not cand:
            continue
        gain = float(row.get("gain", 0.0))
        if gain < min_gain or gain <= 0:
            continue
        out.append({
            "kind": row.get("kind"),
            "equipped_id": row.get("equipped_id"),
            "equipped_power": row.get("equipped_power"),
            "id": cand.get("id"),
            "index": cand.get("slot"),
            "power": cand.get("power"),
            "rarity": cand.get("rarity"),
            "gain": gain,
        })
    return out


def pick_candidates(candidates: list[dict[str, Any]], cap: str, limit: int,
                    keep_from: str = "Epic") -> list[int]:
    limit_rank = RARITY_ORDER.get(cap, 0)
    keep_rank = RARITY_ORDER.get(keep_from, 3)
    picked = []
    for item in candidates:
        rank = RARITY_ORDER.get(item.get("rarity", ""), 9)
        if rank > limit_rank:
            continue
        if rank >= keep_rank:          # legendary and better is never touched
            continue
        picked.append(int(item["slot"]))
        if len(picked) >= limit:
            break
    return picked


# --------------------------------------------------------------- selling

# 材料 / 消耗品不是装备，不算在“普通装备”里（普通锻造石之类不能卖商店）
NOT_EQUIPMENT_KINDS = {"", "material", "quest", "potion", "buff"}
BASE_EQUIP_SLOTS = {"weapon", "helmet", "chest", "pants", "boots", "offhand"}


def storage_gear_upgrades(bridge: Bridge, cache: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """仓库里可以提升当前战力的装备（按提升量降序）。

    背包满时游戏会把新掉落直接放进仓库，所以仓库也要参与换装判断。
    用游戏自己的 meets_equipment_level / combat_power_comparison 判定；
    比较结果按「等级+战力+当前装备+装备自身等级/强化」缓存，避免重复调用。
    """
    items = bridge.call("storage").get("items") or []
    gear = [it for it in items
            if str(it.get("kind") or "") not in NOT_EQUIPMENT_KINDS and not it.get("locked")]
    if not gear:
        return []
    inst = bridge.call("node", path="/root/HeroState", prop="item_instances").get("value") or {}
    st = bridge.call("status")
    level = int(st.get("level") or 1)
    power = float(st.get("power") or 0.0)
    equipment = bridge.call("node", path="/root/HeroState", prop="equipment").get("value") or {}
    hero = bridge.call("node", path="/root/HeroState", prop="character").get("value") or {}
    hero_cls = str(hero.get("class") or "")
    ctx = bridge.call("call", method="combat_power_context").get("result") or {}
    sig = (level, round(power), tuple(sorted((str(k), str(v)) for k, v in equipment.items())))
    out: list[dict[str, Any]] = []
    for it in gear:
        iid = str(it.get("id") or "")
        raw = inst.get(iid)
        if not isinstance(raw, dict):
            continue
        if bool(raw.get("sealed")) or not bool(raw.get("revealed", True)):
            continue
        if bool(raw.get("marketable")) or bool(raw.get("tradeable")):
            continue
        req_cls = str(raw.get("required_class") or "")
        if req_cls and req_cls != hero_cls:
            continue
        if not bool(bridge.call("call", method="meets_equipment_level",
                                args=[int(raw.get("required_level", 0) or 0)]).get("result")):
            continue
        key = (sig, str(raw.get("required_level")), str(raw.get("upgrade_level")),
               str(raw.get("forge_level")))
        cached = cache.get(iid) if cache is not None else None
        if cached and cached.get("key") == key:
            cmp_res = cached.get("cmp")
        else:
            view = bridge.call("call", method="effective_item_view", args=[raw]).get("result")
            cmp_res = bridge.call("call", method="combat_power_comparison",
                                  args=[view, ctx]).get("result")
            if cache is not None:
                cache[iid] = {"key": key, "cmp": cmp_res if isinstance(cmp_res, dict) else {}}
        if not isinstance(cmp_res, dict) or not cmp_res:
            continue
        delta = float(cmp_res.get("delta", 0) or 0)
        if delta <= 0:
            continue
        target_slot = str(cmp_res.get("slot") or raw.get("slot") or it.get("kind") or "")
        raw_slot = str(raw.get("slot") or "")
        if raw_slot.startswith("earring") and not target_slot.startswith("earring"):
            target_slot = raw_slot
        elif raw_slot.startswith("ring") and not target_slot.startswith("ring"):
            target_slot = raw_slot
        if target_slot == "":
            continue
        if target_slot not in BASE_EQUIP_SLOTS:
            ok = bridge.call("call", method="can_equip_accessory", args=[raw, target_slot]).get("result")
            if not ok:
                continue
        out.append({"storage_slot": int(it.get("slot")), "id": iid, "kind": target_slot,
                    "name": str(it.get("name_cn") or it.get("name") or iid),
                    "delta": delta, "total": cmp_res.get("total")})
    out.sort(key=lambda x: x["delta"], reverse=True)
    return out


def _effective_stats(view: Any) -> dict[str, float]:
    """把 effective_item_view 里的数值属性提出来，忽略 id/等级等元数据。"""
    out: dict[str, float] = {}
    if isinstance(view, dict):
        skip = {"quantity", "item_level", "required_level", "rarity_rank",
                "upgrade_level", "forge_attempts"}
        for k, v in view.items():
            if k in skip or isinstance(v, bool):
                continue
            if isinstance(v, (int, float)):
                out[str(k)] = float(v)
    return out


def _smart_stat_note(cand: dict[str, float], cur: dict[str, float]) -> str | None:
    """判断“纸面战力略低、实际效果明显更好”的装备，返回可读的提升摘要。

    条件：单件装备的有效伤害大幅提升，或伤害不降且有明显技能/被动收益。
    只看战力公式不计入或权重偏低的进攻/实战属性，完全没提升就返回 None。
    """
    notes: list[str] = []
    strong = False
    cd = float(cand.get("damage", 0.0))
    ud = float(cur.get("damage", 0.0))
    if cd > 0.0 and (ud <= 0.0 or cd >= ud * 1.25):
        strong = True
        notes.append(f"伤害 {cd:.0f} vs {ud:.0f}（×{cd / ud:.1f}）" if ud > 0 else f"伤害 {cd:.0f}")
    sk = float(cand.get("skill_damage_bonus", 0.0)) - float(cur.get("skill_damage_bonus", 0.0))
    if sk >= 0.05:
        strong = True
        notes.append(f"技能伤害 +{sk * 100:.1f}%")
    elif sk >= 0.03 and ud > 0 and cd >= ud * 1.05:
        strong = True
        notes.append(f"技能伤害 +{sk * 100:.1f}%")
    for key, label, floor in (
        ("status_effect_reduction", "异常减免", 0.04),
        ("movement_speed", "移速", 0.03),
        ("critical_chance", "暴击率", 0.03),
        ("critical_damage", "暴击伤害", 0.05),
        ("attack_speed_bonus", "攻速", 0.05),
        ("armor_penetration", "破甲", 20.0),
    ):
        diff = float(cand.get(key, 0.0)) - float(cur.get(key, 0.0))
        if diff >= floor:
            notes.append(f"{label} +{diff * 100:.1f}%" if key != "armor_penetration" else f"{label} +{diff:.0f}")
    if not strong:
        return None
    return "，".join(notes)


def smart_bag_upgrades(bridge: Bridge, rules: dict[str, Any]) -> list[dict[str, Any]]:
    """背包里战力评分略低、但实际进攻/被动效果明显更强的可换装备。"""
    tolerance = float(rules.get("equip_power_tolerance_pct", 0.02))
    bag = bridge.call("bag").get("items") or []
    trade = bridge.call("trade").get("items") or []
    protected: set[int] = set()
    for row in trade:
        if row.get("tradeable"):
            try:
                protected.add(int(row.get("slot")))
            except (TypeError, ValueError):
                pass
    st = bridge.call("status")
    power = float(st.get("power") or 0.0)
    inst = bridge.call("node", path="/root/HeroState", prop="item_instances").get("value") or {}
    equipment = bridge.call("node", path="/root/HeroState", prop="equipment").get("value") or {}
    hero = bridge.call("node", path="/root/HeroState", prop="character").get("value") or {}
    hero_cls = str(hero.get("class") or "")
    ctx = bridge.call("call", method="combat_power_context").get("result") or {}
    cur_stats_cache: dict[str, dict[str, float]] = {}
    out: list[dict[str, Any]] = []
    for item in bag:
        kind0 = str(item.get("kind") or "")
        if kind0 in NOT_EQUIPMENT_KINDS:
            continue
        try:
            slot_index = int(item.get("slot"))
        except (TypeError, ValueError):
            continue
        if slot_index in protected or item.get("locked"):
            continue
        iid = str(item.get("id") or "")
        raw = inst.get(iid)
        if not isinstance(raw, dict):
            continue
        if bool(raw.get("sealed")) or not bool(raw.get("revealed", True)):
            continue
        if bool(raw.get("marketable")) or bool(raw.get("tradeable")):
            continue
        req_cls = str(raw.get("required_class") or "")
        if req_cls and req_cls != hero_cls:
            continue
        try:
            if not bool(bridge.call("call", method="meets_equipment_level",
                                    args=[int(raw.get("required_level", 0) or 0)]).get("result")):
                continue
        except BridgeError:
            continue
        raw_slot = str(raw.get("slot") or kind0)
        view = None
        cmp_res = None
        target_slot = raw_slot
        if raw_slot.startswith("earring") or raw_slot.startswith("ring"):
            # 耳环/戒指有两个槽位：先让游戏选出应该替换的槽（earring_1/2 或 ring_1/2）
            view = bridge.call("call", method="effective_item_view", args=[raw]).get("result")
            cmp_res = bridge.call("call", method="combat_power_comparison",
                                  args=[view, ctx]).get("result")
            family = "earring" if raw_slot.startswith("earring") else "ring"
            pref = str((cmp_res or {}).get("slot") or raw_slot) if isinstance(cmp_res, dict) else raw_slot
            if pref.startswith(family):
                target_slot = pref
        if target_slot == "" or target_slot == "material":
            continue
        cur_id = str(equipment.get(target_slot, ""))
        if cur_id == iid or cur_id == "":
            continue                  # 空槽交给 bridge 的正常换装流程
        cur_raw = inst.get(cur_id)
        if not isinstance(cur_raw, dict):
            continue
        if target_slot not in BASE_EQUIP_SLOTS:
            try:
                if not bool(bridge.call("call", method="can_equip_accessory",
                                        args=[raw, target_slot]).get("result")):
                    continue
            except BridgeError:
                continue
        if target_slot not in cur_stats_cache:
            cur_view = bridge.call("call", method="effective_item_view", args=[cur_raw]).get("result")
            cur_stats_cache[target_slot] = _effective_stats(cur_view)
        cur_stats = cur_stats_cache[target_slot]
        if view is None:
            view = bridge.call("call", method="effective_item_view", args=[raw]).get("result")
        cand_stats = _effective_stats(view)
        note = _smart_stat_note(cand_stats, cur_stats)
        if note is None:
            continue
        if not isinstance(cmp_res, dict):
            cmp_res = bridge.call("call", method="combat_power_comparison", args=[view, ctx]).get("result")
        delta = float((cmp_res or {}).get("delta", 0) or 0) if isinstance(cmp_res, dict) else 0.0
        if delta > 0:
            continue                  # 正常正收益由 bridge gear 处理
        if delta < -abs(tolerance) * max(1.0, power):
            continue                  # 战力掉太多不换
        out.append({
            "slot": slot_index, "id": iid, "kind": target_slot,
            "name": str(item.get("name_cn") or item.get("name") or iid),
            "equipped_id": cur_id, "delta": delta, "note": note,
        })
    out.sort(key=lambda x: x["delta"], reverse=True)
    return out


# ------------------------------------------------------- DPS/EHP 换装评估
# 以下曲线与游戏内 res://gameplay/defense_curve.gd 的
# player_damage_after_defense / damage_after_defense 一致（每 100 点防御采样，
# 4000 以上固定 0.1 下限）。只用于预测换装后的输出/生存，不修改游戏数值。
_PLAYER_DEF_CURVE = [
    1.0, 0.94, 0.88, 0.8168, 0.7456, 0.7, 0.687136, 0.678048, 0.648265,
    0.566071, 0.5, 0.470564, 0.443903, 0.419764, 0.397891, 0.37803,
    0.359927, 0.343327, 0.327976, 0.313618, 0.3, 0.286517, 0.2728,
    0.25895, 0.245067, 0.23125, 0.2176, 0.204217, 0.1912, 0.17865,
    0.166667, 0.15535, 0.1448, 0.135117, 0.1264, 0.11875, 0.112267,
    0.10705, 0.1032, 0.100817, 0.1,
]
_ENEMY_DEF_CURVE = [
    1.0, 0.96192, 0.92256, 0.872379, 0.806306, 0.75, 0.717259, 0.688907,
    0.640866, 0.560522, 0.5, 0.470564, 0.443903, 0.419764, 0.397891,
    0.37803, 0.359927, 0.343327, 0.327976, 0.313618, 0.3, 0.286517,
    0.2728, 0.25895, 0.245067, 0.23125, 0.2176, 0.204217, 0.1912,
    0.17865, 0.166667, 0.15535, 0.1448, 0.135117, 0.1264, 0.11875,
    0.112267, 0.10705, 0.1032, 0.100817, 0.1,
]
_EQUIP_SKILL_FALLBACK: dict[str, dict[str, float]] = {
    "empowerment": {"base_cd": 18.9, "mult": 0.0},
    "whirling_slash": {"base_cd": 13.5, "mult": 1.5},
    "life_bastion": {"base_cd": 20.25, "mult": 0.0},
    "last_breath": {"base_cd": 22.95, "mult": 0.0},
}
_EQUIP_SKILL_META_CACHE: dict[str, dict[str, float]] = {}


def _clampf(v: Any, lo: float, hi: float) -> float:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return lo
    if x < lo:
        return lo
    if x > hi:
        return hi
    return x


def _def_curve(table: list[float], defense: float) -> float:
    if defense <= 0:
        return table[0]
    if defense >= 4000.0:
        return 0.1
    x = defense / 100.0
    i = int(x)
    f = x - i
    return table[i] * (1.0 - f) + table[min(i + 1, len(table) - 1)] * f


def _equip_skill_meta(bridge: Bridge, sid: str) -> dict[str, float]:
    """读取技能基础冷却/倍率（按技能 id 缓存，静态值不随装备变化）。"""
    sid = str(sid)
    cached = _EQUIP_SKILL_META_CACHE.get(sid)
    if cached is not None:
        return cached
    meta: dict[str, Any] = {"id": sid, "base_cd": 0.0, "mult": 0.0}
    try:
        cd0 = bridge_service(bridge, "res://gameplay/skill_combat_rules.gd", "cooldown",
                             [sid, {"cooldown_reduction": 0.0}], with_state=False)
        if isinstance(cd0, (int, float)) and float(cd0) > 0:
            meta["base_cd"] = float(cd0)
    except BridgeError:
        pass
    try:
        params = bridge_service(bridge, "res://gameplay/skill_combat_rules.gd",
                                "damage_parameters", [sid, 0], with_state=False)
        if isinstance(params, dict):
            for key in ("multiplier", "damage", "damage_multiplier"):
                val = params.get(key)
                if isinstance(val, (int, float)) and float(val) > meta["mult"]:
                    meta["mult"] = float(val)
    except BridgeError:
        pass
    try:
        dm = bridge_service(bridge, "res://hero/skill_catalog.gd", "damage_multiplier",
                            [sid, 0], with_state=False)
        if isinstance(dm, (int, float)) and float(dm) > 1.0001 and float(dm) > meta["mult"]:
            meta["mult"] = float(dm)
    except BridgeError:
        pass
    fb = _EQUIP_SKILL_FALLBACK.get(sid)
    if fb:
        if meta["base_cd"] <= 0:
            meta["base_cd"] = fb["base_cd"]
        if meta["mult"] <= 0:
            meta["mult"] = fb["mult"]
    # 训练假人逐条伤害记录显示：旋风斩一次施放会命中两段
    # （1.5 倍 + 0.9333×1.5 倍），评估时按两段合计倍率计入。
    if sid == "whirling_slash" and meta["mult"] > 0:
        meta["mult"] = float(meta["mult"]) * 1.933333
    meta["base_cd"] = float(meta["base_cd"])
    meta["mult"] = float(meta["mult"])
    _EQUIP_SKILL_META_CACHE[sid] = meta
    return meta


def equip_skill_profile(bridge: Bridge,
                        props: dict[str, Any] | None = None) -> list[dict[str, float]]:
    """当前已装备技能列表（带基础冷却和伤害倍率）。"""
    if props is None:
        try:
            props = bridge.call("props").get("props") or {}
        except BridgeError:
            props = {}
    equipped = props.get("equipped_skills") if isinstance(props, dict) else None
    if not isinstance(equipped, list):
        equipped = []
    out: list[dict[str, float]] = []
    for sid in equipped:
        meta = _equip_skill_meta(bridge, str(sid))
        if meta.get("base_cd", 0.0) > 0 or meta.get("mult", 0.0) > 0:
            out.append(dict(meta))
    return out


def equip_passive_profile(props: dict[str, Any] | None) -> dict[str, float]:
    """从星座/被动里提取会改变实战 DPS 的乘法/附加项（训练假人校准）。"""
    out = {"damage_mult": 1.0, "basic_mult": 1.0, "proc_damage_factor": 0.0}
    if not isinstance(props, dict):
        return out
    ranks = props.get("constellation_ranks")
    if not isinstance(ranks, dict):
        return out

    def r(key: str) -> float:
        try:
            return max(0.0, float(ranks.get(key, 0) or 0))
        except (TypeError, ValueError):
            return 0.0

    # 战争王冠：生命 >70% 时伤害 +8%（训练假人/多数挂机场景默认按满血计算）
    if r("damage_crown") > 0:
        out["damage_mult"] *= 1.08
    # 重击律动：每第 3 次普攻额外造成 12% + 3.2%/级 伤害
    if r("heavy_rhythm") > 0:
        bonus = 0.12 + 0.032 * r("rhythm_power")
        out["basic_mult"] *= 1.0 + bonus / 3.0
    # 蓄势之力：每第 6 次普攻额外造成 6/12/18% 伤害
    if r("instability") > 0:
        bonus = min(0.18, 0.06 * r("instability"))
        out["basic_mult"] *= 1.0 + bonus / 6.0
    # 流血：30% 命中触发、28% 伤害/秒持续 4 秒，最多 3 层。
    # 实测在满级 3 层时站桩等效约 0.75×有效伤害的持续输出。
    if r("bleeding") > 0:
        out["proc_damage_factor"] = 0.75 * min(1.0, r("bleeding") / 3.0)
    return out


def _eval_combat_stats(stats: dict[str, Any], skills: list[dict[str, Any]],
                       enemy_defense: float = 6000.0,
                       passives: dict[str, Any] | None = None) -> dict[str, float]:
    """用游戏公式估算一组 permanent_stats_for 的 DPS/EHP。

    伤害：基础/技能伤害 = damage × 目标血量阶段倍率 × 暴击期望 × 破甲系数；
    攻速只作用于普攻，技能按各自冷却（受冷却缩减影响）循环；另计入
    星座被动（重击律动/蓄势之力）与持续伤害（流血）。
    生存：生命 ÷ [(1 - 防御曲线减伤) × 其它减伤 × (1 - 闪避)]，再叠加护盾/回复。
    """
    def f(key: str, default: float = 0.0) -> float:
        try:
            return float(stats.get(key, default))
        except (TypeError, ValueError):
            return default

    pv = passives if isinstance(passives, dict) else {}
    damage_mult = max(0.1, float(pv.get("damage_mult", 1.0) or 1.0))
    basic_passive = max(0.1, float(pv.get("basic_mult", 1.0) or 1.0))
    proc_factor = max(0.0, float(pv.get("proc_damage_factor", 0.0) or 0.0))
    damage = max(0.0, f("damage")) * damage_mult
    attack_speed = max(0.01, f("attack_speed", 1.0))
    crit_chance = _clampf(f("critical_chance"), 0.0, 1.0)
    crit_mult = 1.0 + crit_chance * max(0.0, f("critical_damage"))
    healthy = max(0.0, f("healthy_target_damage_bonus"))
    # 目标血量 >79% 时吃 healthy；<78% 时 wounded 两项乘算；<=40% 再乘 execute
    wounded = (1.0 + max(0.0, f("wounded_target_damage_bonus"))) * \
              (1.0 + max(0.0, f("wounded_damage_bonus")))
    execute = 1.0 + max(0.0, f("execute_damage_bonus"))
    target_mult = 0.21 * (1.0 + healthy) + 0.01 + 0.38 * wounded + 0.40 * wounded * execute

    pen_pct = _clampf(f("armor_penetration_percent"), 0.0, 0.95)
    pen_flat = max(0.0, f("armor_penetration"))
    eff_def = max(0.0, max(0.0, enemy_defense) * (1.0 - pen_pct) - pen_flat)
    base_curve = max(1e-6, _def_curve(_ENEMY_DEF_CURVE, enemy_defense))
    pen_factor = _def_curve(_ENEMY_DEF_CURVE, eff_def) / base_curve

    double = _clampf(f("double_attack_chance"), 0.0, 1.0)
    basic_mult = f("basic_speed_damage_multiplier", 1.0)
    if basic_mult <= 0:
        basic_mult = 1.0
    basic_dps = damage * attack_speed * crit_mult * target_mult * pen_factor * \
        (1.0 + double) * basic_mult * basic_passive

    cdr = _clampf(f("cooldown_reduction"), 0.0, 0.75)
    skill_bonus = max(0.0, f("skill_damage_bonus"))
    skill_dps = 0.0
    buff = 1.0
    shield_uptime = 0.0
    heal_hps = 0.0
    health = max(0.0, f("health"))
    for sk in skills:
        sid = str(sk.get("id", ""))
        base_cd = float(sk.get("base_cd", 0.0) or 0.0)
        mult = float(sk.get("mult", 0.0) or 0.0)
        if base_cd <= 0:
            continue
        cd = base_cd * max(0.25, 1.0 - cdr)
        if sid == "life_bastion":
            cd = max(cd, 10.8)       # 与 skill_combat_rules.cooldown 一致
        elif sid == "last_breath":
            cd = max(cd, 5.7375)
        if sid == "empowerment":
            buff += 0.22 * min(1.0, 5.0 / cd)       # 实际生效约 +22% 伤害，持续 5 秒
        elif sid == "life_bastion":
            shield_uptime = min(1.0, 5.0 / cd)      # 20% 最大生命护盾，持续 5 秒
        elif sid == "last_breath":
            heal_hps += 0.15 * health / cd          # 15% 最大生命治疗
        if mult > 0:
            skill_dps += damage * mult * (1.0 + skill_bonus) * crit_mult * \
                target_mult * pen_factor / cd
    # 流血等持续伤害不乘目标血量阶段倍率（训练假人逐条记录验证）
    proc_dps = damage * proc_factor * pen_factor
    dps = max(0.0, (basic_dps + skill_dps + proc_dps) * buff)

    defense = max(0.0, f("defense"))
    dt_mult = _def_curve(_PLAYER_DEF_CURVE, defense)
    edr = _clampf(f("enemy_damage_reduction"), -0.95, 0.95)
    dtr = _clampf(f("damage_taken_reduction"), -0.95, 0.95)
    resist = 1.0 - (1.0 - edr) * (1.0 - dtr)
    evasion = _clampf(f("evasion"), 0.0, 0.40)      # 游戏 evasion-balance.json hero_cap
    incoming = max(0.05, dt_mult * max(0.05, 1.0 - resist) * (1.0 - evasion))
    hp_mult = 1.0 / incoming

    regen = max(0.0, f("health_regen"))
    regen += health * (max(0.0, f("constellation_regen_fraction"))
                       + max(0.0, f("emergency_regen_fraction")) * 0.5) / 4.5
    regen += heal_hps
    shield = health * max(0.0, f("shield_percent"))
    shield += health * 0.20 * shield_uptime
    raw_hp = health + shield * 0.5 + regen * 12.0
    ehp = max(0.0, raw_hp * hp_mult)
    return {
        "dps": dps, "ehp": ehp, "basic_dps": basic_dps, "skill_dps": skill_dps,
        "proc_dps": proc_dps, "buff": buff, "target_mult": target_mult,
        "crit_mult": crit_mult, "pen_factor": pen_factor, "hp_mult": hp_mult,
        "incoming": incoming,
    }


def _equip_context_sig(bridge: Bridge, status: dict[str, Any] | None = None) -> str:
    """换装评估的上下文签名：等级/战力/当前装备变了才需要重算。"""
    try:
        if status is None:
            status = bridge.call("status")
        eq = bridge.call("node", path="/root/HeroState", prop="equipment").get("value") or {}
    except BridgeError:
        return ""
    if not isinstance(eq, dict):
        eq = {}
    payload = [
        int(status.get("level") or 0),
        round(float(status.get("power") or 0.0)),
        sorted((str(k), str(v)) for k, v in eq.items()),
    ]
    return hashlib.md5(json.dumps(payload, ensure_ascii=False).encode("utf-8")).hexdigest()


def evaluate_equipment(bridge: Bridge, rules: dict[str, Any],
                       enemy_defense: float | None = None) -> dict[str, Any]:
    """按当前角色总属性评估背包/仓库每件可换装备的 DPS/EHP 变化。"""
    try:
        status = bridge.call("status")
        ctx = bridge.call("call", method="combat_power_context").get("result") or {}
    except BridgeError as exc:
        return {"ok": False, "error": str(exc)}
    gear = ctx.get("gear") if isinstance(ctx, dict) else None
    if not isinstance(gear, dict) or not gear:
        return {"ok": False, "error": "角色尚未加载或没有装备数据"}
    try:
        hero = bridge.call("node", path="/root/HeroState", prop="character").get("value") or {}
        eq = bridge.call("node", path="/root/HeroState", prop="equipment").get("value") or {}
        inst = bridge.call("node", path="/root/HeroState", prop="item_instances").get("value") or {}
    except BridgeError as exc:
        return {"ok": False, "error": str(exc)}
    if not isinstance(eq, dict):
        eq = {}
    if not isinstance(inst, dict):
        inst = {}
    hero_cls = str(hero.get("class") or "") if isinstance(hero, dict) else ""
    sig = _equip_context_sig(bridge, status)
    try:
        base_stats = bridge.call("call", method="permanent_stats_for",
                                 args=[gear, True, {}, False, False]).get("result")
    except BridgeError as exc:
        return {"ok": False, "error": str(exc)}
    if not isinstance(base_stats, dict) or not base_stats:
        return {"ok": False, "error": "无法计算当前总属性"}
    try:
        props = bridge.call("props").get("props") or {}
    except BridgeError:
        props = {}
    skills = equip_skill_profile(bridge, props)
    passives = equip_passive_profile(props)
    if enemy_defense is None:
        enemy_defense = float(rules.get("equip_eval_enemy_defense", 6000.0) or 0.0)
    enemy_defense = max(0.0, float(enemy_defense))
    base_eval = _eval_combat_stats(base_stats, skills, enemy_defense, passives)
    if base_eval["dps"] <= 0 or base_eval["ehp"] <= 0:
        return {"ok": False, "error": "当前属性评估为 0"}
    wdps = max(0.0, float(rules.get("equip_eval_dps_weight", 0.75) or 0.0))
    wehp = max(0.0, float(rules.get("equip_eval_ehp_weight", 0.25) or 0.0))
    if wdps + wehp <= 0:
        wdps, wehp = 0.75, 0.25
    min_gain = float(rules.get("equip_eval_min_score_gain_pct", 1.0) or 0.0) / 100.0
    min_dps = float(rules.get("equip_eval_min_dps_ratio", 0.98) or 0.0)
    min_ehp = float(rules.get("equip_eval_min_ehp_ratio", 0.85) or 0.0)
    try:
        bag = bridge.call("bag").get("items") or []
        storage = bridge.call("storage").get("items") or []
        trade = bridge.call("trade").get("items") or []
    except BridgeError as exc:
        return {"ok": False, "error": str(exc)}
    protected: set[int] = set()
    for row in trade:
        if row.get("tradeable"):
            try:
                protected.add(int(row.get("slot")))
            except (TypeError, ValueError):
                pass
    items: list[tuple[str, dict[str, Any]]] = []
    seen_ids: set[str] = set()
    for it in bag:
        if str(it.get("kind") or "") in NOT_EQUIPMENT_KINDS:
            continue
        try:
            slot_index = int(it.get("slot"))
        except (TypeError, ValueError):
            continue
        if slot_index in protected:
            continue
        iid = str(it.get("id") or "")
        if not iid or iid in seen_ids:
            continue
        seen_ids.add(iid)
        items.append(("bag", it))
    for it in storage:
        if str(it.get("kind") or "") in NOT_EQUIPMENT_KINDS:
            continue
        iid = str(it.get("id") or "")
        if not iid or iid in seen_ids:
            continue
        seen_ids.add(iid)
        items.append(("storage", it))
    equipped_ids = {str(v) for v in eq.values() if str(v)}
    level_cache: dict[int, bool] = {}
    out: list[dict[str, Any]] = []
    for where, it in items:
        iid = str(it.get("id") or "")
        raw = inst.get(iid)
        if not isinstance(raw, dict) or iid in equipped_ids:
            continue
        if it.get("locked") is True:
            continue
        if bool(raw.get("sealed")) or not bool(raw.get("revealed", True)):
            continue
        if bool(raw.get("marketable")) or bool(raw.get("tradeable")):
            continue
        req_cls = str(raw.get("required_class") or "")
        if req_cls and req_cls != hero_cls:
            continue
        req_lvl = int(raw.get("required_level", 0) or 0)
        if req_lvl not in level_cache:
            try:
                level_cache[req_lvl] = bool(
                    bridge.call("call", method="meets_equipment_level",
                                args=[req_lvl]).get("result"))
            except BridgeError:
                level_cache[req_lvl] = False
        if not level_cache[req_lvl]:
            continue
        raw_slot = str(raw.get("slot") or it.get("kind") or "")
        if not raw_slot or raw_slot in ("material", "quest", "potion", "buff"):
            continue
        if raw_slot.startswith("earring"):
            targets = ["earring_1", "earring_2"]
        elif raw_slot.startswith("ring"):
            targets = ["ring_1", "ring_2"]
        else:
            targets = [raw_slot]
        try:
            view = bridge.call("call", method="effective_item_view", args=[raw]).get("result")
        except BridgeError:
            continue
        if not isinstance(view, dict) or not view:
            continue
        best: dict[str, Any] | None = None
        for tgt in targets:
            if str(eq.get(tgt, "") or "") == iid:
                continue
            if tgt not in BASE_EQUIP_SLOTS:
                try:
                    if not bool(bridge.call("call", method="can_equip_accessory",
                                            args=[raw, tgt]).get("result")):
                        continue
                except BridgeError:
                    continue
            new_gear = dict(gear)
            new_gear[tgt] = view
            try:
                st = bridge.call("call", method="permanent_stats_for",
                                 args=[new_gear, True, {}, False, False]).get("result")
            except BridgeError:
                continue
            if not isinstance(st, dict) or not st:
                continue
            ev = _eval_combat_stats(st, skills, enemy_defense, passives)
            if ev["dps"] <= 0 or ev["ehp"] <= 0:
                continue
            dr = ev["dps"] / base_eval["dps"]
            er = ev["ehp"] / base_eval["ehp"]
            try:
                sr = (dr ** wdps) * (er ** wehp)
            except (OverflowError, ValueError):
                sr = 0.0
            ok = (sr >= 1.0 + min_gain and dr >= min_dps and er >= min_ehp
                  and (dr > 1.0 or er > 1.0))
            row: dict[str, Any] = {
                "where": where, "id": iid, "slot": tgt, "kind": tgt,
                "name": str(it.get("name_cn") or it.get("name") or iid),
                "rarity": str(it.get("rarity") or ""),
                "rarity_cn": str(it.get("rarity_cn") or ""),
                "dps_ratio": dr, "ehp_ratio": er, "score_ratio": sr,
                "dps": ev["dps"], "ehp": ev["ehp"], "ok": ok,
                "cur_id": str(eq.get(tgt, "") or ""),
            }
            if where == "storage":
                try:
                    row["storage_slot"] = int(it.get("slot"))
                except (TypeError, ValueError):
                    pass
            if best is None or row["score_ratio"] > best["score_ratio"]:
                best = row
        if best is not None:
            out.append(best)
    end_sig = _equip_context_sig(bridge)
    out.sort(key=lambda r: r["score_ratio"], reverse=True)
    meta = {
        "sig": sig, "end_sig": end_sig, "base_stats": base_stats, "base_eval": base_eval,
        "skills": skills, "passives": passives, "enemy_defense": enemy_defense,
        "weights": {"dps": wdps, "ehp": wehp},
        "thresholds": {"min_score_gain": min_gain, "min_dps": min_dps, "min_ehp": min_ehp},
        "level": int(status.get("level") or 0),
        "power": float(status.get("power") or 0.0),
    }
    return {"ok": True, "sig": sig, "candidates": out, "meta": meta}


def _storage_free_page(bridge: Bridge) -> int:
    """返回仓库里第一个还有空位的页号（每页 60 格；page0 满时要用 page1）。"""
    try:
        status = bridge.call("status")
        items = bridge.call("storage").get("items") or []
        props = bridge.call("props").get("props") or {}
    except BridgeError:
        return -1
    cap = int(status.get("storage_cap") or 0)
    pages = int(props.get("STORAGE_PAGES") or 2)
    if cap <= 0:
        return -1
    if pages <= 0:
        pages = 1
    page_size = max(1, cap // pages)
    occupied: set[int] = set()
    for it in items:
        try:
            occupied.add(int(it.get("slot")))
        except (TypeError, ValueError):
            pass
    for page in range(pages):
        start = page * page_size
        end = min(cap, start + page_size)
        if any(i not in occupied for i in range(start, end)):
            return page
    return -1


def _free_bag_slot(bridge: Bridge) -> bool:
    """背包满时把一个不重要的物品存进仓库腾一格（优先材料，其次低等级装备）。

    仓库分页：deposit_item(index, page) 只能存进指定页，page0 满时固定传 0
    会一直 false（v0.4.29 修复）。这里自动选择有空位的页并逐个尝试候选。
    """
    page = _storage_free_page(bridge)
    if page < 0:
        return False
    keep = set()
    try:
        keep = museum_keep_ids(bridge)
    except Exception:
        keep = set()
    try:
        bag = bridge.call("bag").get("items") or []
        mats = [x for x in bag
                if str(x.get("kind") or "") == "material" and not x.get("locked")
                and str(x.get("id") or "") not in keep]
        gear = [x for x in bag
                if str(x.get("kind") or "") not in NOT_EQUIPMENT_KINDS
                and not x.get("locked") and not x.get("equipped")
                and str(x.get("id") or "") not in keep]
        gear.sort(key=lambda x: (int(RARITY_ORDER.get(str(x.get("rarity") or ""), 9)),
                                 int(x.get("item_level") or 0)))
        candidates = mats + gear
    except BridgeError:
        return False
    for item in candidates[:12]:
        iid = str(item.get("id"))
        try:
            res = bridge.call("call", method="deposit_item",
                              args=[int(item["slot"]), page])
        except BridgeError:
            continue
        moved = bool(res.get("ok") and res.get("result") is True)
        # 某些版本调用返回 false 但服务端状态稍后会变，轮询一下背包确认
        deadline = time.time() + (1.5 if moved else 0.5)
        while time.time() < deadline:
            time.sleep(0.25)
            try:
                inv = (bridge.call("props").get("props") or {}).get("inventory") or []
            except BridgeError:
                break
            if iid not in inv:
                return True
        if moved:
            return True
    return False


def museum_keep_ids(bridge: Bridge) -> set[str]:
    """博物馆当前要用（已开始/可捐/留给公会契约）的物品 id，别卖也别拆。"""
    try:
        res = bridge.call("museum_keep")
    except BridgeError:
        return set()
    keep = res.get("keep")
    if isinstance(keep, dict):
        return {str(k) for k in keep.keys()}
    return set()


STONE_ORDER = (
    "upgrade_stone_common",
    "upgrade_stone_uncommon",
    "upgrade_stone_rare",
    "upgrade_stone_epic",
    "upgrade_stone_legendary",
)


def live_materials(bridge: Bridge, bag: list[dict[str, Any]],
                   storage: list[dict[str, Any]]) -> dict[str, int]:
    """按背包+仓库里的实际堆叠汇总锻造石数量（含 Steam 来源、全部稀有度）。

    bridge.status 的 materials 取自 forge_hud._available_materials，只算本地
    锻造石且只有前三种，会漏掉 Steam 堆叠（例如稀有 98、史诗 98、传奇 7）。
    """
    ids: set[str] = set()
    for item in list(bag) + list(storage):
        iid = str(item.get("id") or "")
        if iid:
            ids.add(iid)
    if not ids:
        return {}
    inst = bridge.call("node", path="/root/HeroState",
                       prop="item_instances").get("value") or {}
    if not isinstance(inst, dict):
        return {}
    sums: dict[str, int] = {}
    for iid in ids:
        data = inst.get(iid)
        if not isinstance(data, dict):
            continue
        tpl = str(data.get("template") or data.get("definition_id") or "")
        if not tpl.startswith("upgrade_stone_"):
            continue
        try:
            qty = int(float(data.get("quantity") or 1))
        except (TypeError, ValueError):
            qty = 1
        sums[tpl] = sums.get(tpl, 0) + max(1, qty)
    out: dict[str, int] = {tpl: int(sums.get(tpl, 0)) for tpl in STONE_ORDER}
    for tpl, qty in sums.items():
        if tpl not in out:
            out[tpl] = int(qty)
    return out


def sell_excess_materials(bridge: Bridge, rules: dict[str, Any],
                          target_free: int = 10) -> tuple[int, int]:
    """背包快满且没有可卖/可拆装备时，把超出保留量的锻造石整组卖给商店腾格子。"""
    if not rules.get("auto_sell_excess_materials", True):
        return (0, 0)
    keep_map = {
        "Common": int(rules.get("material_keep_common", 1000)),
        "Uncommon": int(rules.get("material_keep_uncommon", 300)),
        "Rare": int(rules.get("material_keep_rare", 100)),
    }
    sold_qty = 0
    sold_ops = 0
    failed_tpl: set[str] = set()
    for _ in range(80):
        try:
            st = bridge.call("status")
            used = int(st.get("bag_used") or 0)
            cap = int(st.get("bag_cap") or 50)
            if cap - used >= target_free:
                break
            bag = bridge.call("bag").get("items") or []
            inst = bridge.call("node", path="/root/HeroState",
                               prop="item_instances").get("value") or {}
        except BridgeError:
            break
        groups: dict[str, list[tuple[int, int, str, str]]] = {}
        for it in bag:
            if it.get("kind") != "material":
                continue
            iid = str(it.get("id") or "")
            raw = inst.get(iid) or {}
            tpl = str(raw.get("template") or "")
            if not tpl.startswith("upgrade_stone_") or tpl in failed_tpl:
                continue
            qty = int(raw.get("quantity") or 1)
            rarity = str(raw.get("rarity") or it.get("rarity") or "Common")
            name = str(it.get("name_cn") or it.get("name") or tpl)
            groups.setdefault(tpl, []).append((int(it.get("slot") or 0), qty, rarity, name))
        pick = None
        for tpl, rows in groups.items():
            rarity = rows[0][2]
            keep_n = keep_map.get(rarity, 10 ** 9)
            total = sum(r[1] for r in rows)
            if total <= keep_n:
                continue
            for slot, qty, rar, name in sorted(rows, key=lambda r: -r[1]):
                # 优先整组卖出（真正腾出格子）；不够整组时才部分卖
                if total - qty >= keep_n:
                    pick = (slot, qty, tpl, name)
                    break
                sell_qty = total - keep_n
                if sell_qty > 0:
                    pick = (slot, sell_qty, tpl, name)
                    break
            if pick:
                break
        if not pick:
            break
        slot, qty, tpl, name = pick
        try:
            res = bridge_service(bridge, "res://hero/shop_service.gd", "sell",
                                 [int(slot), int(qty)], True)
        except BridgeError:
            break
        # 游戏成功返回字符串 "Sold"；失败可能是 False/None 或 "This item cannot be sold"
        if isinstance(res, str):
            ok_sale = res.strip().lower() == "sold"
        else:
            ok_sale = bool(res)
        if not ok_sale:
            failed_tpl.add(tpl)       # 卖不掉就跳过整类，别在同一种石头上死循环
            continue
        sold_qty += qty
        sold_ops += 1
    return (sold_qty, sold_ops)


def bag_sell_targets(bridge: Bridge, rarity_cap: str = "Common") -> list[dict[str, Any]]:
    """背包里可以卖给商店的装备：稀有度不高于 cap、未锁定、非市场交易品。"""
    cap_rank = int(RARITY_ORDER.get(rarity_cap, 0))
    bag = bridge.call("bag").get("items") or []
    trade = bridge.call("trade").get("items") or []
    keep_ids = museum_keep_ids(bridge)
    protected: set[int] = set()
    for row in trade:
        # 只跳过真正能上市场卖的（can_offer 对本地掉落也常常是 true，不能用它判断）
        if row.get("tradeable"):
            try:
                protected.add(int(row.get("slot")))
            except (TypeError, ValueError):
                pass
    out: list[dict[str, Any]] = []
    for item in bag:
        kind = str(item.get("kind") or "")
        if kind in NOT_EQUIPMENT_KINDS:
            continue
        rank = int(RARITY_ORDER.get(str(item.get("rarity") or ""), 9))
        if rank > cap_rank:
            continue
        if item.get("locked"):
            continue
        if str(item.get("id") or "") in keep_ids:
            continue
        try:
            slot = int(item.get("slot"))
        except (TypeError, ValueError):
            continue
        if slot in protected:
            continue
        out.append(item)
    return out


def storage_sell_targets(bridge: Bridge, rarity_cap: str = "Common") -> list[dict[str, Any]]:
    """仓库里可以卖掉换钱的装备。"""
    cap_rank = int(RARITY_ORDER.get(rarity_cap, 0))
    items = bridge.call("storage").get("items") or []
    keep_ids = museum_keep_ids(bridge)
    out: list[dict[str, Any]] = []
    for item in items:
        kind = str(item.get("kind") or "")
        if kind in NOT_EQUIPMENT_KINDS:
            continue
        rank = int(RARITY_ORDER.get(str(item.get("rarity") or ""), 9))
        if rank > cap_rank:
            continue
        if item.get("locked"):
            continue
        if str(item.get("id") or "") in keep_ids:
            continue
        out.append(item)
    return out


def storage_clean_targets(bridge: Bridge, rarity_cap: str = "Uncommon",
                          inst: dict[str, Any] | None = None,
                          exclude: set[str] | None = None) -> list[dict[str, Any]]:
    """仓库里可以清理掉换钱的旧装备（稀有度不超过 rarity_cap、本地掉落）。

    仓库没有分解入口、商店也只收背包物品，所以清理方式是回城取出再卖给商店。
    按稀有度、物品等级从低到高排序，先清最没用的。
    """
    cap_rank = int(RARITY_ORDER.get(rarity_cap, 1))
    keep_rank = int(RARITY_ORDER.get("Epic", 3))
    items = bridge.call("storage").get("items") or []
    keep_ids = museum_keep_ids(bridge)
    if inst is None:
        try:
            inst = bridge.call("node", path="/root/HeroState",
                               prop="item_instances").get("value") or {}
        except BridgeError:
            inst = {}
    out: list[dict[str, Any]] = []
    for item in items:
        kind = str(item.get("kind") or "")
        if kind in NOT_EQUIPMENT_KINDS:
            continue
        iid = str(item.get("id") or "")
        if not iid:
            continue
        if exclude and iid in exclude:
            continue
        rank = int(RARITY_ORDER.get(str(item.get("rarity") or ""), 9))
        # 只看「本来就在分解上限以内」且低于保留档的装备，绝不碰 Epic 及以上
        if rank > cap_rank or rank >= keep_rank:
            continue
        if item.get("locked") or iid in keep_ids:
            continue
        raw = inst.get(iid)
        if isinstance(raw, dict):
            if int(raw.get("forge_level", 0) or 0) > 0:
                continue                 # 强化过的装备不动
            if int(raw.get("stellar_level", 0) or 0) > 0:
                continue
            if bool(raw.get("sealed")) or raw.get("revealed") is False:
                continue                 # 未鉴定/封印的不动
        out.append(item)
    out.sort(key=lambda x: (int(RARITY_ORDER.get(str(x.get("rarity") or ""), 9)),
                             int(x.get("item_level") or 0),
                             int(x.get("slot") or 0)))
    return out


def free_bag_slots_by_materials(bridge: Bridge, want_free: int) -> int:
    """背包满时整组卖掉锻造石腾格子（用于清理仓库），返回腾出的格数。

    优先卖普通锻造石；Steam 来源的锻造石同样可以卖给商店（2027-01-02 实测
    shop_service.sell 返回 Sold，旧逻辑误信“Steam 来源卖不掉”而跳过）。整组
    卖（quantity）才能真正释放格子；只剩 1 个的堆叠也允许卖掉腾 1 格。
    """
    freed = 0
    for _ in range(max(0, min(want_free, 12))):
        try:
            st = bridge.call("status")
            free = int(st.get("bag_cap", 50)) - int(st.get("bag_used", 0))
            if free >= want_free:
                break
            bag = bridge.call("bag").get("items") or []
            inst = bridge.call("node", path="/root/HeroState",
                               prop="item_instances").get("value") or {}
        except BridgeError:
            break
        best = None
        for it in bag:
            if str(it.get("kind") or "") != "material":
                continue
            iid = str(it.get("id") or "")
            raw = inst.get(iid)
            if not isinstance(raw, dict):
                continue
            tpl = str(raw.get("template") or "")
            if not tpl.startswith("upgrade_stone_"):
                continue
            qty = int(float(raw.get("quantity") or 1))
            if qty < 1:
                continue
            rarity = str(raw.get("rarity") or it.get("rarity") or "Common")
            key = (int(RARITY_ORDER.get(rarity, 9)), -qty)
            if best is None or key < best[0]:
                best = (key, int(it["slot"]), qty, tpl)
        if best is None:
            break
        _, slot, qty, _tpl = best
        try:
            res = bridge_service(bridge, "res://hero/shop_service.gd", "sell",
                                 [slot, qty], True)
        except BridgeError:
            break
        ok = isinstance(res, str) and res.strip().lower() == "sold"
        if not ok:
            break
        freed += 1
        time.sleep(0.45)
    return freed


def free_bag_slots_by_gear(bridge: Bridge, want_free: int) -> int:
    """没有可卖本地锻造石时，卖背包里低稀有度（≤Uncommon）旧装备腾格子。

    只挑未装备、未锁定、未强化、非博物馆预留、非可交易物品；卖店走直接的
    shop_service.sell，不操作商店界面。
    """
    freed = 0
    for _ in range(max(0, min(want_free, 6))):
        try:
            st = bridge.call("status")
            free = int(st.get("bag_cap", 50)) - int(st.get("bag_used", 0))
            if free >= want_free:
                break
            inst = bridge.call("node", path="/root/HeroState",
                               prop="item_instances").get("value") or {}
            targets = bag_sell_targets(bridge, "Uncommon")
        except BridgeError:
            break
        pick: dict[str, Any] | None = None
        for it in targets:
            if it.get("equipped"):
                continue
            iid = str(it.get("id") or "")
            raw = inst.get(iid) if isinstance(inst, dict) else None
            if not isinstance(raw, dict):
                continue
            if bool(raw.get("sealed")) or not bool(raw.get("revealed", True)):
                continue
            if int(raw.get("forge_level", 0) or 0) > 0:
                continue
            if int(raw.get("stellar_level", 0) or 0) > 0:
                continue
            pick = it
            break
        if pick is None:
            break
        try:
            res = _sell_at_shop(bridge, "", [int(pick["slot"])])
        except BridgeError:
            break
        got = int(res.get("selected") or 0) if res.get("ok") else 0
        if got <= 0:
            break
        freed += got
        time.sleep(0.3)
    return freed


def find_shop_path(bridge: Bridge) -> str:
    """商店界面节点（shop_hud.gd）的当前路径；路径里的编号每次重载会变。"""
    hits = bridge.call("tree", pattern="", depth=14).get("hits") or []
    for hit in hits:
        # 注意别匹配到 cosmetic_shop_hud.gd（它不带出售背包物品的接口）
        if str(hit.get("script") or "").endswith("/shop_hud.gd"):
            return str(hit.get("path") or "")
    return ""


def _wait_in_bag(bridge: Bridge, item_id: str, timeout: float = 3.0) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        inv = (bridge.call("props").get("props") or {}).get("inventory") or []
        if item_id in inv:
            return True
        time.sleep(0.25)
    return False


def _sell_at_shop(bridge: Bridge, shop_path: str, slots: list[int]) -> dict[str, Any]:
    """把背包里指定槽位的物品卖给商店（保留旧函数名，供各调用点复用）。

    2026-12-31 改为直接调用游戏商店服务 shop_service.sell(state, slot, 1)：
    以前通过 shop_hud 界面 _set_mode/_select_sell/_transact 连续多轮开/关商店，
    自动清理仓库时有约 1/3 概率让游戏在 0xc0000005（同一偏移 0xef420b）崩溃
    （12/26、12/28、12/31 反复出现）。商店服务本身同步返回 "Sold"、扣物品并
    生成金币回执（下次开始/结算关卡入账），与界面出售走同一套逻辑，但完全
    不碰 UI 节点，因此不会再触发该崩溃。槽位每次出售后会变化，所以按物品 id
    逐件重新定位当前槽位。
    """
    if not slots:
        return {"ok": True, "selected": 0}
    try:
        bag = bridge.call("bag").get("items") or []
    except BridgeError as exc:
        return {"ok": False, "error": f"读取背包失败：{exc}", "selected": 0}
    want_slots = {int(s) for s in slots}
    ids: list[str] = []
    for it in bag:
        try:
            sl = int(it.get("slot"))
        except (TypeError, ValueError):
            continue
        if sl in want_slots:
            iid = str(it.get("id") or "")
            if iid:
                ids.append(iid)
    if not ids:
        return {"ok": True, "selected": 0}
    sold = 0
    failed = ""
    for iid in ids:
        outcome = ""
        for attempt in range(3):
            try:
                cur = bridge.call("bag").get("items") or []
            except BridgeError as exc:
                outcome = f"读取背包失败：{exc}"
                break
            row = next((x for x in cur if str(x.get("id") or "") == iid), None)
            if row is None:
                outcome = "gone"
                break
            try:
                res = bridge_service(bridge, "res://hero/shop_service.gd", "sell",
                                     [int(row["slot"]), 1], True)
            except BridgeError as exc:
                outcome = f"出售调用失败：{exc}"
                break
            if isinstance(res, str) and res.strip().lower() == "sold":
                sold += 1
                outcome = "sold"
                time.sleep(0.4)
                break
            txt = str(res or "").lower()
            if attempt < 2 and ("transfer in progress" in txt or "try again" in txt):
                time.sleep(1.0)
                continue
            outcome = f"商店拒绝：{res if res not in (None, '') else '无返回'}"
            break
        if outcome in ("sold", "gone"):
            continue
        failed = outcome or "商店拒绝：无返回"
        break
    if failed:
        return {"ok": False, "error": failed, "selected": sold}
    return {"ok": True, "selected": sold}


# ---------------------------------------------------------- guild claims

GUILD_SYMBOLS = ["sun", "moon", "star", "diamond", "shield", "key", "crown", "flame"]
# 8 个封印符号 32x32 二值模板（由游戏 guild-seal-v1 图标 alpha 生成，位打包 base64）
GUILD_SYMBOL_BITS = {
    "sun": "AAAAAACAAQAAwAMAAMADAADgBwDg4YcH4OPHB+Dn5wfgz/cHwP//A8D//wMA//8AAP5/AAD+fwD4//8f/v//f/7//3/+//9/+P//HwD+fwAA//8AgP//AcD//wPgz/cH4OfnB+Djxwfg4YcHAOAHAADAAwAAgAMAAIABAAAAAAA=",
    "moon": "AAAAAACAfwAA8P8AAPj/AwD+/wcA//8PgP//H8D/Dx7g/wcA4P8BAPD/AQD4/wAA+P8AAPg/AAD4PwAA+D8AAPg/AAD4PwAA+D8AAPh/AAD4/wAA8P8AAOD/AQDg/wcOwP8PHsD//w8A//8HAP//AwD+/wAA8H8AAOA/AAAAAAA=",
    "star": "AAAAAACAAQAAgAEAAMADAADAAwAAwAMAAMAHAADwDwAA8A8AAPAPAAD4HwAA+B8AAP//AID//wHw//8P/v//f/7//3/+//9/8P//D4D//wEA+B8AAPAPAADwDwAA8A8AAOAHAADgBwAAwAcAAMABAADAAQAAgAEAAAAAAAAAAAA=",
    "diamond": "AAAAAACAAQAAwAMAAOAHAADwDwAA+B8AAPw/AAD+PwAA//8AgP//AMD//wPA//8D8P//B/D//w/4//8f+P//H/j//x/4//8f8P//D+D//wPA//8DgP//AQD//wAA/n8AAPw/AAD4HwAA+A8AAPAHAADgAwAAwAEAAIABAAAAAAA=",
    "shield": "AAAAAADwBwAA8A8AAP5/APj//w/4//8f+P//H/j//x/4//8f+P//H/j//x/4//8f+P//D/D//w/w//8P8P//D/D//w/w//8P8P//B+D//wPg//8DwP//AYD//wEA//8AAP5/AAD8PwAA+B8AAPAPAADgBwAAwAMAAIABAAAAAAA=",
    "key": "AAAAAADgBwAA4A8AAPw/AAD+fwAA/n8AAP//AIA//AGAH/gBgB/4AYAf+AGAP/wBAP//AAD+fwAA/n8AAPgfAAD4HwAA4AcAAOAHAADg/wAA4P8BAOD/AQDg/wEA4P8AAOD/AADg/wEA4P8BAOD/AQDg/wAA4AcAAMAHAAAAAAA=",
    "crown": "AAAAAAAAAAAAAAAAAAAAAAAAAAAAgAEAAIABAADgBwAA4AcAAPAPAA7wD3Ae+B94fvgffv74H3/+8Y9//PmfP/z9vz/8//8//P//P/j//x/w//8P8P//H/D//x/w//8P4P//B+D//wfg//8HAAAAAAAAAAAAAAAAAAAAAAAAAAA=",
    "flame": "AAAAAABgAAAA4AAAAOABAADgAwAAwAcAAMAPAADAHwAA4B8AAPAfAADwnwAA+N8AAP/PAQD/xwOA/88DwP//A+D//wfg//8P4P//D/D//w/w//8P8P//D/D//wfg//8HwP//A8B//wGAP/wAAD9+AAA8PgAAOB4AADAMAAAAAAA=",
}

_GUILD_TEMPLATES: list[tuple[int, str, list[list[int]], float, float]] | None = None


def _guild_templates() -> list[tuple[int, str, list[list[int]], float, float]]:
    global _GUILD_TEMPLATES
    if _GUILD_TEMPLATES is not None:
        return _GUILD_TEMPLATES
    out = []
    for idx, name in enumerate(GUILD_SYMBOLS):
        raw = base64.b64decode(GUILD_SYMBOL_BITS[name])
        mask = [[(raw[(y * 32 + x) // 8] >> ((y * 32 + x) % 8)) & 1
                 for x in range(32)] for y in range(32)]
        xs = [x for y in range(32) for x in range(32) if mask[y][x]]
        ys = [y for y in range(32) for x in range(32) if mask[y][x]]
        w = max(xs) - min(xs) + 1
        h = max(ys) - min(ys) + 1
        fill = sum(map(sum, mask)) / (w * h) if w * h else 0.0
        out.append((idx, name, mask, fill, w / h if h else 0.0))
    _GUILD_TEMPLATES = out
    return out


def guild_classify_slide(slide: dict[str, Any]) -> tuple[int | None, float]:
    """把一条封印线索的 4 帧合成图（逐像素取最大值）识别成符号下标。"""
    frames = slide.get("frames") or []
    maxpix = [0] * 1024
    for fr in frames:
        try:
            raw = base64.b64decode(str(fr))
        except Exception:
            continue
        if len(raw) != 1024:
            continue
        for i, b in enumerate(raw):
            if b > maxpix[i]:
                maxpix[i] = b
    if not any(maxpix):
        return None, 0.0
    mask = [[1 if maxpix[y * 32 + x] > 50 else 0 for x in range(32)] for y in range(32)]
    xs = [x for y in range(32) for x in range(32) if mask[y][x]]
    ys = [y for y in range(32) for x in range(32) if mask[y][x]]
    if not xs:
        return None, 0.0
    w = max(xs) - min(xs) + 1
    h = max(ys) - min(ys) + 1
    clue_fill = sum(map(sum, mask)) / (w * h)
    clue_aspect = w / h if h else 0.0
    best_idx: int | None = None
    best_score = -9.0
    second = -9.0
    for idx, _name, tm, tfill, taspect in _guild_templates():
        inter = sa = sb = 0
        for y in range(32):
            row = mask[y]
            trow = tm[y]
            for x in range(32):
                av = row[x]
                bv = trow[x]
                sa += av
                sb += bv
                if av and bv:
                    inter += 1
        dice = 2.0 * inter / (sa + sb) if (sa + sb) else 0.0
        # 长宽比权重给足：火焰与钻石 Dice 接近，但火焰明显更瘦高（aspect 0.77 vs 0.90）
        score = dice - 0.8 * abs(clue_fill - tfill) - 1.0 * abs(clue_aspect - taspect)
        if score > best_score:
            second = best_score
            best_score = score
            best_idx = idx
        elif score > second:
            second = score
    return best_idx, best_score - second


def guild_solve_seal(challenge: dict[str, Any]) -> tuple[list[int] | None, float]:
    """解 Guild Seal：按线索给出的戒指编号映射到符号下标数组。"""
    slides = challenge.get("slides") or []
    if not slides:
        return None, 0.0
    rings = [int(s.get("ring", 0)) for s in slides if isinstance(s, dict)]
    if not rings:
        return None, 0.0
    answer = [0] * (max(rings) + 1)
    min_margin = 9.0
    for slide in slides:
        idx, margin = guild_classify_slide(slide)
        if idx is None:
            return None, 0.0
        answer[int(slide.get("ring", 0))] = idx
        min_margin = min(min_margin, margin)
    return answer, min_margin


def bridge_service(bridge: Bridge, path: str, method: str, args: list[Any] | None = None,
                   with_state: bool = True) -> Any:
    """借用 bridge 的 _call_service 调游戏里的静态服务脚本（如 guild_service）。"""
    resp = bridge.call("callnode", path="/root/LiveSyncBridge", method="_call_service",
                       args=[path, {"method": method, "args": args or []}, with_state])
    outer = resp.get("result")
    if isinstance(outer, dict) and outer.get("ok"):
        return outer.get("result")
    return None


def hero_ascension(bridge: Bridge) -> int:
    """当前角色的飞升次数（0=未飞升）。飞升会重置等级并提高经验需求。"""
    try:
        return int(bridge.call("node", path="/root/HeroState",
                               prop="ascension_count").get("value") or 0)
    except (BridgeError, TypeError, ValueError):
        return 0


def max_accessible_stage(bridge: Bridge, highest_cleared: int) -> int:
    """当前难度实际可刷的最高关卡。

    关卡是按通关进度逐关解锁的（地图 adventure_map 的 nodes[].unlocked 只到
    最高已通+1；新难度也一样），`can_enter_stage` 对未解锁的高关会误报 true，
    不能用它判断。可稳定刷的关卡上限就是最高已通关。
    """
    return max(1, min(107, highest_cleared))


# ------------------------------------------------------------- automation

class Automation:
    """The unattended loop: keep the game alive, then act on it."""

    def __init__(self, rules: dict[str, Any]):
        self.rules = rules
        self.prev_stage: int | None = None
        self.prev_clears: int | None = None
        self.prev_defeats: int | None = None
        self.clears = 0
        self.defeats = 0
        self.lock_stage = int(rules.get("lock_stage", 0) or 0)
        self.last_launch = 0.0
        self.dead_since = 0.0
        self.last_enter = 0.0
        self.last_start = 0.0
        self.last_push = 0.0
        self.unreachable_since = 0.0
        self.last_equip = 0.0
        self.last_museum = 0.0
        self.last_museum_upgrade = 0.0
        self.pushing = False
        saved_next, saved_power = load_push_retry()
        self.next_push_at = saved_next if saved_next > time.time() else 0.0
        self.last_power = saved_power
        self._paused_notice = False
        self._boss_done = False
        self._boss_sig: tuple[int, ...] = ()
        self._boss_try_at = 0.0
        self._boss_pending = False
        self._boss_caption = ""
        self._boss_idle_since = 0.0
        # 启动即生效：如果一上来就卡在瓶颈关（从没通过关），也要能判断
        self.last_clear_at = time.time()
        self._combat_path = ""
        self._last_defeated = -1
        self._last_defeated_at = 0.0
        self._stage_requested_at = 0.0
        self._stage_seen_running = False
        self.last_sell = 0.0
        self.last_material_sell = 0.0
        self.last_clean_storage = 0.0
        self._force_push_from: int | None = None
        self._unsafe_stages: dict[int, float] = {}   # 连续阵亡过的关卡 -> 解除时间
        self._locked_until: dict[int, float] = {}    # locked（首领次数用尽等）关卡 -> 解除时间
        self._stage_fail_logged: dict[int, float] = {}
        self._last_target = 0
        self._clean_storage_hold = False
        self._clean_storage_home_at = 0.0
        self._clean_no_slot_until = 0.0
        self._clean_storage_log = ""
        self._clean_skip: set[str] = set()
        self._salvage_fail_logged = ""
        self.sold_total = 0
        self._shop_path = ""
        self._inventory_hud_path = ""
        self._hunt_rosters: dict[int, dict[str, int]] | None = None
        self._hunt_goals_cache: dict[tuple[str, int], list[int]] = {}
        self._hunt_species_stages: dict[str, list[int]] | None = None
        self._hunt_boss_cache: dict[int, bool] = {}
        self._hunt_can_cache: dict[int, bool] = {}
        self._hunt_bad_stages: set[int] = set()
        self.known_difficulty: int | None = load_saved_difficulty()
        self._diff_check_at = 0.0
        self._gold_wait_logged = False
        self._hunt_stage = 0
        self._hunt_target = ""
        self._hunt_check_at = 0.0
        self._hunt_roster_stage = 0
        self._hunt_logged = ""
        self.last_storage_equip = 0.0
        self._storage_cmp_cache: dict[str, Any] = {}
        self._storage_equip_logged = ""
        self._storage_equip_trip = False
        self._storage_equip_retry_after = 0.0
        self._storage_full_logged_at = 0.0
        self.bench_proc = None
        self._bench_fh = None
        self.last_bench_check = 0.0
        self.gold_bench_proc = None
        self._gold_bench_fh = None
        self.last_gold_bench_check = 0.0
        self.last_guild_check = 0.0
        self.last_guild_claim = 0.0
        self.guild_task_stage = 0
        self.guild_dismantle: dict[str, Any] | None = None
        self.guild_museum_need = 0
        self._guild_dismantle_logged = ""
        self._guild_dismantle_skip_logged = ""
        self._cursed_reroll_skip: dict[str, float] = {}
        self._cursed_reroll_note = ""
        self._claim_pending: dict[str, Any] | None = None
        self._dismantle_pending: dict[str, dict[str, Any]] = {}
        self._guild_sync_hold_until = 0.0
        self._museum_pending_until = 0.0
        self._museum_reserve_note = ""
        self._museum_hold_stage = False
        self._museum_home_at = 0.0
        self._museum_bad_orders: dict[str, float] = load_museum_bad_orders()
        self._smart_guard_logged: set[str] = set()
        self._equip_revert_blocked: set[str] = set()
        self._bench_max_logged = False
        self._bench_defer_logged = False
        self._ascend_path = ""
        self._ascend_next_check = 0.0
        self._ascend_pending_until = 0.0
        self._ascend_from_count = 0
        self._ascend_fail_until = 0.0
        self._ascend_home_at = 0.0
        self._ascend_town_at = 0.0
        self._ascend_notice_key = ""
        self._ascend_craft_until = 0.0
        self._ascend_craft_notice = ""
        self._ascend_hold = False
        self._equip_locked_logged: set[str] = set()
        self._equip_fail_counts: dict[str, int] = {}
        self._equip_skip_until: dict[str, float] = {}
        self._equip_eval_results: list[dict[str, Any]] = []
        self._equip_eval_meta: dict[str, Any] = {}
        self._equip_eval_sig = ""
        self._equip_eval_running = False
        self._equip_eval_generation = 0
        self._equip_eval_started_at = 0.0
        self._equip_eval_done_at = 0.0
        self._equip_eval_retry_at = 0.0
        self._equip_eval_error = ""
        self._equip_eval_lock = threading.Lock()
        self._last_inject_at = 0.0
        self.last_achievement_check = 0.0
        self._ach_pending = ""
        self._ach_pending_at = 0.0
        self._ach_failed_until: dict[str, float] = {}
        self._ach_meta_logged = False
        self._ach_missing_logged = False
        self._steam_seen: set[str] | None = None
        self._ach_home_at = 0.0
        self._ach_open_at = 0.0
        self._ach_trip_started = 0.0
        self._ach_hud_opened = False
        self._ach_force_claim = False
        self._last_guild_upgrade_check = 0.0
        self._last_mail_check = 0.0
        self._mail_path = ""
        self._mail_claim_failed: dict[str, float] = {}
        self._pvp_next_at = 0.0
        self._pvp_ctrl_path = ""
        self._pvp_loadout_ready = False
        self._pvp_fail_logged_at = 0.0
        self._pvp_notice_logged = ""
        self._pvp_summary: dict[str, Any] = {}

    # -- game lifecycle ---------------------------------------------------
    def _reinject_bridge(self, why: str) -> bool:
        """Steam 更新往往会把 pck 换回原版，导致 bridge 消失、所有功能失效。
        这里自动关游戏 -> 刷新官方备份并重新注入 bridge；返回是否注入成功。"""
        now = time.time()
        if now - self._last_inject_at < 45.0:
            return False
        self._last_inject_at = now
        log_line(f"{why} -> 自动重新注入 bridge…")
        if game_running():
            kill_game()
            for _ in range(15):
                if not game_running():
                    break
                time.sleep(1.0)
        ok = ensure_bridge()
        if ok:
            log_line("bridge 已自动适配新版资源包（无需手动处理）")
        else:
            log_line("bridge 自动注入失败，稍后重试（请确认游戏已退出且 MLIPackTool.exe 在助手目录）")
        return ok
    def supervise_game(self) -> None:
        running = game_running()
        STATE["game_running"] = running
        if running:
            self.dead_since = 0.0
            return
        # 游戏不在了：任何重测子进程（经验/金币关）都已经没意义，立刻中止并记失败冷却；
        # 否则它们的“暂停游戏”状态会让主循环卡在暂停分支，游戏永远不重启
        if self.bench_proc is not None or self.gold_bench_proc is not None:
            had_xp = self.bench_proc is not None
            had_gold = self.gold_bench_proc is not None
            self.abort_bench_processes("游戏进程不在了，已中止进行中的重测")
            try:
                if had_xp:
                    self._finish_xp_bench(-1, self.rules)
                if had_gold:
                    self._finish_gold_bench(-1, self.rules)
            except Exception:
                pass
        now = time.time()
        if self.dead_since == 0.0:
            self.dead_since = now
            log_line("游戏进程不在了")
            return
        if now - self.dead_since < 8:
            return
        if not self.rules.get("auto_start_game"):
            return
        if not bridge_installed():
            # 游戏被 Steam 更新覆盖成原版：启动前先自动重新注入，否则会白开一轮
            if now - self._last_inject_at < 60.0:
                return
            if not self._reinject_bridge("检测到游戏资源包是原版（更新覆盖了注入）"):
                return
        if now - self.last_launch < 60:
            return
        self.last_launch = now
        STATE["restarts"] += 1
        clear_crash_reports()      # the kill left a pending report behind
        log_line("正在启动游戏…")
        if launch_game():
            log_line("已通过 Steam 启动游戏")
            self.dead_since = 0.0

    def watchdog(self, error: str) -> None:
        """The game can be alive but stuck (crash dialog, hung script).

        When the bridge stops answering for a while we kill the process and
        start it again, so a crash popup never leaves us stuck.
        """
        now = time.time()
        if self.unreachable_since == 0.0:
            self.unreachable_since = now
            return
        if game_running() and not bridge_installed():
            # 游戏进程在跑但 pck 已是原版（Steam 更新覆盖了注入）：10 秒就重注入，
            # 不用等 90 秒的卡死判定
            if now - self.unreachable_since < 10:
                return
            if now - self._last_inject_at < 45.0:
                return
            self.unreachable_since = 0.0
            self.dead_since = 0.0
            if self._reinject_bridge("检测到游戏更新覆盖了注入（pck 已变回原版）"):
                self.last_launch = time.time()
                STATE["restarts"] += 1
                if launch_game():
                    log_line("已用重新注入的 pck 重启游戏")
            return
        if now - self.unreachable_since < 90:
            return
        if not game_running():
            self.unreachable_since = 0.0
            return
        log_line(f"游戏无响应（{error}），强制重启")
        kill_game()
        self.unreachable_since = 0.0
        self.dead_since = 0.0
        STATE["restarts"] += 1
        time.sleep(3)
        if launch_game():
            log_line("已重新启动游戏")

    def _refresh_inventories(self, bridge: Bridge) -> None:
        """刷新面板用的背包与仓库物品列表、锻造石统计与物品总数。"""
        try:
            STATE["bag"] = bridge.call("bag").get("items", [])
        except BridgeError:
            pass
        try:
            STATE["storage"] = bridge.call("storage").get("items", [])
        except BridgeError:
            pass
        bag = STATE.get("bag") or []
        store = STATE.get("storage") or []
        try:
            mats = live_materials(bridge, bag, store)
        except BridgeError:
            mats = {}
        if mats:
            st = STATE.get("status")
            if isinstance(st, dict):
                st["materials"] = mats
            STATE["materials"] = mats
        # 游戏 item_instances 会残留已分解/已消耗的旧记录，面板只算真正在包/仓/身上的
        equipped = sum(1 for row in (STATE.get("gear") or [])
                       if str(row.get("equipped_id") or ""))
        live_n = len(bag) + len(store) + equipped
        st = STATE.get("status")
        if isinstance(st, dict) and live_n > 0:
            st["instances"] = live_n

    # -- one automation step ----------------------------------------------
    def tick(self) -> None:
        rules = self.rules
        try:
            bridge = open_bridge(rules)
        except BridgeError as exc:
            STATE["connected"] = False
            STATE["last_error"] = str(exc)
            if not STATE.get("paused"):
                self.watchdog(str(exc))
            return
        try:
            STATE["connected"] = True
            STATE["last_error"] = ""
            self.unreachable_since = 0.0

            # ---- pause / stop (F7 / F6 in game, or the panel buttons)
            ctl = bridge.call("control", clear_stop=True)
            STATE["paused"] = bool(ctl.get("paused"))
            # 面板点过“暂停”后即使游戏/助手重启，也保持暂停直到用户点“继续”
            if user_paused() and not STATE["paused"]:
                bridge.call("control", paused=True)
                STATE["paused"] = True
            STATE["stop_requested"] = bool(ctl.get("stop"))
            if ctl.get("stop"):
                log_line("收到停止指令（游戏内 F6 / 面板）")
                STATE["stop_requested"] = True
                try:
                    bridge.call("auto", auto_repeat=False, auto_advance=False)
                    bridge.call("home")
                    log_line("已让角色回城并关闭自动重复")
                except BridgeError:
                    pass
                return
            if STATE["paused"]:
                # 暂停时也让面板保持实时：占用/金币/关卡/背包不再停在暂停前
                try:
                    live = bridge.call("status")
                    if live.get("ok"):
                        STATE["status"] = live
                        STATE["loaded"] = bool(live.get("loaded"))
                    live_stage = bridge.call("stage")
                    if live_stage.get("ok"):
                        STATE["stage"] = live_stage
                except BridgeError:
                    pass
                self._refresh_inventories(bridge)
                # 用户点了暂停：立刻停掉还在切关采样的重测子进程，别等它自然结束
                if user_paused() and (self.bench_proc is not None or self.gold_bench_proc is not None):
                    self.abort_bench_processes("用户已暂停")
                    try:
                        bridge.call("control", paused=True)
                        bridge.call("home")
                    except BridgeError:
                        pass
                    if not self._paused_notice:
                        self._paused_notice = True
                        log_line("已暂停（游戏内按 F7 可继续）；角色回城待命")
                    return
                # 自动重测子进程（经验关/金币关）运行期间会临时暂停游戏；子进程
                # 结束后由主进程收尾：如果用户没有手动按暂停，再恢复自动化
                if self.bench_proc is not None or self.gold_bench_proc is not None:
                    if self.bench_proc is not None:
                        proc, kind = self.bench_proc, "xp"
                    else:
                        proc, kind = self.gold_bench_proc, "gold"
                    rc = proc.poll()
                    if rc is None:
                        return
                    if kind == "xp":
                        self._finish_xp_bench(rc, rules)
                    else:
                        self._finish_gold_bench(rc, rules)
                    if user_paused():
                        self._paused_notice = True
                        return
                    bridge.call("control", paused=False)
                    STATE["paused"] = False
                else:
                    if not self._paused_notice:
                        self._paused_notice = True
                        log_line("已暂停（游戏内按 F7 可继续）；角色回城待命")
                        bridge.call("home")
                    return
            if self._paused_notice:
                self._paused_notice = False
                log_line("已继续挂机")

            status = bridge.call("status")
            # bridge 自带的 materials 只统计本地锻造石；新 status 到手时先沿用上一轮
            # 按背包+仓库算好的实时统计，避免一轮 tick 中途面板回退成旧数字
            prev_mats = STATE.get("materials")
            if isinstance(prev_mats, dict) and prev_mats:
                status["materials"] = prev_mats
            STATE["status"] = status
            if not status.get("ok"):
                return
            STATE["loaded"] = bool(status.get("loaded"))

            if not status.get("loaded"):
                if rules.get("auto_enter"):
                    # one press at a time: hammering the lobby button would
                    # start several scene transitions at once
                    now = time.time()
                    if now - self.last_enter > 30:
                        self.last_enter = now
                        try:
                            res = bridge.call("enter")
                            if res.get("ok"):
                                log_line("已请求进入世界，等待角色加载…")
                            else:
                                # bridge 靠按钮文本找 "Enter world"，但大厅刚
                                # 加载完时文本可能还没本地化（空字符串）。这时
                                # 用同样的文本在整棵树上按一次。
                                alt = bridge.call("press_button", contains=["Enter world"])
                                pressed = alt.get("pressed") or []
                                if pressed:
                                    log_line(f"已按「{pressed[0]}」进入世界，等待角色加载…")
                                else:
                                    # 1.0.1 起角色大厅可能先显示 Retry（连接重试），
                                    # 点一下它会变成 Enter world，下一轮再进
                                    retry = bridge.call("press_button", contains=["Retry"])
                                    rp = retry.get("pressed") or []
                                    if rp:
                                        log_line("角色大厅在重试连接，已点「Retry」，稍后再进")
                                    else:
                                        log_line(f"进不去角色大厅：{res.get('error')}")
                        except BridgeError as exc:
                            log_line(f"进入世界失败：{exc}")
                return

            bridge.call("set", cap=rules.get("rarity_cap", "Common"),
                        keep_from=rules.get("keep_rarity", "Epic"),
                        respect_filter=bool(rules.get("respect_loot_filter", True)))

            # the "welcome back" panel would block the map - close it
            dismissed = bridge.call("dismiss")
            if dismissed.get("pressed"):
                log_line(f"已关闭欢迎回来弹窗（{dismissed.get('pressed')}）")

            # 难度：检测变化并清理旧难度缓存；满足条件自动切更高难度
            self.tick_difficulty(bridge, rules, status)
            # 成就称号：同步进度 / 自动领取已达成的称号（永久属性加成）
            if self.tick_achievements(bridge, rules):
                self._refresh_inventories(bridge)
                return

            # 先看公会契约：它决定当前要刷哪个指定关卡（击杀任务），
            # 也决定后面卖装备/分解/博物馆/推图/经验重测的需求
            self.tick_guild(bridge, rules)
            if self.tick_auto_xp_bench(bridge, rules, status):
                self._refresh_inventories(bridge)
                return
            if self.tick_auto_gold_bench(bridge, rules, status):
                self._refresh_inventories(bridge)
                return
            if self.tick_ascend(bridge, rules, status):
                self._refresh_inventories(bridge)
                return
            self.tick_guild_upgrade(bridge, rules)
            mail_busy = self.tick_mail(bridge, rules, status)
            if not mail_busy:
                self.tick_pvp(bridge, rules, status)
            selling_town = False
            if rules.get("auto_sell", True):
                selling_town = self.tick_sell(bridge, rules)
            equipping_town = False
            if rules.get("auto_equip") and rules.get("auto_equip_storage", True):
                equipping_town = self.tick_equip_storage(bridge, rules)
            museum_hold = False
            if rules.get("auto_museum") or self.guild_museum_need > 0:
                museum_hold = self.tick_museum(bridge, rules)
            else:
                self.refresh_museum(bridge)   # 只读，面板要有数据才看得到进度
            clean_hold = False
            if rules.get("auto_clean_storage", True):
                try:
                    clean_hold = self.tick_clean_storage(bridge, rules, status)
                except BridgeError:
                    clean_hold = False
            if (rules.get("auto_stage") and not selling_town and not equipping_town
                    and not museum_hold and not clean_hold and not mail_busy):
                self.tick_stage(bridge, rules)
            if rules.get("auto_equip"):
                self.tick_equip(bridge, rules)
            if rules.get("auto_museum_upgrade"):
                self.tick_museum_upgrade(bridge, rules)
            self.tick_salvage(bridge, rules, status)
            self._refresh_inventories(bridge)
        except BridgeError as exc:
            STATE["connected"] = False
            STATE["last_error"] = str(exc)
            self.watchdog(str(exc))
        finally:
            bridge.close()

    def combat_defeated(self, bridge: Bridge) -> int | None:
        """本关已击杀的怪物数；读不到返回 None。

        combat_director 的 defeated 是本关累计击杀，切关会归零。它比「多久
        没通关」可靠得多：怪物多、打得慢的关卡照样在涨。
        """
        if self._combat_path:
            res = bridge.call("node", path=self._combat_path, prop="defeated")
            if res.get("ok"):
                return int(res.get("value") or 0)
            self._combat_path = ""
        hits = bridge.call("tree").get("hits", [])
        for hit in hits:
            if "combat_director" in (hit.get("script") or ""):
                self._combat_path = hit["path"]
                res = bridge.call("node", path=self._combat_path, prop="defeated")
                if res.get("ok"):
                    return int(res.get("value") or 0)
                break
        return None

    def _reset_for_new_difficulty(self, bridge: Bridge, rules: dict[str, Any],
                                  old: int, new: int, power: float, cleared: int) -> None:
        """切到新难度后，旧难度的挂机关/冷却/重测缓存都作废，恢复正常推图。"""
        log_line(f"检测到难度变化：{old} → {new}，清理旧难度的挂机关/推图冷却/重测缓存")
        self.next_push_at = 0.0
        self.last_power = power
        self._force_push_from = None
        self._unsafe_stages.clear()
        self._locked_until.clear()
        self._stage_fail_logged.clear()
        try:
            save_push_retry(0.0, power)
        except Exception:
            pass
        self.defeats = 0
        self.pushing = False
        self._boss_done = False
        self._boss_sig = ()
        self._boss_pending = False
        self._boss_caption = ""
        self._boss_idle_since = 0.0
        self._boss_try_at = 0.0
        self.last_bench_check = 0.0
        self.last_gold_bench_check = 0.0
        self._hunt_check_at = 0.0
        self._hunt_stage = 0
        self._hunt_target = ""
        self._hunt_logged = ""
        self._hunt_species_stages = None
        self._gold_wait_logged = False
        STATE["hunt"] = {}
        changed = False
        if int(rules.get("xp_farm_stage") or 0):
            rules["xp_farm_stage"] = 0
            changed = True
        if int(rules.get("gold_farm_stage") or 0):
            rules["gold_farm_stage"] = 0
            changed = True
        if int(rules.get("lock_stage") or 0) > cleared:
            rules["lock_stage"] = 0
            changed = True
        if rules.get("gold_priority"):
            rules["gold_priority"] = False
            changed = True
            log_line("新难度奖励更高，已暂时关闭「刷金币优先」，改为正常推新难度（需要时可在面板重新开启）")
        if changed:
            try:
                save_rules(rules)
            except OSError:
                pass
            STATE["rules"] = rules
        # 清掉旧难度重测留下的失败冷却，让新难度尽量早重新实测
        for path in (xp_bench_meta_file(), gold_bench_meta_file()):
            try:
                if path.exists():
                    meta = json.loads(path.read_text(encoding="utf-8"))
                    if isinstance(meta, dict) and "failed_at" in meta:
                        meta.pop("failed_at", None)
                        path.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
            except (OSError, ValueError):
                pass

    def _close_achievements_hud(self, bridge: Bridge) -> None:
        if not self._ach_hud_opened:
            return
        self._ach_hud_opened = False
        try:
            bridge.call("callnode", path="/root/IslaViva/AchievementsHUD",
                        method="close", args=[])
        except BridgeError:
            pass

    def tick_achievements(self, bridge: Bridge, rules: dict[str, Any],
                          force: bool = False, manual: bool = False) -> bool:
        """同步成就称号进度与 Steam 成就，并自动领取已达成的称号。

        游戏里成就称号要手动在城镇打开「成就」界面点击领取（打开界面后
        WeeklyRanking 才会真正把请求发出去）；这里走游戏自己的
        WeeklyRanking.claim_achievement(id) 服务端流程。
        返回 True 表示正在回城/打开界面/等服务端确认，本轮先别开局。
        """
        now = time.time()
        meta = achievement_metadata()
        if meta.get("error"):
            if not self._ach_meta_logged:
                self._ach_meta_logged = True
                log_line("读取成就数据失败：" + str(meta.get("error")))
            return False
        if manual:
            self._ach_force_claim = True
            force = True

        # 1) 跟踪上一次提交的领取请求（服务端处理约 2~8 秒）
        if self._ach_pending:
            pending = self._ach_pending
            res = bridge.call("callnode", path="/root/WeeklyRanking",
                              method="achievement_ids", args=[])
            owned_ids = res.get("result") if isinstance(res.get("result"), list) else []
            busy = bool(bridge.call("callnode", path="/root/WeeklyRanking",
                                    method="busy", args=[]).get("result"))
            if pending in owned_ids:
                row = meta["titles"].get(pending) or {}
                name = row.get("name") or pending
                bonus = row.get("bonus_text") or ""
                log_line("成就称号已领取：%s%s" % (name, ("（%s）" % bonus) if bonus else ""))
                self._ach_pending = ""
                STATE["achievement_pending"] = ""
                self._ach_trip_started = now
                self.last_achievement_check = 0.0
                # 继续往下扫描：界面还开着，有下一个可领的接着领
            elif now - self._ach_pending_at > 25 and not busy:
                row = meta["titles"].get(pending) or {}
                name = row.get("name") or pending
                log_line("成就称号领取未确认：%s（稍后再试）" % name)
                self._ach_failed_until[pending] = now + 600
                self._ach_pending = ""
                STATE["achievement_pending"] = ""
                self._ach_trip_started = 0.0
                self._ach_force_claim = False
                self.last_achievement_check = 0.0
                self._close_achievements_hud(bridge)
                return False
            else:
                return True

        active_trip = bool(self._ach_trip_started)
        interval = float(rules.get("achievement_check_interval_seconds", 60) or 60)
        if (not force and not active_trip and self.last_achievement_check
                and now - self.last_achievement_check < interval):
            return False
        self.last_achievement_check = now

        state_res = bridge.call("node", path="/root/WeeklyRanking", prop="state")
        if not state_res.get("ok"):
            if not self._ach_missing_logged:
                self._ach_missing_logged = True
                log_line("当前游戏版本没有成就系统（/root/WeeklyRanking 不存在）")
            STATE["achievements"] = {"available": False, "error": "no achievement system"}
            return False
        state = state_res.get("value") if isinstance(state_res.get("value"), dict) else {}
        progress = state.get("achievement_progress") or {}
        owned_res = bridge.call("callnode", path="/root/WeeklyRanking",
                                method="achievement_ids", args=[])
        owned_ids = owned_res.get("result") if isinstance(owned_res.get("result"), list) else []
        bonus_res = bridge.call("callnode", path="/root/WeeklyRanking",
                                method="achievement_points", args=[])
        bonuses = bonus_res.get("result") if isinstance(bonus_res.get("result"), dict) else {}
        steam_res = bridge.call("node", path="/root/HeroState", prop="achievement_progress")
        steam_progress = steam_res.get("value") if isinstance(steam_res.get("value"), dict) else {}

        data = build_achievement_state(progress, owned_ids, bonuses, steam_progress,
                                       self._ach_pending)
        STATE["achievements"] = data
        if data.get("available"):
            done_steam = {i["id"] for i in data["steam"]["items"] if i["done"]}
            if self._steam_seen is None:
                self._steam_seen = done_steam
            else:
                new_ids = done_steam - self._steam_seen
                if new_ids:
                    for item in data["steam"]["items"]:
                        if item["id"] in new_ids:
                            log_line("Steam 成就解锁：%s（%s）"
                                     % (item["name"], item.get("desc") or item["id"]))
                    self._steam_seen = done_steam

        want = (manual or self._ach_force_claim
                or bool(rules.get("auto_claim_achievements", True)))
        if not want:
            self._ach_trip_started = 0.0
            self._close_achievements_hud(bridge)
            return False
        claimable = [c for c in (data.get("claimable") or [])
                     if self._ach_failed_until.get(c["id"], 0.0) <= now]
        if not claimable:
            self._ach_force_claim = False
            self._ach_trip_started = 0.0
            self._close_achievements_hud(bridge)
            return False
        pick = claimable[0]
        if self._ach_trip_started == 0.0:
            self._ach_trip_started = now
        elif now - self._ach_trip_started > 90:
            self._ach_failed_until[pick["id"]] = now + 600
            log_line("成就称号领取超时：%s（稍后再试）" % pick["name"])
            self._ach_trip_started = 0.0
            self._ach_force_claim = False
            self.last_achievement_check = 0.0
            self._close_achievements_hud(bridge)
            return False

        # 2) 领取需要城镇 + 打开「成就」界面：先回城
        stage_info = bridge.call("stage")
        active_level = int(stage_info.get("active_level") or 0)
        town = bridge.call("call", method="constellation_in_town").get("result") is True
        if active_level > 0 or not town:
            if now - self._ach_home_at >= 10:
                self._ach_home_at = now
                log_line("成就称号可领取：%s（%s），先回城领取"
                         % (pick["name"], pick.get("bonus_text") or "属性加成"))
                bridge.call("home")
            return True

        hud_open = bridge.call("node", path="/root/IslaViva/AchievementsHUD",
                               prop="is_open").get("value") is True
        if not hud_open:
            if now - self._ach_open_at >= 5:
                self._ach_open_at = now
                bridge.call("callnode", path="/root/IslaViva/AchievementsHUD",
                            method="open", args=[])
            time.sleep(0.3)
            hud_open = bridge.call("node", path="/root/IslaViva/AchievementsHUD",
                                   prop="is_open").get("value") is True
            if hud_open:
                self._ach_hud_opened = True
            else:
                return True
        if bool(bridge.call("callnode", path="/root/WeeklyRanking",
                            method="busy", args=[]).get("result")):
            return True
        res = bridge.call("callnode", path="/root/WeeklyRanking",
                          method="claim_achievement", args=[pick["id"]])
        if res.get("ok"):
            self._ach_pending = pick["id"]
            self._ach_pending_at = now
            STATE["achievement_pending"] = pick["id"]
            data["pending"] = pick["id"]
            for item in data.get("titles", []):
                if item.get("id") == pick["id"]:
                    item["pending"] = True
            log_line("成就称号可领取：%s（%s），已请求领取"
                     % (pick["name"], pick.get("bonus_text") or "属性加成"))
            return True
        self._ach_failed_until[pick["id"]] = now + 600
        self._ach_trip_started = 0.0
        self._ach_force_claim = False
        self._close_achievements_hud(bridge)
        log_line("成就称号领取失败：%s：%s"
                 % (pick["name"], res.get("error") or "未知错误"))
        return False

    def tick_difficulty(self, bridge: Bridge, rules: dict[str, Any],
                        status: dict[str, Any]) -> None:
        """检测难度变化并做适配；当前难度已通关 107 时自动切到已解锁的更高难度。"""
        try:
            st = bridge.call("stage")
        except BridgeError:
            return
        diff = int(st.get("difficulty") or 0)
        cleared = int(st.get("highest_cleared") or 0)
        if self.known_difficulty is None:
            self.known_difficulty = diff
            save_difficulty(diff)
        elif diff != self.known_difficulty:
            old = self.known_difficulty
            self.known_difficulty = diff
            save_difficulty(diff)
            self._reset_for_new_difficulty(bridge, rules, old, diff,
                                           float(status.get("power") or 0.0), cleared)
        if not rules.get("auto_difficulty", True):
            return
        now = time.time()
        if now - self._diff_check_at < 30:
            return
        self._diff_check_at = now
        if cleared < 107:
            return
        try:
            if not bool(bridge.call("call", method="can_change_difficulty").get("result")):
                return
        except BridgeError:
            return
        target = diff
        for i in range(diff + 1, 13):
            try:
                unlocked = bool(bridge.call("call", method="difficulty_unlocked",
                                            args=[i]).get("result"))
                enter = bool(bridge.call("call", method="can_enter_difficulty",
                                         args=[i]).get("result"))
            except BridgeError:
                break
            if unlocked and enter:
                target = i
        if target <= diff:
            return
        try:
            res = bridge.call("call", method="select_difficulty", args=[target])
            ok = bool(res.get("result", True)) if isinstance(res, dict) else True
        except BridgeError as exc:
            log_line(f"自动切换难度到 {target} 失败：{exc}")
            return
        if ok:
            log_line(f"当前难度 {diff} 已通关 107，检测到更高难度 {target} 已解锁，自动切换难度")
            time.sleep(1.2)
        else:
            log_line(f"更高难度 {target} 已解锁但游戏拒绝切换（可能不在城镇），稍后再试")

    def tick_auto_xp_bench(self, bridge: Bridge, rules: dict[str, Any],
                           status: dict[str, Any]) -> bool:
        """等级/战力明显变化后，自动重跑 xp-bench 找当前最优经验关。

        用独立子进程跑 xp-bench（它会自己暂停游戏侧自动化并切换关卡实测），
        本进程每轮检查子进程是否结束；运行期间返回 True，让主循环别去抢关卡。
        """
        if self.bench_proc is not None:
            rc = self.bench_proc.poll()
            if rc is None:
                return True
            self._finish_xp_bench(rc, rules)
            return False
        if not rules.get("auto_xp_bench"):
            return False
        # 公会契约指定关卡击杀任务进行中：先把任务刷完，再重测经验关。
        # 重测会暂停挂机并逐关切图采样 3~4 分钟，而击杀任务不管测不测都要做，
        # 中途打断只是白耗时间（契约有倒计时，优先保任务）。
        if self.guild_task_stage:
            if not self._bench_defer_logged:
                self._bench_defer_logged = True
                log_line(f"公会契约击杀任务（关卡 {self.guild_task_stage}）进行中，"
                         "完成后再自动重测经验关")
            return False
        self._bench_defer_logged = False
        now = time.time()
        if now - self.last_bench_check < 60:
            return False
        self.last_bench_check = now
        if not status.get("loaded"):
            return False
        try:
            br = bridge.call("boss_route")
            # 只在真正打巡回/即将开打时让路。此前只要 available 非空就一直挡住
            # 重测，而巡回中途被打断后 available 会一直留着剩余首领，重测永远
            # 跑不起来（飞升后正是靠它重新选经验关）。
            if br.get("in_route") or self._boss_pending:
                return False
        except BridgeError:
            return False
        try:
            stg = bridge.call("stage")
        except BridgeError:
            return False
        highest = int(stg.get("highest_cleared") or 0)
        difficulty = int(stg.get("difficulty") or 0)
        if difficulty == 0 and highest < 10:
            return False              # 初始难度早期关卡太少，先推图，别白跑一次失败冷却
        # 新难度虽然只通了 1~6 关，但账号已在低难度通关过，1~107 关都能进；
        # 只要可进入的关卡够多，就立刻允许重测经验关（不用等推到 10 关）
        if max_accessible_stage(bridge, highest) < 3:
            return False
        level = int(status.get("level") or 1)
        power = float(status.get("power") or 0.0)
        asc = hero_ascension(bridge)
        # 满级（required_experience_for_level == 0）时采样永远是 0 经验，
        # 不要再反复启动经验重测子进程打断挂机；经验需求随飞升次数增长，
        # 必须把当前飞升次数传进去（全 0 时 55 次飞升后 81~99 级会被误判满级）
        try:
            need_next = int(bridge.call("call", method="required_experience_for_level",
                                        args=[level, asc]).get("result") or 0)
        except BridgeError:
            need_next = 1
        if need_next <= 0:
            if not self._bench_max_logged:
                self._bench_max_logged = True
                log_line(f"角色已满级（{level} 级），不再自动重测经验关")
            return False
        self._bench_max_logged = False
        meta = load_xp_bench_meta()
        if meta and now - float(meta.get("failed_at", 0) or 0) < 3600:
            return False              # 上次重测失败，1 小时后再试
        due = False
        reason = ""
        if not meta:
            due, reason = True, "首次"
        else:
            try:
                if int(meta.get("difficulty", -1)) != difficulty:
                    due = True
                    reason = f"难度 {meta.get('difficulty', '?')}→{difficulty}"
                elif int(meta.get("ascension", 0) or 0) != asc:
                    due = True
                    reason = f"飞升 {int(meta.get('ascension', 0) or 0)}→{asc}"
                elif level >= int(meta.get("level", 0) or 0) + 2:
                    due, reason = True, f"等级 {meta.get('level')}→{level}"
                elif power >= float(meta.get("power", 0) or 0) * 1.08:
                    due = True
                    reason = f"战力 {float(meta.get('power', 0)):.0f}→{power:.0f}"
                elif now - float(meta.get("at", 0) or 0) > 12 * 3600:
                    due, reason = True, "超过 12 小时"
            except (TypeError, ValueError):
                due, reason = True, "元数据损坏"
        if not due:
            return False
        self._start_xp_bench(reason, rules)
        return self.bench_proc is not None

    def abort_bench_processes(self, reason: str = "") -> None:
        """立即中止正在跑的经验关/金币关实测子进程（用户暂停时用，否则它们会继续切关采样）。"""
        stopped = False
        for attr, fh_attr in (("bench_proc", "_bench_fh"), ("gold_bench_proc", "_gold_bench_fh")):
            proc = getattr(self, attr, None)
            if proc is not None:
                try:
                    if proc.poll() is None:
                        _run_hidden(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                                    capture_output=True)
                        try:
                            proc.wait(timeout=3)
                        except Exception:
                            proc.kill()
                        stopped = True
                except Exception:
                    pass
                setattr(self, attr, None)
            handle = getattr(self, fh_attr, None)
            if handle is not None:
                try:
                    handle.close()
                except OSError:
                    pass
                setattr(self, fh_attr, None)
        if stopped and reason:
            log_line(f"{reason}：已中止进行中的经验/金币关重测")

    def _finish_xp_bench(self, rc: int, rules: dict[str, Any]) -> None:
        """收尾经验重测子进程；失败时记录冷却，避免每 2~3 分钟反复重试。"""
        self.bench_proc = None
        if self._bench_fh is not None:
            try:
                self._bench_fh.close()
            except OSError:
                pass
            self._bench_fh = None
        meta = load_xp_bench_meta()
        if rc == 0:
            best = int(meta.get("best_stage") or 0)
            if best > 0 and int(rules.get("xp_farm_stage") or 0) != best:
                rules["xp_farm_stage"] = best
                try:
                    save_rules(rules)
                except OSError:
                    pass
            log_line(f"自动经验关重测完成（退出码 0）：新冷却期刷经验关 = "
                     f"{rules.get('xp_farm_stage', 0) or '最高已通关'}"
                     f"（实测 {meta.get('best_stage', '?')} 关，详见 xp_bench_auto.log）")
            return
        try:
            meta = dict(meta)
            meta["failed_at"] = time.time()
            xp_bench_meta_file().parent.mkdir(parents=True, exist_ok=True)
            xp_bench_meta_file().write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
        except OSError:
            pass
        log_line(f"自动经验关重测失败（退出码 {rc}，可能已满级或采样无有效数据）："
                 f"保留当前经验关 {rules.get('xp_farm_stage', 0) or '最高已通关'}，60 分钟后再试")

    def _start_xp_bench(self, reason: str, rules: dict[str, Any]) -> None:
        seconds = max(5, int(float(rules.get("xp_bench_seconds", 20))))
        base = ([sys.executable] if getattr(sys, "frozen", False)
                else [sys.executable, str(Path(__file__).resolve())])
        cmd = base + ["xp-bench", "--seconds", str(seconds), "--apply", "--no-resume"]
        try:
            log_path = runtime_dir() / "xp_bench_auto.log"
            log_path.parent.mkdir(parents=True, exist_ok=True)
            self._bench_fh = open(log_path, "ab")
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            env = os.environ.copy()
            env["MLI_STDOUT_LOG"] = str(log_path)   # 无控制台 exe 的子进程靠它保留日志
            self.bench_proc = subprocess.Popen(
                cmd, stdout=self._bench_fh, stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL, creationflags=flags, env=env)
            log_line(f"{reason}：自动重测最优经验关（约 3~4 分钟，详见 xp_bench_auto.log）")
        except Exception as exc:
            self.bench_proc = None
            log_line(f"自动重测经验关启动失败：{exc}")

    def tick_auto_gold_bench(self, bridge: Bridge, rules: dict[str, Any],
                             status: dict[str, Any]) -> bool:
        """刷金币优先模式下，自动实测各关金币/小时并选出最优挂机关卡。"""
        if self.gold_bench_proc is not None:
            rc = self.gold_bench_proc.poll()
            if rc is None:
                return True
            self._finish_gold_bench(rc, rules)
            return False
        if not rules.get("gold_priority"):
            return False
        if self.bench_proc is not None or self.gold_bench_proc is not None:
            return True
        if self.guild_task_stage:
            return False          # 公会击杀任务优先，测完任务再实测金币关
        now = time.time()
        if now - self.last_gold_bench_check < 60:
            return False
        self.last_gold_bench_check = now
        if not status.get("loaded"):
            return False
        try:
            stg = bridge.call("stage")
        except BridgeError:
            return False
        highest = int(stg.get("highest_cleared") or 0)
        difficulty = int(stg.get("difficulty") or 0)
        # 新难度只通了几关也能测（关卡逐关解锁，候选按最高已通关取，避开首领关）
        if max_accessible_stage(bridge, highest) < 2:
            return False
        level = int(status.get("level") or 1)
        power = float(status.get("power") or 0.0)
        asc = hero_ascension(bridge)
        meta = load_gold_bench_meta()
        if meta and now - float(meta.get("failed_at", 0) or 0) < 1800:
            return False              # 上次实测失败，30 分钟后再试
        best = int(rules.get("gold_farm_stage") or 0)
        due = False
        reason = ""
        if best <= 0:
            due, reason = True, "刷金币优先"
        elif not meta:
            due, reason = True, "没有金币关实测记录"
        else:
            try:
                if int(meta.get("difficulty", -1)) != difficulty:
                    due = True
                    reason = f"难度 {meta.get('difficulty', '?')}→{difficulty}"
                elif int(meta.get("ascension", 0) or 0) != asc:
                    due = True
                    reason = f"飞升 {int(meta.get('ascension', 0) or 0)}→{asc}"
                elif level >= int(meta.get("level", 0) or 0) + 2:
                    due, reason = True, f"等级 {meta.get('level')}→{level}"
                elif power >= float(meta.get("power", 0) or 0) * 1.08:
                    due = True
                    reason = f"战力 {float(meta.get('power', 0)):.0f}→{power:.0f}"
                elif now - float(meta.get("at", 0) or 0) > 12 * 3600:
                    due, reason = True, "超过 12 小时"
            except (TypeError, ValueError):
                due, reason = True, "元数据损坏"
        if not due:
            return False
        self._start_gold_bench(reason, rules)
        return self.gold_bench_proc is not None

    def _finish_gold_bench(self, rc: int, rules: dict[str, Any]) -> None:
        self.gold_bench_proc = None
        if self._gold_bench_fh is not None:
            try:
                self._gold_bench_fh.close()
            except OSError:
                pass
            self._gold_bench_fh = None
        meta = load_gold_bench_meta()
        if rc == 0:
            best = int(meta.get("best_stage") or 0)
            if best > 0:
                rules["gold_farm_stage"] = best
                try:
                    save_rules(rules)
                except OSError:
                    pass
                gph = 0.0
                for row in meta.get("results") or []:
                    if int(row.get("stage") or 0) == best:
                        gph = float(row.get("gold_per_hour") or 0.0)
                        break
                log_line(f"金币关实测完成：最优刷金币关卡 = {best}（约 {gph:.0f} 金/小时），"
                         "已切换为金币优先挂机")
            return
        try:
            meta = dict(meta)
            meta["failed_at"] = time.time()
            gold_bench_meta_file().parent.mkdir(parents=True, exist_ok=True)
            gold_bench_meta_file().write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
        except OSError:
            pass
        log_line(f"金币关实测失败（退出码 {rc}）：保留当前金币关 "
                 f"{rules.get('gold_farm_stage', 0) or '未设置'}，30 分钟后再试")

    def _start_gold_bench(self, reason: str, rules: dict[str, Any]) -> None:
        seconds = max(5, int(float(rules.get("gold_bench_seconds", 20))))
        base = ([sys.executable] if getattr(sys, "frozen", False)
                else [sys.executable, str(Path(__file__).resolve())])
        cmd = base + ["gold-bench", "--seconds", str(seconds), "--apply", "--no-resume"]
        try:
            log_path = runtime_dir() / "gold_bench_auto.log"
            log_path.parent.mkdir(parents=True, exist_ok=True)
            self._gold_bench_fh = open(log_path, "ab")
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            env = os.environ.copy()
            env["MLI_STDOUT_LOG"] = str(log_path)
            self.gold_bench_proc = subprocess.Popen(
                cmd, stdout=self._gold_bench_fh, stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL, creationflags=flags, env=env)
            log_line(f"{reason}：开始实测各关金币效率（约 3~5 分钟，详见 gold_bench_auto.log）")
        except Exception as exc:
            self.gold_bench_proc = None
            log_line(f"金币关实测启动失败：{exc}")

    # -- ascension -------------------------------------------------------

    def _find_ascension_client(self, bridge: Bridge) -> str:
        """找到游戏自己的飞升客户端节点（UI 底下那个 ascension_client）。"""
        if self._ascend_path:
            return self._ascend_path
        try:
            hits = bridge.call("tree", pattern="", depth=14).get("hits") or []
        except BridgeError:
            return ""
        for hit in hits:
            if "ascension_client.gd" in str(hit.get("script") or ""):
                self._ascend_path = str(hit.get("path") or "")
                break
        return self._ascend_path

    def _ensure_ascension_stones(self, bridge: Bridge, template: str, missing: int,
                                 gold: float, now: float) -> bool:
        """用包里的飞升石碎片在锻造炉兑换飞升石（25 碎片 + 5 万金币 = 1 个）。"""
        if now < self._ascend_craft_until:
            return False
        recipe = {"ascension_stone": "bound_ascension_stone",
                  "purified_ascension_stone": "bound_purified_ascension_stone"}.get(template)
        if not recipe:
            return False
        shard_tpl = ("ascension_shard" if template == "ascension_stone"
                     else "purified_ascension_shard")
        try:
            shards = int(bridge.call("call", method="ascension_stone_count",
                                     args=[shard_tpl]).get("result") or 0)
        except BridgeError:
            return False
        quote = bridge_service(bridge, "res://hero/craft_material_route.gd", "quote",
                               [recipe, 0.0, "", 1, False], True)
        if not isinstance(quote, dict):
            return False
        mats = quote.get("materials") or {}
        cost_shards = int(float(mats.get(shard_tpl) or 0))
        cost_gold = float(quote.get("gold") or 0.0)
        if cost_shards <= 0:
            return False
        craftable = min(missing, shards // cost_shards)
        if cost_gold > 0:
            craftable = min(craftable, int(gold // cost_gold))
        if craftable <= 0:
            key = f"craft:{template}:{missing}:{shards}:{int(gold)}:{cost_shards}:{int(cost_gold)}"
            if key != self._ascend_craft_notice:
                self._ascend_craft_notice = key
                log_line(f"飞升石还差 {missing} 个；可用飞升石碎片在锻造炉兑换"
                         f"（{shard_tpl} {shards}/{cost_shards}，金币 {gold:.0f}/{cost_gold:.0f}），"
                         "材料够时自动兑换")
            return False
        if str(quote.get("status") or "") != "ready":
            return False
        try:
            before = int(bridge.call("call", method="ascension_stone_count",
                                     args=[template]).get("result") or 0)
            res = bridge.call("forge_craft", recipe=recipe, quantity=craftable)
        except BridgeError as exc:
            self._ascend_craft_until = now + 120.0
            log_line(f"飞升石兑换调用失败：{exc}")
            return False
        payload = res.get("result") if isinstance(res, dict) else None
        status = ""
        if isinstance(payload, dict):
            status = " ".join(str(payload.get(k) or "")
                              for k in ("status", "code", "error", "reason")).strip()
        elif payload:
            status = str(payload)
        if not res.get("ok") or any(x in status.lower() for x in (
                "offline", "not_ready", "missing", "invalid", "failed", "error",
                "battle", "busy", "unavailable", "not_enough")):
            self._ascend_craft_until = now + 60.0
            log_line(f"飞升石兑换未成功（{status or res.get('error') or payload}），稍后重试")
            return False
        after = before
        for _ in range(8):
            time.sleep(1.0)
            try:
                after = int(bridge.call("call", method="ascension_stone_count",
                                        args=[template]).get("result") or 0)
            except BridgeError:
                pass
            if after > before:
                break
        if after > before:
            self._ascend_craft_notice = ""
            extra = f" + {cost_gold:.0f} 金币" if cost_gold > 0 else ""
            log_line(f"飞升石碎片兑换成功：{cost_shards * (after - before)} 个碎片{extra} -> "
                     f"{after - before} 个 {template}（现有 {after} 个）")
            return True
        self._ascend_craft_until = now + 90.0
        log_line(f"飞升石兑换请求已返回（{status or 'pending'}），服务器确认稍后检查")
        return True

    def tick_ascend(self, bridge: Bridge, rules: dict[str, Any],
                    status: dict[str, Any]) -> bool:
        """金币和飞升石足够时，用游戏自己的飞升流程自动飞升。

        只在等级封顶且 HeroState.can_ascend() 为真时出手：先回城停手，再调用
        游戏客户端节点上的 ascend(true, false)，由它向服务器提交并写回执。
        不直接改等级/金币/存档。返回 True 表示本轮别去开新关卡。
        """
        if not rules.get("auto_ascend"):
            return False
        now = time.time()
        count = hero_ascension(bridge)
        if self._ascend_pending_until:
            if count > self._ascend_from_count:
                self._ascend_pending_until = 0.0
                self._ascend_fail_until = 0.0
                self._ascend_town_at = 0.0
                self._ascend_notice_key = ""
                self._ascend_hold = False
                level = int(status.get("level") or 1)
                log_line(f"自动飞升成功：第 {count} 次飞升，等级重置为 {level} 级，"
                         "转为刷经验关卡（战力涨了会提前重试推图）")
                self.next_push_at = now + float(rules.get("push_retry_minutes", 120)) * 60.0
                self.last_power = float(status.get("power") or 0.0)
                save_push_retry(self.next_push_at, self.last_power)
                self._bench_max_logged = False
                return True
            if now >= self._ascend_pending_until:
                self._ascend_pending_until = 0.0
                self._ascend_fail_until = now + 120.0
                self._ascend_hold = False
                log_line("自动飞升等待服务器确认超时（45 秒），120 秒后再检查")
            return True
        if now < self._ascend_fail_until:
            return False
        if not self._ascend_hold and now < self._ascend_next_check:
            return False
        if not self._ascend_hold:
            self._ascend_next_check = now + 15.0
        if not status.get("loaded"):
            return False
        level = int(status.get("level") or 1)
        gold = float(status.get("gold") or 0.0)
        try:
            need_next = int(bridge.call("call", method="required_experience_for_level",
                                        args=[level, count]).get("result") or 0)
        except BridgeError:
            return False
        if need_next > 0:
            self._ascend_notice_key = ""
            self._ascend_hold = False
            return False                 # 还没到本级等级上限，不触发
        target = count + 1
        try:
            gold_need = float(bridge.call("call", method="ascension_gold_cost",
                                          args=[count]).get("result") or 0.0)
            stone_tpl = str(bridge.call("call", method="primary_ascension_stone",
                                        args=[target]).get("result") or "")
            stone_need = int(bridge.call("call", method="primary_ascension_cost",
                                         args=[target]).get("result") or 0)
            stone_have = int(bridge.call("call", method="ascension_stone_count",
                                         args=[stone_tpl]).get("result") or 0) if stone_tpl else 0
            can = bool(bridge.call("call", method="can_ascend").get("result"))
        except BridgeError:
            return False
        # 飞升石不够时先用包里的飞升石碎片在锻造炉兑换（25 碎片 + 5 万金币 = 1 个）
        if stone_tpl in ("ascension_stone", "purified_ascension_stone") and stone_have < stone_need:
            if self._ensure_ascension_stones(bridge, stone_tpl, stone_need - stone_have, gold, now):
                return True
        materials_ready = (gold >= gold_need and stone_have >= stone_need)
        if not can and not materials_ready:
            key = f"wait:{count}:{int(gold)}:{stone_have}:{int(gold_need)}:{stone_need}"
            if key != self._ascend_notice_key:
                self._ascend_notice_key = key
                log_line(f"已满级（{level} 级），等飞升材料：金币 {gold:.0f}/{gold_need:.0f}，"
                         f"{stone_tpl or '飞升石'} {stone_have}/{stone_need}；够了会自动飞升")
            self._ascend_hold = False
            return False
        # 注意：HeroState.can_ascend() 在关卡/战斗中会返回 false（回城才为 true），
        # 所以材料够了就要先进 hold 并回城，回城后再确认 can_ascend 并飞升
        if materials_ready or can:
            self._ascend_hold = True
        # 材料够了：要先回城停手，再走游戏自己的飞升客户端
        try:
            town = bridge.call("call", method="constellation_in_town").get("result") is True
        except BridgeError:
            town = False
        if not town:
            self._ascend_town_at = 0.0
            if now - self._ascend_home_at >= 10:
                self._ascend_home_at = now
                try:
                    bridge.call("home")
                except BridgeError:
                    pass
                log_line(f"飞升材料已够（金币 {gold:.0f}/{gold_need:.0f}，{stone_tpl} "
                         f"{stone_have}/{stone_need}），回城准备自动飞升")
            return True
        if not self._ascend_town_at:
            self._ascend_town_at = now
            return True                  # 进城后等一下，让关卡结算收尾
        if now - self._ascend_town_at < 3.0:
            return True
        if not can:
            try:
                can = bool(bridge.call("call", method="can_ascend").get("result"))
            except BridgeError:
                can = False
            if not can:
                self._ascend_hold = False
                self._ascend_town_at = 0.0
                self._ascend_fail_until = now + 120.0
                key = f"town:{count}:{int(gold)}:{stone_have}:{int(gold_need)}:{stone_need}"
                if key != self._ascend_notice_key:
                    self._ascend_notice_key = key
                    log_line("已回城但游戏判定 can_ascend=False"
                             "（可能还缺净化飞升石/在线确认或关卡结算未完成），120 秒后再试")
                return False
        path = self._find_ascension_client(bridge)
        if not path:
            if now - self._ascend_home_at >= 30:
                self._ascend_home_at = now
                log_line("找不到游戏内飞升客户端节点，暂不能自动飞升")
            return False
        try:
            res = bridge.call("callnode", path=path, method="ascend", args=[True, False])
        except BridgeError as exc:
            self._ascend_path = ""
            self._ascend_fail_until = now + 60.0
            self._ascend_hold = False
            log_line(f"自动飞升调用失败：{exc}")
            return True
        payload = res.get("result")
        code = ""
        if isinstance(payload, dict):
            code = " ".join(str(payload.get(k) or "")
                            for k in ("status", "code", "error", "reason")).strip()
        elif payload:
            code = str(payload)
        if not res.get("ok") or any(x in code.lower() for x in (
                "not_enough", "requirements", "run_already", "progression", "conflict", "restricted")):
            self._ascend_fail_until = now + 120.0
            self._ascend_hold = False
            self._ascend_town_at = 0.0
            log_line(f"自动飞升被游戏拒绝：{code or res.get('error') or payload}")
            return True
        self._ascend_from_count = count
        self._ascend_pending_until = now + 45.0
        self._ascend_hold = False
        log_line(f"已满足飞升条件（金币 {gold:.0f} + {stone_tpl} {stone_have} 个），"
                 f"已发起第 {target} 次飞升…")
        for _ in range(5):
            time.sleep(1.0)
            if hero_ascension(bridge) > count:
                break
        return True

    def tick_guild_upgrade(self, bridge: Bridge, rules: dict[str, Any]) -> None:
        """用现有公会代币把已解锁的永久能力升级点满（按 rank 从低到高，尽量多升几级）。
        游戏购买是异步生效的；若报 "Unable to verify Steam inventory. Please refresh."
        先调用 OnlineEconomy.fetch_inventory(true) 再重试。"""
        if not rules.get("auto_guild_upgrade", True):
            return
        now = time.time()
        if now - self._last_guild_upgrade_check < float(rules.get("guild_upgrade_interval_seconds", 60)):
            return
        self._last_guild_upgrade_check = now
        try:
            gp = bridge.call("node", path="/root/HeroState", prop="guild_progress").get("value") or {}
        except BridgeError:
            return
        if float(gp.get("tokens") or 0.0) <= 0:
            return
        bought = 0
        spent = 0
        for _ in range(15):          # 单轮最多 15 级，避免长时间阻塞主循环
            try:
                gp = bridge.call("node", path="/root/HeroState", prop="guild_progress").get("value") or {}
            except BridgeError:
                break
            tokens = float(gp.get("tokens") or 0.0)
            if tokens <= 0:
                break
            ups = gp.get("upgrades") or {}
            cand = None
            for rank in range(1, 11):
                for idx in range(3):
                    iid = f"permanent_{rank}_{idx}"
                    lvl = int(float(ups.get(iid) or 0))
                    if lvl >= 10:
                        continue
                    try:
                        err = bridge_service(bridge, "res://hero/guild_service.gd",
                                             "purchase_error", [iid], True)
                    except BridgeError:
                        err = "err"
                    if isinstance(err, str) and "Steam inventory" in err:
                        try:
                            bridge.call("callnode", path="/root/OnlineEconomy",
                                        method="fetch_inventory", args=[True])
                            time.sleep(1.2)
                            err = bridge_service(bridge, "res://hero/guild_service.gd",
                                                 "purchase_error", [iid], True)
                        except BridgeError:
                            break
                    if err in ("", None):
                        cand = (iid, lvl)
                        break
                if cand:
                    break
            if cand is None:
                break
            iid, lvl = cand
            try:
                bridge_service(bridge, "res://hero/guild_service.gd", "buy", [iid], True)
            except BridgeError:
                break
            ok = False
            for _ in range(20):
                time.sleep(0.25)
                try:
                    g2 = bridge.call("node", path="/root/HeroState", prop="guild_progress").get("value") or {}
                except BridgeError:
                    break
                lvl2 = int(float((g2.get("upgrades") or {}).get(iid) or 0))
                if lvl2 > lvl:
                    ok = True
                    bought += 1
                    spent += int(tokens - float(g2.get("tokens") or 0.0))
                    break
            if not ok:
                break
        if bought:
            try:
                g = bridge.call("node", path="/root/HeroState", prop="guild_progress").get("value") or {}
                left = float(g.get("tokens") or 0.0)
            except BridgeError:
                left = 0.0
            log_line(f"公会能力升级：自动点了 {bought} 级（花费约 {spent} 代币，剩余 {left:.0f} 代币）")

    def _find_mail_hud(self, bridge: Bridge) -> str:
        if self._mail_path:
            return self._mail_path
        try:
            hits = bridge.call("tree", pattern="", depth=16).get("hits") or []
        except BridgeError:
            return ""
        for hit in hits:
            if str(hit.get("script") or "").endswith("mail_hud.gd"):
                self._mail_path = str(hit.get("path") or "")
                break
        return self._mail_path

    def tick_mail(self, bridge: Bridge, rules: dict[str, Any],
                  status: dict[str, Any]) -> bool:
        """定期刷新邮箱并领取未领邮件（公会契约阶段奖励、等级奖励等）。
        打开邮箱界面触发 _load 刷新（列表异步加载，轮询 _messages）；再逐封调
        _claim_message（服务器逐封处理，约几秒确认）。返回 True 表示本轮处理过邮件。"""
        if not rules.get("auto_mail_claim", True):
            return False
        now = time.time()
        if now - self._last_mail_check < float(rules.get("mail_check_interval_seconds", 180)):
            return False
        if not status.get("loaded"):
            return False
        self._last_mail_check = now
        path = self._find_mail_hud(bridge)
        if not path:
            return False
        try:
            bridge.call("callnode", path=path, method="open", args=[])
        except BridgeError:
            self._mail_path = ""
            return False
        claimed = 0
        worked = False
        try:
            for _ in range(4):          # 单轮最多领 4 封，避免长时间阻塞
                msgs: list[dict[str, Any]] = []
                end = time.time() + 6.0
                while time.time() < end:
                    time.sleep(0.7)
                    try:
                        msgs = bridge.call("node", path=path, prop="_messages").get("value") or []
                    except BridgeError:
                        msgs = []
                    if msgs:
                        break
                un = [m for m in msgs if isinstance(m, dict) and not m.get("claimed")
                      and now >= self._mail_claim_failed.get(str(m.get("id") or ""), 0.0)]
                if not un:
                    break
                target = un[0]
                tid = str(target.get("id") or "")
                try:
                    bridge.call("callnode", path=path, method="_claim_message", args=[target])
                except BridgeError:
                    break
                worked = True
                ok = False
                deadline = time.time() + 12.0
                while time.time() < deadline:
                    time.sleep(1.0)
                    try:
                        msgs2 = bridge.call("node", path=path, prop="_messages").get("value") or []
                    except BridgeError:
                        msgs2 = []
                    same = next((m for m in msgs2 if isinstance(m, dict)
                                 and str(m.get("id")) == tid), None)
                    if isinstance(same, dict) and same.get("claimed"):
                        ok = True
                        break
                if ok:
                    claimed += 1
                    log_line(f"邮箱领取成功：{target.get('title') or '邮件'} "
                             f"（{len(target.get('attachments') or [])} 项附件）")
                    continue
                self._mail_claim_failed[tid] = time.time() + 600
                log_line(f"邮箱领取未确认：{target.get('title') or '邮件'}"
                         "（可能背包空间不足或服务器延迟，10 分钟后再试）")
                break
        finally:
            try:
                bridge.call("callnode", path=path, method="close", args=[])
            except BridgeError:
                pass
        if claimed:
            log_line(f"邮箱刷新并领取了 {claimed} 封邮件")
        return worked

    # -- daily pvp (Colosseum) -------------------------------------------

    def _pvp_find(self, bridge: Bridge, suffix: str, depth: int = 4) -> str:
        try:
            hits = bridge.call("tree", pattern="", depth=depth).get("hits") or []
        except BridgeError:
            return ""
        for hit in hits:
            if str(hit.get("script") or "").endswith(suffix):
                return str(hit.get("path") or "")
        return ""

    def _pvp_prop(self, bridge: Bridge, path: str, prop: str) -> Any:
        try:
            return bridge.call("node", path=path, prop=prop).get("value")
        except BridgeError:
            return None

    @staticmethod
    def _pvp_next_delay(entries: Any) -> float:
        """按服务器 next_at/server_now 算下张入场券恢复还要多久（秒）。"""
        try:
            na = float(entries.get("next_at") or 0)
            sn = float(entries.get("server_now") or 0)
            if na > 0 and sn > 0:
                d = (na - sn) / 1000.0
                if 0 < d < 86400:
                    return d + 30.0
        except Exception:
            pass
        return 0.0

    def _pvp_ensure_loadout(self, bridge: Bridge, ctrl: str) -> bool:
        """打开一次 PvP 配装窗口检查是否已有进攻配装；没有就让游戏自己的
        配装界面从史诗以上装备和已装备技能里建一套并保存。"""
        lo = self._pvp_find(bridge, "ui/pvp_loadouts.gd", 4)
        if not lo:
            try:
                bridge.call("callnode", path=ctrl, method="_open_loadouts", args=[])
            except BridgeError:
                return False
            end = time.time() + 7.0
            while time.time() < end:
                time.sleep(0.35)
                lo = self._pvp_find(bridge, "ui/pvp_loadouts.gd", 4)
                if lo:
                    break
        if not lo:
            return False
        presets = self._pvp_prop(bridge, lo, "_presets") or []
        ready = False
        for p in presets:
            if (isinstance(p, dict) and int(p.get("role") or 0) == 1
                    and len(p.get("skills") or []) == 4 and (p.get("gear") or {})):
                ready = True
                break
        if not ready:
            try:
                ready = self._pvp_build_loadout(bridge, lo, presets)
            except BridgeError:
                ready = False
        try:
            bridge.call("callnode", path=lo, method="request_close", args=[])
        except BridgeError:
            pass
        end = time.time() + 4.0
        while time.time() < end:
            time.sleep(0.3)
            if not self._pvp_find(bridge, "ui/pvp_loadouts.gd", 4):
                break
        return ready

    def _pvp_build_loadout(self, bridge: Bridge, lo: str,
                           presets: list[Any]) -> bool:
        skills: list[str] = []
        try:
            eq = bridge.call("node", path="/root/HeroState",
                             prop="equipped_skills").get("value") or []
            skills = [str(s) for s in eq if s]
            ranks = bridge.call("node", path="/root/HeroState",
                                prop="skill_upgrade_ranks").get("value") or {}
            if isinstance(ranks, dict):
                for sid in ranks:
                    if len(skills) >= 4:
                        break
                    if str(sid) not in skills:
                        skills.append(str(sid))
        except BridgeError:
            return False
        skills = skills[:4]
        if len(skills) < 4:
            return False
        items = self._pvp_prop(bridge, lo, "_items") or {}
        if not isinstance(items, dict) or not items:
            return False
        idx = 0
        for i, p in enumerate(presets):
            if (isinstance(p, dict) and not (p.get("gear") or {})
                    and not (p.get("skills") or []) and int(p.get("role") or 0) == 0):
                idx = i
                break
        bridge.call("callnode", path=lo, method="_select_loadout", args=[idx])
        bridge.call("callnode", path=lo, method="_set_tab", args=[False])
        slot_order = ["weapon", "offhand", "helmet", "chest", "pants", "boots",
                      "wings", "ring_1", "ring_2", "earring_1", "earring_2",
                      "mount", "relic"]

        def fits(slot: str, item_slot: str) -> bool:
            if slot == item_slot:
                return True
            if slot.startswith("ring_") and item_slot.startswith("ring_"):
                return True
            if slot.startswith("earring_") and item_slot.startswith("earring_"):
                return True
            return False

        used: set[str] = set()
        for slot in slot_order:
            cands: list[tuple[float, str]] = []
            for iid, wrap in items.items():
                if str(iid) in used or not isinstance(wrap, dict):
                    continue
                data = wrap.get("data") or {}
                if not isinstance(data, dict):
                    continue
                if not fits(slot, str(data.get("slot") or "")):
                    continue
                cands.append((float(data.get("item_level") or 0.0), str(iid)))
            if not cands:
                continue
            cands.sort(key=lambda x: -x[0])
            iid = cands[0][1]
            bridge.call("callnode", path=lo, method="_select_slot", args=[slot])
            bridge.call("callnode", path=lo, method="_equip", args=[iid])
            used.add(iid)
            time.sleep(0.15)
        bridge.call("callnode", path=lo, method="_set_tab", args=[True])
        drafts = self._pvp_prop(bridge, lo, "_drafts") or {}
        cur = list(((drafts.get(str(idx)) or {}).get("skills") or []))
        for sid in skills:
            if sid in cur:
                continue
            bridge.call("callnode", path=lo, method="_toggle_skill", args=[sid])
            time.sleep(0.15)
        bridge.call("callnode", path=lo, method="_set_role", args=[1, idx])
        time.sleep(0.2)
        bridge.call("callnode", path=lo, method="_save_active", args=[])
        end = time.time() + 8.0
        saved = False
        while time.time() < end:
            time.sleep(0.5)
            msg = str(self._pvp_prop(bridge, lo, "_message") or "")
            presets2 = self._pvp_prop(bridge, lo, "_presets") or []
            p2 = presets2[idx] if idx < len(presets2) else {}
            if (isinstance(p2, dict) and int(p2.get("role") or 0) == 1
                    and len(p2.get("skills") or []) == 4 and (p2.get("gear") or {})):
                saved = True
                if ("服务器" in msg) or ("server" in msg.lower()):
                    break
        if saved:
            log_line("PvP 进攻配装已自动建立并保存（史诗以上装备 + 已装备技能）")
        return saved

    def tick_pvp(self, bridge: Bridge, rules: dict[str, Any],
                 status: dict[str, Any]) -> None:
        """每日 PvP 斗兽场：消耗可用入场券挑战 PvP 战力最低的对手，
        跳过回放直接领取结算。斗兽场界面叠在游戏上，挂机不受影响。"""
        if not rules.get("auto_pvp", True):
            return
        now = time.time()
        if now < self._pvp_next_at:
            return
        if not status.get("loaded"):
            return
        ctrl = self._pvp_ctrl_path
        if ctrl:
            try:
                chk = bridge.call("node", path=ctrl, prop="is_open")
                if not chk.get("ok"):
                    ctrl = ""
            except BridgeError:
                ctrl = ""
        if not ctrl:
            ctrl = self._pvp_find(bridge, "ui/pvp_colosseum_controller.gd", 3)
            self._pvp_ctrl_path = ctrl
        if not ctrl:
            self._pvp_next_at = now + 300.0
            return
        # 玩家自己打开着斗兽场/正在对决时不抢操作
        if bool(self._pvp_prop(bridge, ctrl, "is_open")):
            self._pvp_next_at = now + 120.0
            return
        if self._pvp_prop(bridge, ctrl, "duel_screen") not in (None, ""):
            self._pvp_next_at = now + 120.0
            return
        self._pvp_next_at = now + float(rules.get("pvp_interval_seconds", 900))
        cl = ctrl + "/ColosseumClient"
        duel_path = ctrl + "/ColosseumDuel"
        hud = ctrl + "/ColosseumHUD"
        fights = 0
        wins = losses = draws = 0
        opened = False
        try:
            try:
                bridge.call("callnode", path=ctrl, method="open", args=[])
            except BridgeError:
                self._pvp_next_at = now + 300.0
                return
            opened = True
            entries: dict[str, Any] = {}
            end = time.time() + 10.0
            while time.time() < end:
                time.sleep(0.4)
                v = self._pvp_prop(bridge, ctrl, "_entries")
                if isinstance(v, dict) and "available" in v:
                    entries = v
                    break
            if not entries:
                try:
                    bridge.call("callnode", path=cl, method="request_entries", args=[])
                except BridgeError:
                    pass
                end = time.time() + 6.0
                while time.time() < end:
                    time.sleep(0.4)
                    v = self._pvp_prop(bridge, ctrl, "_entries")
                    if isinstance(v, dict) and "available" in v:
                        entries = v
                        break
            if not entries:
                return
            avail0 = int(float(entries.get("available") or 0))
            if avail0 <= 0:
                self._pvp_summary = {"entries": 0, "at": time.time()}
                STATE["pvp"] = self._pvp_summary
                delay = self._pvp_next_delay(entries)
                self._pvp_next_at = time.time() + max(
                    float(rules.get("pvp_interval_seconds", 900)), delay)
                return
            if not self._pvp_loadout_ready:
                if not self._pvp_ensure_loadout(bridge, ctrl):
                    if time.time() - self._pvp_fail_logged_at > 1800:
                        self._pvp_fail_logged_at = time.time()
                        log_line("自动 PvP 暂不可用：没有可用的进攻配装/史诗以上装备")
                    self._pvp_next_at = time.time() + 300.0
                    return
                self._pvp_loadout_ready = True
            # 请求对手列表（5 名候选中取 PvP 战力最低的）
            profs = self._pvp_prop(bridge, ctrl, "_rival_profiles") or {}
            if not isinstance(profs, dict) or not profs:
                try:
                    bridge.call("callnode", path=cl, method="request_rivals", args=[True])
                except BridgeError:
                    pass
                end = time.time() + 10.0
                while time.time() < end:
                    time.sleep(0.5)
                    v = self._pvp_prop(bridge, ctrl, "_rival_profiles")
                    if isinstance(v, dict) and v:
                        profs = v
                        break
                time.sleep(1.5)
                profs = self._pvp_prop(bridge, ctrl, "_rival_profiles") or profs
            # 等自己的资料/荣誉币加载完，否则 HUD 初值（-1/0）会把增减算错
            end = time.time() + 6.0
            while time.time() < end:
                ev = self._pvp_prop(bridge, hud, "elo")
                hv = self._pvp_prop(bridge, hud, "honor_balance")
                if isinstance(ev, (int, float)) and ev > 0 and hv is not None:
                    break
                time.sleep(0.4)
            start_elo = self._pvp_prop(bridge, hud, "elo")
            start_honor = self._pvp_prop(bridge, hud, "honor_balance")
            tried: set[str] = set()
            while fights < 8:
                cur_entries = self._pvp_prop(bridge, ctrl, "_entries") or entries
                avail = int(float(cur_entries.get("available") or 0))
                if avail <= 0:
                    break
                self_id = str(self._pvp_prop(bridge, ctrl, "_self_id") or "")
                profs = self._pvp_prop(bridge, ctrl, "_rival_profiles") or profs or {}
                cands: list[tuple[float, str, str]] = []
                if isinstance(profs, dict):
                    for k, v in profs.items():
                        if str(k) == self_id or str(k) in tried or not isinstance(v, dict):
                            continue
                        cands.append((float(v.get("pvp_power") or 0.0), str(k),
                                      str(v.get("name") or "")))
                if not cands:
                    try:
                        bridge.call("callnode", path=cl, method="request_rivals", args=[True])
                    except BridgeError:
                        break
                    time.sleep(2.0)
                    profs = self._pvp_prop(bridge, ctrl, "_rival_profiles") or {}
                    for k, v in (profs.items() if isinstance(profs, dict) else []):
                        if str(k) == self_id or str(k) in tried or not isinstance(v, dict):
                            continue
                        cands.append((float(v.get("pvp_power") or 0.0), str(k),
                                      str(v.get("name") or "")))
                if not cands:
                    break
                cands.sort(key=lambda x: x[0])
                _, rid, rname = cands[0]
                tried.add(rid)
                try:
                    bridge.call("callnode", path=ctrl, method="_fight", args=[rid])
                except BridgeError:
                    break
                end = time.time() + 12.0
                ds = False
                while time.time() < end:
                    time.sleep(0.45)
                    v = self._pvp_prop(bridge, ctrl, "duel_screen")
                    if v not in (None, "") or bridge.call(
                            "node", path=duel_path).get("ok"):
                        ds = True
                        break
                if not ds:
                    notice = ""
                    try:
                        notice = str(bridge.call(
                            "callnode", path=hud, method="notice_text",
                            args=[]).get("result") or "")
                    except BridgeError:
                        notice = ""
                    key = notice or "no_duel"
                    if key != self._pvp_notice_logged:
                        self._pvp_notice_logged = key
                        log_line(f"PvP 对决未开始：{notice or '服务器未返回对决'}")
                    self._pvp_next_at = time.time() + 180.0
                    break
                phase: Any = None
                end = time.time() + 15.0
                while time.time() < end:
                    time.sleep(0.4)
                    phase = self._pvp_prop(bridge, duel_path, "phase")
                    if isinstance(phase, (int, float)) and phase >= 2:
                        break
                try:
                    bridge.call("callnode", path=duel_path, method="_finish", args=[True])
                except BridgeError:
                    pass
                end = time.time() + 6.0
                while time.time() < end:
                    time.sleep(0.4)
                    if (self._pvp_prop(bridge, duel_path, "_result_window") is not None
                            or self._pvp_prop(bridge, duel_path, "phase") == 3):
                        break
                outcome = ""
                try:
                    txts = bridge.call("texts", path=duel_path).get("texts") or []
                except BridgeError:
                    txts = []
                for t in txts:
                    if not t.get("visible"):
                        continue
                    tx = str(t.get("text") or "").strip()
                    if tx in ("胜利", "Victory", "Victoria"):
                        outcome = "win"
                        break
                    if tx in ("失败", "Defeat", "Derrota"):
                        outcome = "loss"
                        break
                    if tx in ("平局", "Draw", "Empate"):
                        outcome = "draw"
                        break
                try:
                    bridge.call("callnode", path=duel_path, method="_claim_result", args=[])
                except BridgeError:
                    pass
                end = time.time() + 6.0
                while time.time() < end:
                    time.sleep(0.4)
                    if self._pvp_prop(bridge, ctrl, "duel_screen") in (None, ""):
                        break
                fights += 1
                if outcome == "win":
                    wins += 1
                elif outcome == "loss":
                    losses += 1
                elif outcome == "draw":
                    draws += 1
                try:
                    bridge.call("callnode", path=cl, method="request_entries", args=[])
                except BridgeError:
                    pass
                new_avail = avail
                end = time.time() + 5.0
                while time.time() < end:
                    time.sleep(0.4)
                    e2 = self._pvp_prop(bridge, ctrl, "_entries")
                    if isinstance(e2, dict) and "available" in e2:
                        new_avail = int(float(e2.get("available") or 0))
                        if new_avail < avail or new_avail == 0:
                            break
                if new_avail >= avail:
                    break
            if fights > 0:
                try:
                    e3 = self._pvp_prop(bridge, ctrl, "_entries") or {}
                    left = int(float(e3.get("available") or 0))
                except Exception:
                    e3 = {}
                    left = 0
                if left <= 0:
                    self._pvp_next_at = time.time() + max(
                        float(rules.get("pvp_interval_seconds", 900)),
                        self._pvp_next_delay(e3))
                elo = self._pvp_prop(bridge, hud, "elo")
                honor = self._pvp_prop(bridge, hud, "honor_balance")
                parts = []
                if wins:
                    parts.append(f"{wins} 胜")
                if losses:
                    parts.append(f"{losses} 负")
                if draws:
                    parts.append(f"{draws} 平")
                detail = "、".join(parts) if parts else "已结算"
                extra = ""
                if isinstance(elo, (int, float)) and elo > 0:
                    if isinstance(start_elo, (int, float)) and start_elo > 0:
                        d = int(elo) - int(start_elo)
                        extra += f"，Elo {int(start_elo)}→{int(elo)}（{d:+d}）"
                    else:
                        extra += f"，Elo {int(elo)}"
                if isinstance(honor, (int, float)):
                    if isinstance(start_honor, (int, float)) and 0 <= start_honor <= honor:
                        dh = int(honor) - int(start_honor)
                        extra += f"，荣誉币 +{dh}（{int(honor)}）"
                    elif (wins + losses + draws) == fights:
                        extra += f"，荣誉币 +{fights + 2 * wins}（{int(honor)}）"
                log_line(f"每日 PvP：完成 {fights} 场（{detail}），剩 {left} 张入场券{extra}")
                self._pvp_summary = {"entries": left, "fights": fights, "wins": wins,
                                     "losses": losses, "draws": draws,
                                     "elo": elo, "honor": honor, "at": time.time()}
                STATE["pvp"] = self._pvp_summary
        finally:
            if opened:
                try:
                    bridge.call("callnode", path=ctrl, method="close", args=[])
                except BridgeError:
                    pass

    def _status_power(self, bridge: Bridge) -> float:
        """游戏当前显示的总战力（与游戏内面板一致）。"""
        try:
            return float(bridge.call("status").get("power") or 0.0)
        except BridgeError:
            return 0.0

    def _cache_current_roster(self, bridge: Bridge, stage: int) -> None:
        """在关卡里时顺手把该关的刷怪物种构成记进缓存（每关只记一次）。"""
        if stage <= 0 or stage == self._hunt_roster_stage:
            return
        cp = ""
        try:
            for hit in bridge.call("tree", pattern="", depth=16).get("hits", []):
                if "combat_director" in str(hit.get("script") or ""):
                    cp = str(hit.get("path") or "")
                    break
            if not cp:
                return
            props = bridge.call("node", path=cp).get("props") or {}
            sched = props.get("schedule") or []
        except BridgeError:
            return
        if not isinstance(sched, list) or not sched:
            return
        comp: dict[str, int] = {}
        for x in sched:
            if isinstance(x, dict):
                sp = str(x.get("species") or "")
                if sp:
                    comp[sp] = comp.get(sp, 0) + 1
        if not comp:
            return
        self._hunt_roster_stage = stage
        if self._hunt_rosters is None:
            self._hunt_rosters = load_hunting_rosters()
        if self._hunt_rosters.get(stage) != comp:
            self._hunt_rosters[stage] = comp
            save_hunting_rosters(self._hunt_rosters)

    def _hunt_goals(self, bridge: Bridge, species: str, difficulty: int) -> list[int]:
        key = (species, difficulty)
        goals = self._hunt_goals_cache.get(key)
        if goals is None:
            try:
                g = bridge_service(bridge, "res://hero/hunting_catalog.gd", "goals",
                                   [species, difficulty], False)
            except BridgeError:
                g = None
            try:
                goals = sorted(int(x) for x in (g or []) if isinstance(x, (int, float)))
            except (TypeError, ValueError):
                goals = []
            self._hunt_goals_cache[key] = goals
        return goals

    def _hunt_progress(self, bridge: Bridge) -> list[tuple[int, str]]:
        """[(距离下一阶还差几只, 物种)]，按离升阶从近到远排（满阶的物种不算）。

        图鉴击杀与升阶目标按难度分开算：新难度要用 hunting_by_difficulty[当前难度]
        的击杀数，不能拿旧难度的总击杀去套新难度门槛。
        """
        try:
            byd = bridge.call("node", path="/root/HeroState",
                              prop="hunting_by_difficulty").get("value") or {}
            difficulty = int(bridge.call("node", path="/root/HeroState",
                                         prop="difficulty").get("value") or 0)
        except (BridgeError, TypeError, ValueError):
            return []
        kills = byd.get(str(difficulty)) if isinstance(byd, dict) else None
        if not isinstance(kills, dict) or not kills:
            return []
        out: list[tuple[int, str]] = []
        for sp, k in kills.items():
            try:
                n = int(float(k))
            except (TypeError, ValueError):
                continue
            goals = self._hunt_goals(bridge, str(sp), difficulty)
            rank = sum(1 for g in goals if n >= g)
            if rank < len(goals):
                out.append((goals[rank] - n, str(sp)))
        out.sort()
        return out

    def _hunt_is_boss_stage(self, bridge: Bridge, stage: int) -> bool:
        boss = self._hunt_boss_cache.get(stage)
        if boss is None:
            try:
                cap = str(bridge.call("call", method="boss_stage_caption",
                                      args=[stage]).get("result") or "")
            except BridgeError:
                cap = ""
            boss = bool(cap)
            self._hunt_boss_cache[stage] = boss
        return boss

    def _hunt_can_enter(self, bridge: Bridge, stage: int) -> bool:
        """自动狩猎可选的常规关卡：不是首领关、没被锁、且当前真的能进。"""
        if stage in self._hunt_bad_stages:
            return False
        cached = self._hunt_can_cache.get(stage)
        if cached is not None:
            return cached
        if self._hunt_is_boss_stage(bridge, stage):
            self._hunt_can_cache[stage] = False
            return False
        try:
            ok = bool(bridge.call("call", method="can_enter_stage",
                                  args=[stage]).get("result"))
        except BridgeError:
            return False
        self._hunt_can_cache[stage] = ok
        if not ok:
            self._hunt_bad_stages.add(stage)
        return ok

    def _hunt_stage_index(self, bridge: Bridge) -> dict[str, list[int]]:
        """物种 -> 可刷的关卡列表：优先用实际刷过的关卡名单，没有时用天选卡表
        （hunting_catalog.heaven_cards，每个物种标注了对应关卡；首领关跳过）。"""
        if self._hunt_species_stages is not None:
            return self._hunt_species_stages
        idx: dict[str, list[int]] = {}
        if self._hunt_rosters is None:
            self._hunt_rosters = load_hunting_rosters()
        for stage, comp in self._hunt_rosters.items():
            if not self._hunt_can_enter(bridge, stage):
                continue              # 首领关/被锁关（如首领次数用完的 76 关）不能刷
            for sp, cnt in comp.items():
                if int(cnt) > 0:
                    idx.setdefault(sp, [])
                    if stage not in idx[sp]:
                        idx[sp].append(stage)
        try:
            cards = bridge_service(bridge, "res://hero/hunting_catalog.gd",
                                   "heaven_cards", [], False) or {}
        except BridgeError:
            cards = {}
        for v in cards.values():
            if not isinstance(v, dict):
                continue
            sp = str(v.get("species") or "")
            try:
                stage = int(v.get("stage") or 0)
            except (TypeError, ValueError):
                continue
            if not sp or stage <= 0:
                continue
            if bool((v.get("angel") or {}).get("boss")):
                continue              # 首领关平时进不去，留给首领巡回
            if not self._hunt_can_enter(bridge, stage):
                continue
            if stage not in idx.setdefault(sp, []):
                idx[sp].append(stage)
        self._hunt_species_stages = idx
        return idx

    def hunt_pick_stage(self, bridge: Bridge, rules: dict[str, Any],
                        highest_cleared: int) -> int:
        """自动狩猎：挑离升阶最近、且有待刷关卡的物种，返回要去刷的关卡号（0=不换关）。"""
        now = time.time()
        if now - self._hunt_check_at < 120 and self._hunt_stage:
            st = self._hunt_stage
            if (self._unsafe_stages.get(st, 0.0) <= now
                    and self._locked_until.get(st, 0.0) <= now):
                return st
            self._hunt_stage = 0
            self._hunt_check_at = 0.0
        self._hunt_check_at = now
        index = self._hunt_stage_index(bridge)
        if not index:
            self._hunt_stage = 0
            return 0
        pick_stage = 0
        pick_sp = ""
        pick_rem = 0
        cands: list[tuple[int, str, int]] = []   # (还差几只, 物种, 去刷的关卡)
        for rem, sp in self._hunt_progress(bridge):
            if rem > 800:
                break                     # 剩下的离升阶更远，先不管
            stages = [st for st in index.get(sp, [])
                      if st <= highest_cleared and self._hunt_can_enter(bridge, st)
                      and self._unsafe_stages.get(st, 0.0) <= now
                      and self._locked_until.get(st, 0.0) <= now]
            if not stages:
                continue
            cands.append((rem, sp, max(stages)))
        if cands:
            # 尽量不牺牲金币/经验收入：优先挑关卡号不小于一半已通关进度的目标，
            # 同一档次里再挑离升阶最近（还差最少）的
            band = max(1, highest_cleared // 2)
            good = [c for c in cands if c[2] >= band]
            pick = min(good, key=lambda c: (c[0], -c[2])) if good \
                else max(cands, key=lambda c: (c[2], -c[0]))
            pick_rem, pick_sp, pick_stage = pick
        self._hunt_stage = pick_stage
        self._hunt_target = pick_sp
        disp = HUNT_SPECIES_NAMES.get(pick_sp, pick_sp)
        STATE["hunt"] = {"target": pick_sp, "target_name": disp,
                         "remaining": pick_rem, "stage": pick_stage, "at": now}
        if pick_stage:
            note = f"{pick_sp}:{pick_rem}->{pick_stage}"
            if note != self._hunt_logged:
                self._hunt_logged = note
                log_line(f"自动狩猎：目标物种 {disp}（还差 {pick_rem} 只升阶），"
                         f"前往关卡 {pick_stage} 刷怪")
        return pick_stage

    def _stop_boss_route(self, bridge: Bridge) -> None:
        """停掉游戏侧还在残留的首领巡回状态，避免它挡住挂机/自动狩猎。"""
        try:
            for hit in bridge.call("tree", pattern="", depth=16).get("hits", []):
                if "adventure_flow" in str(hit.get("script") or ""):
                    bridge.call("callnode", path=str(hit.get("path") or ""),
                                method="stop_boss_route")
                    return
        except BridgeError:
            pass

    def _revert_equip(self, bridge: Bridge, kind: str, new_id: str, old_id: str,
                      before_power: float, after_power: float, label: str) -> None:
        """换装后总战力反而下降：换回旧装备，并把该候选记入不再尝试的名单。"""
        self._equip_revert_blocked.add(f"{kind}:{new_id}")
        if old_id:
            try:
                bag = bridge.call("bag").get("items") or []
                old_slot = next((int(x["slot"]) for x in bag
                                 if str(x.get("id")) == old_id), None)
                if old_slot is not None:
                    self._equip_with_intent(bridge, old_slot, kind, old_id, new_id)
                    now_power = self._status_power(bridge)
                    log_line(f"{label} 后总战力下降（{before_power:.0f} -> {after_power:.0f}），"
                             f"已自动换回 {old_id}（当前总战力 {now_power:.0f}）")
                    return
                log_line(f"{label} 后总战力下降（{before_power:.0f} -> {after_power:.0f}），"
                         f"但背包找不到旧装备 {old_id}，无法换回")
                return
            except BridgeError as exc:
                log_line(f"{label} 后总战力下降，换回失败：{exc}")
                return
        log_line(f"{label} 后总战力下降（{before_power:.0f} -> {after_power:.0f}），无旧装备可换回")

    def _start_equip_eval(self, rules: dict[str, Any]) -> None:
        with self._equip_eval_lock:
            if self._equip_eval_running:
                return
            self._equip_eval_running = True
            self._equip_eval_started_at = time.time()
            self._equip_eval_generation += 1
            gen = self._equip_eval_generation
            self._equip_eval_error = ""
        worker_rules = dict(rules)
        thread = threading.Thread(target=self._equip_eval_worker,
                                  args=(worker_rules, gen), daemon=True)
        thread.start()

    def _equip_eval_worker(self, rules: dict[str, Any], gen: int) -> None:
        res: dict[str, Any]
        try:
            bridge = Bridge(host=str(rules.get("host", "127.0.0.1")),
                            port=int(rules.get("port", 8766)), timeout=25.0)
            try:
                res = evaluate_equipment(bridge, rules)
            finally:
                bridge.close()
        except Exception as exc:
            res = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        with self._equip_eval_lock:
            if gen != self._equip_eval_generation:
                return
            self._equip_eval_running = False
            self._equip_eval_done_at = time.time()
            if isinstance(res, dict) and res.get("ok"):
                meta = dict(res.get("meta") or {})
                sig = str(res.get("sig") or "")
                end_sig = str(meta.get("end_sig") or "")
                self._equip_eval_results = list(res.get("candidates") or [])
                self._equip_eval_meta = meta
                if end_sig and end_sig != sig:
                    # 扫描期间装备/战力变了：结果作废，尽快重扫
                    self._equip_eval_sig = ""
                    self._equip_eval_retry_at = time.time() + 2.0
                else:
                    self._equip_eval_sig = sig
                    self._equip_eval_retry_at = 0.0
                self._equip_eval_error = ""
            else:
                self._equip_eval_results = []
                self._equip_eval_meta = {}
                self._equip_eval_sig = ""
                self._equip_eval_error = str((res or {}).get("error") or "评估失败")
                self._equip_eval_retry_at = time.time() + 20.0

    def _invalidate_equip_eval(self) -> None:
        with self._equip_eval_lock:
            self._equip_eval_results = []
            self._equip_eval_meta = {}
            self._equip_eval_sig = ""
            self._equip_eval_retry_at = 0.0

    def _equip_eval_ready(self, bridge: Bridge, rules: dict[str, Any],
                          now: float) -> tuple[list[dict[str, Any]] | None, dict[str, Any]]:
        """返回当前装备上下文可用的评估结果；没有就启动后台扫描并返回 None。"""
        try:
            cur_sig = _equip_context_sig(bridge)
        except BridgeError:
            return None, {}
        if not cur_sig:
            return None, {}
        with self._equip_eval_lock:
            running = self._equip_eval_running
            r_sig = self._equip_eval_sig
            results = list(self._equip_eval_results)
            meta = dict(self._equip_eval_meta)
            started = self._equip_eval_started_at
            retry_at = self._equip_eval_retry_at
            err = self._equip_eval_error
        interval = max(10.0, float(rules.get("equip_eval_interval_seconds", 60) or 60))
        if not running and now >= retry_at:
            stale = (not r_sig) or (r_sig != cur_sig)
            due = now - started >= interval
            if stale or due:
                self._start_equip_eval(rules)
                if stale:
                    return None, {}
        if r_sig and r_sig == cur_sig and (results or not err):
            return results, meta
        return None, {}

    def tick_equip_storage(self, bridge: Bridge, rules: dict[str, Any]) -> bool:
        """仓库里有更好装备时回城取出并换上；返回 True 表示这轮先别开局。"""
        now = time.time()
        if now < self._storage_equip_retry_after:
            return False
        smart = bool(rules.get("equip_smart", True))
        interval = float(rules.get("storage_equip_interval_seconds", 60))
        if smart:
            if not self._storage_equip_trip:
                cands, _meta = self._equip_eval_ready(bridge, rules, now)
                if cands is None:
                    return False
                upgrades = [
                    c for c in cands
                    if c.get("where") == "storage" and c.get("ok")
                    and f"{c.get('slot')}:{c.get('id')}" not in self._equip_revert_blocked
                    and now >= self._equip_skip_until.get(f"{c.get('slot')}:{c.get('id')}", 0.0)
                ]
                if upgrades:
                    bag_best = max(
                        [float(c.get("score_ratio", 0.0)) for c in cands
                         if c.get("where") == "bag" and c.get("ok")
                         and f"{c.get('slot')}:{c.get('id')}" not in self._equip_revert_blocked
                         and now >= self._equip_skip_until.get(
                             f"{c.get('slot')}:{c.get('id')}", 0.0)] or [0.0])
                    if bag_best >= float(upgrades[0].get("score_ratio", 0.0)):
                        return False          # 背包里有更值得先换的，交给 tick_equip
            else:
                cands = self._equip_eval_ready(bridge, rules, now)[0] or []
                upgrades = [
                    c for c in cands
                    if c.get("where") == "storage" and c.get("ok")
                    and f"{c.get('slot')}:{c.get('id')}" not in self._equip_revert_blocked
                    and now >= self._equip_skip_until.get(f"{c.get('slot')}:{c.get('id')}", 0.0)
                ]
        else:
            if not self._storage_equip_trip and now - self.last_storage_equip < interval:
                return False
            if not self._storage_equip_trip:
                self.last_storage_equip = now
            try:
                upgrades = storage_gear_upgrades(bridge, self._storage_cmp_cache)
            except BridgeError:
                return False
            # 换装后总战力不升反降的候选已经被回退过，不要再反复尝试
            upgrades = [u for u in upgrades
                        if f"{u.get('kind')}:{u.get('id')}" not in self._equip_revert_blocked]
            upgrades = [u for u in upgrades
                        if now >= self._equip_skip_until.get(f"{u.get('kind')}:{u.get('id')}", 0.0)]
        if not upgrades:
            self._storage_equip_logged = ""
            self._storage_equip_trip = False
            return False
        if smart:
            self.last_storage_equip = now
        best = upgrades[0]
        try:
            town = bridge.call("call", method="constellation_in_town").get("result") is True
        except BridgeError:
            return False
        if not town:
            if not self._storage_equip_trip:
                self._storage_equip_trip = True
                self._storage_equip_logged = best["id"]
                if smart:
                    log_line(f"仓库发现换装提升 {best['name']}（DPS "
                             f"{(float(best.get('dps_ratio', 1.0)) - 1) * 100:+.1f}%，EHP "
                             f"{(float(best.get('ehp_ratio', 1.0)) - 1) * 100:+.1f}%，综合 "
                             f"{(float(best.get('score_ratio', 1.0)) - 1) * 100:+.1f}%），回城取出换上")
                else:
                    log_line(f"仓库发现提升装备 {best['name']}（+{best['delta']:.0f} 战力），回城取出换上")
                bridge.call("home")
            return True                  # 回城路上每轮都挡住推图，直到取出来换上
        self._storage_equip_trip = False
        status = bridge.call("status")
        free = int(status.get("bag_cap", 50)) - int(status.get("bag_used", 0))
        if free <= 0:
            if not _free_bag_slot(bridge):
                self._storage_equip_trip = False
                self._storage_equip_retry_after = now + 120.0
                if now - self._storage_full_logged_at >= 300.0:
                    self._storage_full_logged_at = now
                    log_line("背包和仓库都腾不出空位，暂时跳过仓库换装（2 分钟后再试，不阻塞挂机）")
                return False
            time.sleep(0.5)
        res = bridge.call("call", method="withdraw_item", args=[int(best["storage_slot"])])
        if res.get("result") is not True:
            log_line(f"仓库取出失败：{best['name']}（{res.get('error') or '被拒绝'}）")
            return True
        if not _wait_in_bag(bridge, best["id"]):
            log_line("仓库装备取出后不在背包，已停止（避免丢物品）")
            return True
        bag = bridge.call("bag").get("items") or []
        slot = next((int(x["slot"]) for x in bag if x.get("id") == best["id"]), None)
        if slot is None:
            return True
        eq_before = bridge.call("node", path="/root/HeroState", prop="equipment").get("value") or {}
        before_power = self._status_power(bridge)
        ok, err = self._equip_with_intent(
            bridge, slot, str(best["kind"]), str(best["id"]),
            str(eq_before.get(best["kind"], "") or ""))
        after_power = self._status_power(bridge)
        if ok:
            if smart:
                log_line(f"仓库自动换装（DPS/EHP）{best['kind']}: "
                         f"{eq_before.get(best['kind'], '-')} → {best['id']}（{best['name']}；DPS "
                         f"{(float(best.get('dps_ratio', 1.0)) - 1) * 100:+.1f}%，EHP "
                         f"{(float(best.get('ehp_ratio', 1.0)) - 1) * 100:+.1f}%，综合 "
                         f"{(float(best.get('score_ratio', 1.0)) - 1) * 100:+.1f}%，"
                         f"总战力 {before_power:.0f}→{after_power:.0f}）")
                self._invalidate_equip_eval()
            elif before_power > 0 and after_power > 0 and after_power + 0.5 < before_power:
                self._revert_equip(bridge, str(best["kind"]), str(best["id"]),
                                   str(eq_before.get(best["kind"], "") or ""),
                                   before_power, after_power, "仓库自动装备")
            else:
                log_line(f"仓库自动装备 {best['kind']}: {eq_before.get(best['kind'], '-')} → {best['id']}"
                         f"（+{best['delta']:.0f}，总战力 {before_power:.0f}→{after_power:.0f}）")
            self._storage_equip_logged = ""
            self._storage_cmp_cache.clear()
        else:
            k = f"{best.get('kind')}:{best.get('id')}"
            n = self._equip_fail_counts.get(k, 0) + 1
            self._equip_fail_counts[k] = n
            if n >= 3:
                self._equip_skip_until[k] = now + 1800
                self._equip_fail_counts.pop(k, None)
                log_line(f"仓库装备切换连续 {n} 次未生效，暂停尝试 30 分钟（{best['id']}；{err}）")
            else:
                self._equip_skip_until[k] = now + 60 * n
                log_line(f"仓库装备切换未生效（{n}/3：{err}），{60 * n} 秒后重试")
        return True

    def tick_guild(self, bridge: Bridge, rules: dict[str, Any]) -> None:
        """公会契约自动领取 + 指定关卡任务自动前往 + Guild Seal 验证自动解。"""
        if (not rules.get("auto_guild_claim", True)
                and not rules.get("auto_guild_task", True)
                and not rules.get("auto_guild_reroll_cursed", True)):
            return
        now = time.time()
        if now - self.last_guild_check < 15:
            return
        self.last_guild_check = now
        try:
            chall = bridge_service(bridge, "res://hero/guild_service.gd", "verification")
        except BridgeError:
            return
        if isinstance(chall, dict) and chall.get("kind") == "seal" and chall.get("slides"):
            retry = float(chall.get("retry_at") or 0)
            if retry and now < retry:
                return
            answer, margin = guild_solve_seal(chall)
            if answer is None or margin < 0.025:
                log_line("公会封印验证线索识别把握不足，暂不自动提交")
                return
            names = [GUILD_SYMBOLS[i] if 0 <= i < len(GUILD_SYMBOLS) else str(i) for i in answer]
            try:
                bridge_service(bridge, "res://hero/guild_service.gd", "verify",
                               [str(chall.get("id") or ""), answer])
            except BridgeError as exc:
                log_line(f"公会封印验证提交失败：{exc}")
                return
            log_line(f"自动解公会封印验证：提交答案 {answer}（{'/'.join(names)}，置信差 {margin:.2f}）")
            # 服务器响应有时要 3~6 秒（网络慢时更久），轮询等结果再下结论
            left: Any = chall
            cleared = False
            for _ in range(10):
                time.sleep(0.7)
                try:
                    left = bridge_service(bridge, "res://hero/guild_service.gd", "verification")
                except BridgeError:
                    continue
                if not (isinstance(left, dict) and left.get("id")):
                    cleared = True
                    break
            if cleared:
                log_line("公会封印验证通过")
            elif isinstance(left, dict) and int(left.get("failed_attempts") or 0) > int(
                    chall.get("failed_attempts") or 0):
                fails = int(left.get("failed_attempts") or 0)
                log_line(f"公会封印验证未通过（已失败 {fails}/3 次）")
            else:
                log_line("公会封印验证已提交，等待服务器响应")
            return
        try:
            gp = bridge.call("node", path="/root/HeroState", prop="guild_progress").get("value") or {}
        except BridgeError:
            return
        task_stage = 0
        task_note = ""
        map_hunt_tasks: list[dict[str, Any]] = []
        guild_dismantle = None
        guild_museum_need = 0
        completed = None
        for entry in gp.get("active") or []:
            if not isinstance(entry, dict):
                continue
            uid = str(entry.get("uid") or "")
            mid = str(entry.get("id") or "")
            if not uid or not mid:
                continue
            try:
                # resolved(entry) 会把任务模板里的关卡/种族替换成服务器为这个角色
                # 实际分配的 assigned_stage；直接用模板的 mission(id) 是错的
                mission = bridge_service(bridge, "res://hero/guild_catalog.gd", "resolved",
                                         [entry], False)
                if not isinstance(mission, dict) or not mission:
                    mission = bridge_service(bridge, "res://hero/guild_catalog.gd", "mission",
                                             [mid], False)
            except BridgeError:
                continue
            if not isinstance(mission, dict):
                continue
            target = float(mission.get("target") or 0)
            progress = float(entry.get("progress") or 0)
            if target > 0 and progress >= target:
                self._dismantle_pending.pop(mid, None)
                if completed is None:
                    completed = (uid, mid, progress, target)
                continue
            mtype = str(mission.get("type") or "")
            if rules.get("auto_guild_reroll_cursed", True):
                title = ""
                try:
                    title = str(bridge_service(bridge, "res://hero/guild_catalog.gd",
                                               "title", [mission], False) or "")
                except BridgeError:
                    title = ""
                if ("cursed" in mtype.lower() or "诅咒" in title
                        or "cursed" in title.lower()):
                    if now >= self._cursed_reroll_skip.get(uid, 0.0):
                        try:
                            left = bridge_service(bridge, "res://hero/guild_service.gd",
                                                  "rerolls_left", [], True)
                        except BridgeError:
                            left = None
                        if isinstance(left, (int, float)) and left > 0:
                            try:
                                ok = bridge_service(bridge, "res://hero/guild_service.gd",
                                                    "reroll", [uid], True)
                            except BridgeError:
                                ok = None
                            if ok is True:
                                self._cursed_reroll_skip[uid] = now + 60.0
                                log_line(f"公会委托 {mid}（{title or '诅咒关卡任务'}）需要诅咒关卡，"
                                         f"已用免费次数更换（今日剩余 {max(0, int(left) - 1)} 次）")
                                self.last_guild_check = 0.0
                                return
                            self._cursed_reroll_skip[uid] = now + 300.0
                            log_line(f"公会委托 {mid}（{title or '诅咒关卡任务'}）免费更换请求未确认，5 分钟后再试")
                        elif isinstance(left, (int, float)):
                            day_key = str(gp.get("reroll_day") or "")
                            if self._cursed_reroll_note != day_key:
                                self._cursed_reroll_note = day_key
                                log_line(f"公会委托 {mid}（{title or '诅咒关卡任务'}）需要诅咒关卡（非 VIP 无法完成），"
                                         "今日免费更换次数已用完，暂不处理")
                            self._cursed_reroll_skip[uid] = now + 3600.0
                        else:
                            self._cursed_reroll_skip[uid] = now + 300.0
                    continue
            # “击败固定关卡敌人”任务：species_kills/stage_kills + stage_only + stage
            if (rules.get("auto_guild_task", True) and task_stage == 0
                    and mtype in ("species_kills", "stage_kills")
                    and bool(mission.get("stage_only"))):
                stage = int(mission.get("stage") or 0)
                if stage < 1:
                    continue
                try:
                    can = bool(bridge.call("call", method="can_enter_stage",
                                           args=[stage]).get("result"))
                    cap = str(bridge.call("call", method="boss_stage_caption",
                                          args=[stage]).get("result") or "")
                except BridgeError:
                    continue
                # 首领关普通 explore 进不去，交给首领巡回流程；这里只选普通关卡
                if can and not cap:
                    task_stage = stage
                    species = str(mission.get("species") or "")
                    task_note = f"{mid} 关卡{stage} {species} {progress:.0f}/{target:.0f}"
            # “在指定关卡击杀 N 个敌人”任务：maps 是允许的关卡列表。
            # 多个 map_hunt 任务并存时，优先去它们共有的关卡（一次推进多个）
            if (rules.get("auto_guild_task", True) and mtype == "map_hunt"):
                maps: list[int] = []
                for x in mission.get("maps") or []:
                    try:
                        s = int(x)
                    except (TypeError, ValueError):
                        continue
                    if s > 0:
                        maps.append(s)
                if maps:
                    map_hunt_tasks.append({"mid": mid, "maps": maps,
                                           "progress": progress, "target": target})
            # “分解 N 件装备”任务：rarity/slot 为空表示不限；服务器同步有延迟，
            # 刚分解完的件数先按本地预期记账，避免 15 秒内重复超额分解
            if (rules.get("auto_guild_task", True) and guild_dismantle is None
                    and mtype == "dismantle"):
                eff_progress = progress
                pend = self._dismantle_pending.get(mid)
                if isinstance(pend, dict):
                    if now - float(pend.get("at") or 0.0) < 120:
                        expected = float(pend.get("expected") or 0.0)
                        if progress >= expected:
                            self._dismantle_pending.pop(mid, None)
                        else:
                            eff_progress = max(eff_progress, min(target, expected))
                    else:
                        self._dismantle_pending.pop(mid, None)
                remain = target - eff_progress if target > 0 else 1.0
                if remain > 0:
                    guild_dismantle = {
                        "id": mid,
                        "need": max(1, int(remain + 0.999)),
                        "rarity": str(mission.get("rarity") or ""),
                        "slot": str(mission.get("slot") or ""),
                        "progress": eff_progress,
                        "target": target,
                    }
            elif (rules.get("auto_guild_task", True) and mtype == "museum_donate"):
                eff_progress = progress
                if now < self._museum_pending_until:
                    eff_progress = max(eff_progress, target)
                remain = target - eff_progress if target > 0 else 1.0
                if remain > 0:
                    guild_museum_need = max(guild_museum_need,
                                            max(1, int(remain + 0.999)))
        if (rules.get("auto_guild_task", True) and task_stage == 0
                and map_hunt_tasks):
            # 选一个能推进最多 map_hunt 任务的关卡；并列时选关卡号小的（更快刷击杀）
            stage_ok: dict[int, bool] = {}
            for t in map_hunt_tasks:
                for s in t["maps"]:
                    if s in stage_ok:
                        continue
                    try:
                        can = bool(bridge.call("call", method="can_enter_stage",
                                               args=[s]).get("result"))
                        cap = str(bridge.call("call", method="boss_stage_caption",
                                              args=[s]).get("result") or "")
                    except BridgeError:
                        can, cap = False, ""
                    # 首领关普通 explore 进不去，交给首领巡回流程
                    stage_ok[s] = bool(can and not cap)
            counts: dict[int, int] = {}
            for t in map_hunt_tasks:
                for s in t["maps"]:
                    if stage_ok.get(s):
                        counts[s] = counts.get(s, 0) + 1
            if counts:
                gold_priority = bool(rules.get("gold_priority"))
                gold_stage = int(rules.get("gold_farm_stage", 0) or 0)
                if gold_priority and gold_stage > 0:
                    # 金币优先：在契约允许的关卡里选离最优金币关最近的，
                    # 既推进契约又不明显损失金币效率
                    order_key = lambda kv: (-kv[1], abs(kv[0] - gold_stage), kv[0])
                else:
                    order_key = lambda kv: (-kv[1], kv[0])
                best = sorted(counts.items(), key=order_key)[0][0]
                hit = [t for t in map_hunt_tasks if best in t["maps"] and stage_ok.get(best)]
                t0 = hit[0]
                ids = ",".join(str(t["mid"]) for t in hit)
                task_stage = best
                task_note = (f"{ids} 指定关卡{best} 击杀 "
                             f"{t0['progress']:.0f}/{t0['target']:.0f}"
                             f"（候选 {t0['maps']}）")
        if rules.get("auto_guild_task", True) and task_stage != self.guild_task_stage:
            if task_stage:
                log_line(f"公会任务：自动前往关卡 {task_stage} 完成击杀任务（{task_note}）")
            elif self.guild_task_stage:
                log_line("公会指定关卡任务已无待完成项，恢复正常挂机")
            self.guild_task_stage = task_stage
        if rules.get("auto_guild_task", True):
            if guild_dismantle:
                gd = guild_dismantle
                key = f"{gd['id']}|{gd['need']}|{gd['rarity']}|{gd['slot']}"
                if key != self._guild_dismantle_logged:
                    self._guild_dismantle_logged = key
                    self._guild_dismantle_skip_logged = ""
                    desc = ""
                    if gd["rarity"]:
                        desc += f" {gd['rarity']}"
                    if gd["slot"]:
                        desc += f" {gd['slot']}"
                    if desc:
                        desc += " "
                    log_line(f"公会任务：自动分解 {gd['need']} 件{desc}装备"
                             f"（{gd['id']} {gd['progress']:.0f}/{gd['target']:.0f}）")
            else:
                if self._guild_dismantle_logged:
                    self._guild_dismantle_logged = ""
                    log_line("公会分解任务已无待完成项")
                self._guild_dismantle_skip_logged = ""
            self.guild_dismantle = guild_dismantle
            if guild_museum_need != self.guild_museum_need:
                if guild_museum_need:
                    log_line(f"公会任务：需要向博物馆捐赠 {guild_museum_need} 件物品，优先点亮可捐展品")
                else:
                    log_line("公会博物馆捐赠任务已无待完成项")
                self.guild_museum_need = guild_museum_need
        if completed is None:
            if isinstance(self._claim_pending, dict):
                log_line(f"公会契约 {self._claim_pending.get('mid')} 已领取")
                self._claim_pending = None
            return
        if not rules.get("auto_guild_claim", True):
            return
        if now - self.last_guild_claim < 10:
            return
        uid, mid, progress, target = completed
        pend = self._claim_pending
        if isinstance(pend, dict):
            if pend.get("uid") == uid:
                # 上一次领取请求还没被服务器确认：等待重试，别每 15 秒刷一次
                if now - float(pend.get("at") or 0.0) < 60:
                    return
            else:
                log_line(f"公会契约 {pend.get('mid')} 已领取")
                self._claim_pending = None
        self.last_guild_claim = now
        self._claim_pending = {"uid": uid, "mid": mid, "at": now}
        try:
            res = bridge_service(bridge, "res://hero/guild_service.gd", "claim", [uid])
            if res is True:
                log_line(f"公会契约 {mid} 已完成（{progress:.0f}/{target:.0f}），已请求自动领取")
            else:
                log_line(f"公会契约 {mid} 已完成（{progress:.0f}/{target:.0f}），"
                         "领取暂未确认（服务器繁忙/待同步），稍后重试")
        except BridgeError as exc:
            log_line(f"公会契约领取失败：{exc}")
        time.sleep(1.8)

    def _pick_safe_farm_stage(self, bridge: Bridge, cleared: int, now: float) -> int:
        """挑一个当前能稳定挂机的已通关关卡（非首领、可进入、近期没连续阵亡/锁定）。

        新难度里“最高已通关关”可能是首领关（次数用完 locked），也可能本身会
        连续阵亡；回退时不能原地回退到同一关，要往下找真正安全的关。
        """
        for s in range(min(107, max(1, cleared)), 0, -1):
            if self._unsafe_stages.get(s, 0.0) > now:
                continue
            if self._locked_until.get(s, 0.0) > now:
                continue
            try:
                cap = str(bridge.call("call", method="boss_stage_caption",
                                      args=[s]).get("result") or "")
                can = bool(bridge.call("call", method="can_enter_stage",
                                       args=[s]).get("result"))
            except BridgeError:
                continue
            if cap or not can:
                continue
            return s
        return 0

    def _stage_usable(self, bridge: Bridge, s: int, now: float) -> bool:
        """这关能不能作为刷图/挂机目标：非首领、可进入、最近没被标记不安全/锁定。"""
        if s <= 0:
            return False
        if self._unsafe_stages.get(s, 0.0) > now:
            return False
        if self._locked_until.get(s, 0.0) > now:
            return False
        try:
            cap = str(bridge.call("call", method="boss_stage_caption", args=[s]).get("result") or "")
            can = bool(bridge.call("call", method="can_enter_stage", args=[s]).get("result"))
        except BridgeError:
            return False
        return (not cap) and can

    def _shop(self, bridge: Bridge) -> str:
        """商店节点路径（缓存；场景重载后节点名可能变化，这里会重新查找）。"""
        if self._shop_path:
            probe = bridge.call("node", path=self._shop_path, prop="is_open")
            if probe.get("ok"):
                return self._shop_path
            self._shop_path = ""
        self._shop_path = find_shop_path(bridge)
        return self._shop_path

    def _guild_dismantle_item(self, item: dict[str, Any]) -> bool:
        """这件装备是否正好能推进当前公会“分解装备”契约（先别卖掉）。"""
        g = self.guild_dismantle
        if not isinstance(g, dict) or float(g.get("need") or 0) <= 0:
            return False
        rarity = str(g.get("rarity") or "")
        slot = str(g.get("slot") or "")
        if rarity and str(item.get("rarity") or "") != rarity:
            return False
        if slot and str(item.get("kind") or "") != slot:
            return False
        return True

    def tick_sell(self, bridge: Bridge, rules: dict[str, Any]) -> bool:
        """把普通装备卖给商店换金币；返回 True=正在城镇清仓库，这轮先别开局。

        背包里的装备在关卡里也能卖（游戏商店的出售方法只认背包）；仓库里的
        必须回城后用 withdraw_item 拿出来，所以只在城镇时处理仓库。
        """
        now = time.time()
        rarity = str(rules.get("sell_rarity", "Common"))
        interval = float(rules.get("sell_interval_seconds", 20))

        # 0) 背包快满时先卖多余锻造石堆叠腾格子（不打断当前关卡）
        if (rules.get("auto_sell_excess_materials", True)
                and now - self.last_material_sell >= interval):
            self.last_material_sell = now
            try:
                st0 = bridge.call("status")
                used0 = int(st0.get("bag_used") or 0)
                cap0 = int(st0.get("bag_cap") or 50)
            except BridgeError:
                used0, cap0 = 0, 50
            if used0 >= cap0 - 2:
                qty, ops = sell_excess_materials(bridge, rules,
                                                 target_free=max(8, cap0 // 5))
                if qty:
                    log_line(f"背包快满：卖掉多余锻造石 {qty} 个（{ops} 组），腾出背包空间")

        # 1) 背包里的普通装备（不打断当前关卡）
        if now - self.last_sell >= interval:
            self.last_sell = now
            targets = bag_sell_targets(bridge, rarity)
            if rules.get("auto_guild_task", True) and isinstance(self.guild_dismantle, dict):
                targets = [t for t in targets if not self._guild_dismantle_item(t)]
            if targets:
                shop = self._shop(bridge)
                if not shop:
                    return False
                opened = bridge.call("node", path=shop, prop="is_open").get("value")
                if opened is True:
                    return False        # 玩家自己开着商店，别去动他的选择
                # 分批卖，每批最多 6 件，稳一点
                res = _sell_at_shop(bridge, shop, [int(t["slot"]) for t in targets[:6]])
                if res.get("ok"):
                    sold = int(res.get("selected", 0))
                    if sold:
                        self.sold_total += sold
                        log_line(f"卖出 {sold} 件{rarity}装备（本次共 {self.sold_total} 件），"
                                 "金币将在下次开始关卡时结算到账")
                    if len(targets) > 6:
                        self.last_sell = 0.0      # 还有剩下的，下一轮接着卖
                else:
                    log_line(f"自动出售失败：{res.get('error')}")

        # 2) 仓库里的普通装备：只有在城镇才能安全取出
        try:
            town = bridge.call("call", method="constellation_in_town").get("result") is True
        except BridgeError:
            return False
        if not town:
            return False
        bag_targets = bag_sell_targets(bridge, rarity)
        if rules.get("auto_guild_task", True) and isinstance(self.guild_dismantle, dict):
            bag_targets = [t for t in bag_targets if not self._guild_dismantle_item(t)]
        if bag_targets:
            return False            # 背包里还有没卖掉的目标件，先别继续取
        store_targets = storage_sell_targets(bridge, rarity)
        if rules.get("auto_guild_task", True) and isinstance(self.guild_dismantle, dict):
            store_targets = [t for t in store_targets if not self._guild_dismantle_item(t)]
        if not store_targets:
            return False
        status = bridge.call("status")
        free = int(status.get("bag_cap", 50)) - int(status.get("bag_used", 0))
        if free <= 0:
            log_line("仓库里还有普通装备，但背包已满，取不出来卖")
            return True
        moved = 0
        for item in store_targets[:min(free, 24)]:
            try:
                res = bridge.call("call", method="withdraw_item", args=[int(item["slot"])])
            except BridgeError as exc:
                log_line(f"仓库取出失败：{exc}")
                break
            if res.get("result") is not True:
                log_line(f"仓库取出失败：{item.get('name_cn') or item.get('name')}"
                         f"（{res.get('error') or '被拒绝'}）")
                break
            if not _wait_in_bag(bridge, str(item.get("id"))):
                log_line("仓库物品取出后不在背包，已停止搬仓库（避免丢物品）")
                return True
            moved += 1
            time.sleep(0.8)           # 放慢点，连续快速取仓库物品曾让游戏崩过
        if moved:
            log_line(f"从仓库存出 {moved} 件{rarity}装备，下一轮卖出")
            self.last_sell = 0.0          # 下一轮立刻把这批卖掉
        return moved > 0

    def tick_clean_storage(self, bridge: Bridge, rules: dict[str, Any],
                           status: dict[str, Any]) -> bool:
        """占用率超阈值时，把仓库里低稀有度的旧装备取出卖给商店，腾出仓库格子。

        游戏里仓库没有分解/出售入口，只能回城取出到背包再卖给商店；背包满时
        先整组卖掉本地锻造石腾出空位（空位在卖出后恢复，可反复使用）。每次回城
        最多处理 24 件，处理完让角色回关卡继续挂机。返回 True=这轮先别开局。
        """
        if not rules.get("auto_clean_storage", True):
            self._clean_storage_hold = False
            return False
        now = time.time()
        if now < self._clean_no_slot_until:
            return False
        if not self._clean_storage_hold and now - self.last_clean_storage < 45:
            return False
        used = int(status.get("bag_used", 0))
        bag_cap = int(status.get("bag_cap", 50))
        store_used = int(status.get("storage_used", 0))
        store_cap = int(status.get("storage_cap", 0))
        occupancy = float(status.get("occupancy", 0.0))
        threshold = float(rules.get("occupancy_threshold", 0.8))
        trigger = rules.get("trigger", "occupancy")
        occ_fire = (trigger == "always"
                    or (trigger == "occupancy" and occupancy >= threshold)
                    or (trigger == "bag_full" and used >= bag_cap))
        if not occ_fire:
            self._clean_storage_hold = False
            return False
        cap = str(rules.get("rarity_cap", "Common"))
        try:
            targets = storage_clean_targets(bridge, cap, exclude=self._clean_skip)
        except BridgeError:
            return False
        if not targets:
            self._clean_storage_hold = False
            return False
        # 安全护栏：刚切关/刚开局 30 秒内绝不动仓库和商店。实测在关卡切换
        # （explore 回退地图加载）期间取仓库/卖东西会让游戏主线程卡死后
        # 0xc0000005 崩溃（2026-12-25 17:34）。
        try:
            st_stage = bridge.call("stage")
            town = bridge.call("call", method="constellation_in_town").get("result") is True
        except BridgeError:
            return False
        active_level = int(st_stage.get("active_level") or 0)
        if now - self._stage_requested_at < 30.0:
            self._clean_storage_hold = False
            return False
        if not town:
            self._clean_storage_hold = True
            if now - self._clean_storage_home_at >= 10:
                self._clean_storage_home_at = now
                try:
                    bridge.call("home")
                except BridgeError:
                    pass
                note = f"home:{store_used}:{len(targets)}"
                if note != self._clean_storage_log:
                    self._clean_storage_log = note
                    log_line(f"自动清理仓库：占用 {occupancy * 100:.0f}%，仓库有 {len(targets)} 件"
                             f"{cap} 旧装备可清，回城处理")
            return True
        if active_level > 0:
            # 城镇标记还是 true 但关卡场景还没切完：等下一轮
            return False
        # 已在城镇且不在关卡：稍等一下，再次确认场景稳定后才操作仓库/商店
        time.sleep(1.2)
        try:
            st_stage2 = bridge.call("stage")
            town2 = bridge.call("call", method="constellation_in_town").get("result") is True
        except BridgeError:
            return False
        if (not town2 or int(st_stage2.get("active_level") or 0) > 0
                or time.time() - self._stage_requested_at < 30.0):
            return False
        self._clean_storage_hold = False
        self.last_clean_storage = now
        self._clean_storage_log = ""
        # 先确保背包有 8 个空位再取仓库（卖出取出的装备后空位会恢复，可循环使用）
        try:
            st0 = bridge.call("status")
            free0 = int(st0.get("bag_cap", 50)) - int(st0.get("bag_used", 0))
        except BridgeError:
            free0 = 0
        want_free = min(8, len(targets))
        if free0 < want_free:
            need = want_free - free0
            got = free_bag_slots_by_materials(bridge, need)
            if got:
                log_line(f"自动清理仓库：先整组卖出本地锻造石，背包腾出 {got} 格")
            if got < need:
                more = free_bag_slots_by_gear(bridge, need - got)
                if more:
                    got += more
                    log_line(f"自动清理仓库：卖出背包 Uncommon 旧装备，背包腾出 {more} 格")
            if got:
                self._refresh_inventories(bridge)

        def process_batch(max_items: int) -> int:
            sold = 0
            while sold < max_items:
                try:
                    cur = storage_clean_targets(bridge, cap, exclude=self._clean_skip)
                except BridgeError:
                    break
                if not cur:
                    break
                try:
                    st0 = bridge.call("status")
                    free = int(st0.get("bag_cap", 50)) - int(st0.get("bag_used", 0))
                except BridgeError:
                    break
                if free <= 0:
                    got = free_bag_slots_by_materials(bridge, 1)
                    if got <= 0:
                        got = free_bag_slots_by_gear(bridge, 1)
                        if got > 0:
                            log_line("自动清理仓库：卖出背包 Uncommon 旧装备，背包腾出 1 格")
                    if got <= 0:
                        log_line("自动清理仓库：背包没有空位且腾不出来，5 分钟后再试")
                        self._clean_no_slot_until = time.time() + 300.0
                        break
                    free = got
                n_withdraw = min(free, max_items - sold, 8)
                moved: list[str] = []
                for _ in range(n_withdraw):
                    try:
                        again = storage_clean_targets(bridge, cap, exclude=self._clean_skip)
                    except BridgeError:
                        break
                    if not again:
                        break
                    tgt = again[0]
                    tid = str(tgt.get("id") or "")
                    r = bridge.call("call", method="withdraw_item", args=[int(tgt["slot"])])
                    if r.get("result") is not True:
                        self._clean_skip.add(tid)
                        log_line(f"自动清理仓库：取出失败 {tgt.get('name_cn') or tid}"
                                 f"（{r.get('error') or '被拒绝'}）")
                        break
                    if not _wait_in_bag(bridge, tid):
                        log_line("自动清理仓库：物品取出后不在背包，已停止（避免丢物品）")
                        return sold
                    moved.append(tid)
                    time.sleep(1.1)      # 放慢点，连续快速取仓库物品曾让游戏崩过
                if not moved:
                    break
                # 把取出来的这批装备分批卖给商店
                sold_here = 0
                shop = find_shop_path(bridge)
                if not shop:
                    log_line("自动清理仓库：找不到商店节点，已停止")
                    break
                for i in range(0, len(moved), 6):
                    chunk = moved[i:i + 6]
                    try:
                        bag = bridge.call("bag").get("items") or []
                    except BridgeError:
                        bag = []
                    slots = [int(x["slot"]) for x in bag
                             if str(x.get("id") or "") in set(chunk)]
                    if not slots:
                        continue
                    res = _sell_at_shop(bridge, shop, slots)
                    got = int(res.get("selected") or 0)
                    sold_here += got
                    if not res.get("ok"):
                        log_line(f"自动清理仓库：出售未完成（{res.get('error')}）")
                        break
                    time.sleep(0.5)
                sold += sold_here
                # 没卖掉的（商店不收等）先记下来别反复取出，并尽量放回仓库
                if sold_here < len(moved):
                    try:
                        bag = bridge.call("bag").get("items") or []
                    except BridgeError:
                        bag = []
                    moved_set = set(moved)
                    for x in bag:
                        xid = str(x.get("id") or "")
                        if xid not in moved_set:
                            continue
                        self._clean_skip.add(xid)
                        try:
                            page = _storage_free_page(bridge)
                            if page >= 0:
                                bridge.call("call", method="deposit_item",
                                            args=[int(x["slot"]), page])
                                time.sleep(0.6)
                        except BridgeError:
                            pass
                    break
            return sold

        try:
            sold = process_batch(24)
        except BridgeError as exc:
            log_line(f"自动清理仓库异常：{exc}")
            sold = 0
        if sold:
            try:
                st1 = bridge.call("status")
            except BridgeError:
                st1 = {}
            log_line(
                f"自动清理仓库：卖出 {sold} 件旧装备（金币下轮结算入账），"
                f"仓库 {store_used}→{st1.get('storage_used', '?')}/{st1.get('storage_cap', store_cap)}，"
                f"占用 {occupancy * 100:.0f}%→{float(st1.get('occupancy', 0) or 0) * 100:.0f}%")
            self._refresh_inventories(bridge)
        return False

    def tick_stage(self, bridge: Bridge, rules: dict[str, Any]) -> None:
        st = bridge.call("stage")
        if not st.get("ok"):
            return
        STATE["stage"] = st
        cleared = int(st.get("highest_cleared", 0))
        active = int(st.get("active_level", 0))
        run_stage = int(st.get("run_stage", 0))
        running = bool(st.get("running"))
        if running and active > 0:
            self._cache_current_roster(bridge, active)
        clears = int(st.get("clears", 0))
        defeats = int(st.get("defeats", 0))
        power = float(st.get("power", 0.0))
        now = time.time()

        if self.prev_clears is not None and clears > self.prev_clears:
            self.clears += clears - self.prev_clears
            self.last_clear_at = now
            log_line(f"关卡完成（本次会话 {self.clears} 次）")
        if self.prev_defeats is not None and defeats > self.prev_defeats:
            self.defeats += defeats - self.prev_defeats
            log_line(f"阵亡（本次会话连续 {self.defeats} 次）")
        self.prev_clears = clears
        self.prev_defeats = defeats

        if not st.get("repeat_on_defeat"):
            bridge.call("settings", value=True)
            log_line("已开启游戏自带的「阵亡后重复已通关关卡」")

        xp_stage = int(rules.get("xp_farm_stage", 0) or 0)
        # 经验关要已在当前难度通关且当前确实可打（非首领/未被锁/没连续阵亡）
        farm_set = bool(0 < xp_stage <= cleared and self._stage_usable(bridge, xp_stage, now))
        safe_farm = self._pick_safe_farm_stage(bridge, cleared, now)
        if farm_set:
            farm = xp_stage               # xp-bench 选出的高效率刷经验关
        elif safe_farm > 0:
            farm = safe_farm
        else:
            farm = max(1, cleared)
        frontier = (cleared + 1) if cleared < 107 else 0   # 已通 107 就不再推下一关
        frontier_blocked = bool(frontier) and self._locked_until.get(frontier, 0.0) > now
        if self._force_push_from is not None and (cleared > self._force_push_from or not frontier):
            self._force_push_from = None
        if now < self._guild_sync_hold_until:
            return                         # 刚回城同步公会分解进度，先别急着再开打
        lock_stage = int(rules.get("lock_stage", 0) or 0)
        guild_stage = self.guild_task_stage if not lock_stage else 0
        gold_priority = bool(rules.get("gold_priority"))
        gold_stage = int(rules.get("gold_farm_stage", 0) or 0)
        gold_stage_ok = (0 < gold_stage <= cleared
                         and self._stage_usable(bridge, gold_stage, now))
        gold_fallback = gold_stage if gold_stage_ok else farm
        # 切到新难度后旧难度的金币关号还没解锁：先按正常模式挂机/推图，等实测
        gold_mode = gold_priority and gold_stage_ok
        if gold_priority and not gold_stage_ok:
            if not self._gold_wait_logged:
                self._gold_wait_logged = True
                log_line(f"刷金币优先：金币关 {gold_stage or '未实测'} 暂不可用"
                         "（未实测/已解锁/被标记不安全），先正常挂机并自动实测")
        else:
            self._gold_wait_logged = False

        # ---- 首领巡回（有可打的巡回就打巡回），但锁定关卡、公会指定关卡
        # 或刷金币优先模式不参加巡回：金币优先要稳定刷最优金币关
        if lock_stage or guild_stage or gold_mode:
            self._boss_pending = False
            self._boss_idle_since = 0.0
        else:
            br = bridge.call("boss_route")
            if br.get("ok"):
                available = br.get("available") or []
                sig = tuple(int(x) for x in available)
                if not available:
                    self._boss_done = False      # 巡回没了，下次再出现还能打
                    self._boss_pending = False
                    self._boss_sig = ()
                elif br.get("in_route"):
                    STATE["boss_route"] = br
                    self._boss_pending = False
                    caption = str(br.get("caption", ""))
                    if caption != self._boss_caption:
                        self._boss_caption = caption
                        self._boss_idle_since = 0.0      # 换到下一个首领，重新计时
                        log_line(f"正在打首领巡回：{caption}")
                    # in_route 只是从 caption 文本猜出来的（"首领 X / Y"），巡回状态
                    # 残留时会一直为真而人根本没在打——那样这个分支会每轮 return，
                    # 推图彻底停摆。所以用真实战斗态做二次确认。
                    # 首领关刚打完时 active_level 仍停在该关（last_signal=
                    # level_completed）但 running 已 False；如果游戏侧没有自动
                    # 前进到下一首领，不能一直把它当成“正在打”，否则会卡死。
                    cleared_signal = str(st.get("last_signal") or "") == "level_completed"
                    if running or (active > 0 and not cleared_signal):
                        self._boss_idle_since = 0.0
                        return
                    if self._boss_idle_since == 0.0:
                        self._boss_idle_since = now
                        return                      # 刚进巡回/刚打完，先给游戏一点时间
                    if now - self._boss_idle_since < 60:
                        return
                    self._stop_boss_route(bridge)
                    log_line(f"首领巡回没有继续（{caption}）-> 放弃本轮，继续挂机")
                    self._boss_idle_since = 0.0
                    self._boss_caption = ""
                    self._boss_done = True           # 本轮不再尝试巡回
                    self._boss_try_at = now
                else:
                    if self._boss_sig and sig != self._boss_sig:
                        # 剩余首领变少：上一轮打完了部分或中途被打断（自动换装
                        # 回城等），允许把剩下的巡回续上，而不是永久放弃
                        self._boss_done = False
                        self._boss_caption = ""
                    if not self._boss_done and now - self._boss_try_at > 60:
                        self._boss_try_at = now
                        self._boss_done = True
                        self._boss_pending = True
                        self._boss_sig = sig
                        # 巡回期间关掉自动重复/前进可能让打完的首领不会自动接下一个
                        bridge.call("auto", auto_repeat=True, auto_advance=True)
                        self._stage_requested_at = now
                        bridge.call("boss_start")
                        log_line(f"发现首领巡回（{available}），优先挑战")
                        return
        if self._boss_pending:
            return          # 巡回正在启动，别去打扰

        # 连续阵亡：区分“推图关卡失败”和“挂机/狩猎关卡本身打不过”
        back_after = int(rules.get("defeat_back_after", 3))
        if self.defeats >= back_after:
            died_stage = active if active > 0 else (self._last_target or run_stage)
            was_pushing = bool(self.pushing) and (not frontier or self._last_target == frontier)
            self.defeats = 0
            self.pushing = False
            self._force_push_from = None
            self.last_power = power
            bridge.call("auto", auto_advance=False, auto_repeat=True)
            if was_pushing:
                self.next_push_at = now + float(rules.get("push_retry_minutes", 120)) * 60.0
                save_push_retry(self.next_push_at, self.last_power)
                fallback = gold_fallback if gold_mode else farm
                if fallback == farm and farm_set and farm != frontier:
                    # 经验关本身连续阵亡：清空经验关设置，改去真正安全的关卡
                    rules["xp_farm_stage"] = 0
                    try:
                        save_rules(rules)
                    except OSError:
                        pass
                    STATE["rules"] = rules
                    farm_set = False
                    sf = self._pick_safe_farm_stage(bridge, cleared, now)
                    farm = sf if sf > 0 else max(1, cleared)
                    fallback = farm
                    log_line(f"经验关连续阵亡，已清空经验挂机关，改回安全关卡（{farm} 关）")
                # 推图失败进入冷却：立刻让被延迟的自动实测（金币优先 / 经验关）接手
                if rules.get("gold_priority"):
                    self.last_gold_bench_check = 0.0
                if rules.get("auto_xp_bench"):
                    self.last_bench_check = 0.0
                self._stage_requested_at = now
                self._last_target = fallback
                self._stage_seen_running = False
                bridge.call("start_stage", stage=fallback)
                log_line(f"连续 {back_after} 次阵亡 -> 回退关卡 {fallback} 挂机，"
                         f"{rules.get('push_retry_minutes', 120)} 分钟后再试推图")
                return
            # 挂机关/狩猎目标本身连续阵亡：不能原地回退到同一关，标记不安全并换更低的关
            if died_stage > 0:
                self._unsafe_stages[died_stage] = now + 3600.0
            if xp_stage > 0 and died_stage == xp_stage:
                rules["xp_farm_stage"] = 0
                try:
                    save_rules(rules)
                except OSError:
                    pass
                STATE["rules"] = rules
                farm_set = False
                log_line(f"经验关 {died_stage} 连续阵亡，已清空经验挂机关")
            if died_stage > 0 and int(rules.get("gold_farm_stage") or 0) == died_stage:
                rules["gold_farm_stage"] = 0
                try:
                    save_rules(rules)
                except OSError:
                    pass
                STATE["rules"] = rules
                self.last_gold_bench_check = 0.0
                log_line(f"金币关 {died_stage} 连续阵亡，已清空金币挂机关，准备重新实测")
            new_farm = self._pick_safe_farm_stage(bridge, cleared, now)
            if new_farm <= 0:
                new_farm = max(1, cleared - 1) if cleared > 1 else 1
            if new_farm == died_stage and cleared > 1:
                new_farm = max(1, cleared - 1)
            # 连挂机关都打不过，短时间内也别急着去试更难的下一关
            self.next_push_at = max(self.next_push_at,
                                    now + float(rules.get("push_retry_minutes", 120)) * 60.0)
            save_push_retry(self.next_push_at, power)
            self._stage_requested_at = now
            self._last_target = new_farm
            self._stage_seen_running = False
            bridge.call("start_stage", stage=new_farm)
            log_line(f"关卡 {died_stage} 连续 {back_after} 次阵亡 -> 标记为不安全 1 小时，"
                     f"改去关卡 {new_farm} 挂机")
            return

        # 冷却期内战力明显上涨（飞升后从 1 级重新练级时涨得很快）就提前再试推图。
        # 注意：开着「刷金币优先」时也要提前试——之前 107 关就是战力从 11.3 万涨到
        # 13.9 万明明能过了，却因为金币优先模式被跳过，一直没有自动打。
        gain_need = 1.0 + float(rules.get("push_retry_power_gain", 0.03))
        if (now < self.next_push_at and not (lock_stage or guild_stage)
                and self.last_power > 0 and gain_need > 1.0
                and power >= self.last_power * gain_need):
            log_line(f"战力 {self.last_power:.0f}→{power:.0f} 已涨过提前重试线"
                     f"（+{(gain_need - 1.0) * 100:.0f}%），提前再试推图")
            self.next_push_at = 0.0
            save_push_retry(0.0, power)
            self.last_power = power
            self._force_push_from = cleared
            if gold_mode:
                log_line("刷金币优先期间也优先试一次新关卡（打赢/打不动后自动回去刷金币）")

        # Where do we want to be?  After a defeat we stay on the safe stage
        # until the retry window is over; otherwise we push the frontier.
        if lock_stage:
            target = lock_stage
        elif guild_stage:
            # 公会契约指定了固定关卡击杀任务：优先去把它做完
            target = guild_stage
        elif gold_mode and self._force_push_from is None:
            # 刷金币优先：固定刷实测金币/小时最高的关卡，不推图/不巡回
            target = gold_fallback
        elif not frontier:
            # 当前难度 107 已通关：在最高关挂机，等高难度解锁后自动切换
            target = farm
        elif now < self.next_push_at:
            # 冷却期内留在挂机关（默认最高已通关；设了 xp_farm_stage 就刷
            # 经验效率最高的关）。这里不能要求 defeats > 0：卡关（打不动但
            # 没死）时阵亡数是 0，那样刚退回去下一轮又会被推回瓶颈关。
            # 开了自动狩猎时优先去能推进狩猎图鉴升阶的关卡刷物种。
            hunt = self.hunt_pick_stage(bridge, rules, cleared) if rules.get("auto_hunt", True) else 0
            target = hunt or farm
        elif frontier_blocked:
            # 下一关暂时进不去（例如首领关次数用完 locked）：先挂安全关，等解锁
            target = farm
        elif (farm_set and self.last_power > 0 and gain_need > 1.0
              and power < self.last_power * gain_need):
            # 经验效率优先：既然经验关实测选出了当前效率最高的关卡（xp_farm_stage），
            # 平时就刷它；等战力涨过提前重试线（默认 +3%）再去试下一关推图，
            # 推图成功/受阻后仍回到最优经验关，不再一直慢慢磨低效关卡。
            target = farm
        else:
            target = frontier

        # 卡住 = 打不出伤害（击杀数不涨），不是「不通关的时间太长」。
        # 有些关怪物多、打得慢，但一直在推进，那种要继续打。
        if running and target == frontier and (active == target or run_stage == target):
            defeated = self.combat_defeated(bridge)
            if defeated is not None:
                if defeated != self._last_defeated:
                    self._last_defeated = defeated
                    self._last_defeated_at = now
                else:
                    stall = float(rules.get("push_stall_minutes", 3)) * 60.0
                    if self._last_defeated_at and now - self._last_defeated_at > stall:
                        minutes = int(stall // 60)
                        log_line(f"关卡 {target} 已有 {minutes} 分钟打不动任何怪 -> 退回 {farm} 挂机")
                        self._last_defeated = -1
                        self._last_defeated_at = now
                        self._force_push_from = None
                        self.pushing = False
                        self.next_push_at = now + float(rules.get("push_retry_minutes", 120)) * 60.0
                        save_push_retry(self.next_push_at, self.last_power)
                        if rules.get("gold_priority"):
                            self.last_gold_bench_check = 0.0
                        if rules.get("auto_xp_bench"):
                            self.last_bench_check = 0.0
                        bridge.call("auto", auto_advance=False, auto_repeat=True)
                        self._last_target = farm
                        self._stage_seen_running = False
                        bridge.call("start_stage", stage=farm)
                        return

        # 已经在打目标关就别动。除了 active_level，还要看 run_stage：
        # 切关后 active_level 要几秒才更新，光看它会导致每轮都重发
        # explore(target)，把正在进行的切换打断（实测在 44 关连续刷了 85 秒）。
        # run_stage 只用在一个时间窗内 —— 它不会随切关自动更新，放久了会把
        # 别的关卡（例如首领巡回的 43）误认成「已经在打 44」。
        if running and active == target:
            self._stage_seen_running = True
            return
        # 等待窗口覆盖 bridge 的 40 秒服务端重试回退周期，避免在游戏还在重试
        # /v1/runs/start 时又叠一条 explore 请求（会产生 409 revision_conflict
        # 并把经济请求队列顶到十几秒，让 503 更难恢复）。
        # 一旦这一轮已经真正跑起来过（_stage_seen_running），关卡打完关闭后
        # 立即允许下一次开局，不能把快速关卡拖慢 45 秒。
        just_requested = (run_stage == target and now - self._stage_requested_at < 45.0)
        if just_requested and not self._stage_seen_running:
            return

        # Nothing is running any more (the stage was cleared or we died) or
        # we are on the wrong stage -> move on.
        bridge.call("auto", auto_repeat=True, auto_advance=(target == frontier and not frontier_blocked))
        self._stage_seen_running = False
        res = bridge.call("start_stage", stage=target)
        self.last_push = now
        self._stage_requested_at = now
        self._last_target = target
        if res.get("ok"):
            if target == frontier:
                self.pushing = True
                self.last_power = power
                log_line(f"推图：关卡 {target}（战力 {power:.0f}）")
            else:
                self.pushing = False
                log_line(f"挂机关卡 {target}")
        else:
            err = str(res.get("error") or "")
            if "locked" in err.lower():
                # 这关现在进不去（典型：首领关挑战次数用完）：记住 10 分钟内别再撞，
                # 日志限频一次/分钟，并立刻改去安全的已通关关，不原地每 5 秒重试
                self._locked_until[target] = now + 600.0
                self._hunt_bad_stages.add(target)
                self._hunt_can_cache[target] = False
                self._hunt_stage = 0
                self._hunt_check_at = 0.0
                self._hunt_species_stages = None
                if target == frontier:
                    self.next_push_at = max(self.next_push_at, now + 600.0)
                    save_push_retry(self.next_push_at, self.last_power)
                if now - self._stage_fail_logged.get(target, 0.0) > 60:
                    self._stage_fail_logged[target] = now
                    log_line(f"关卡 {target} 当前进不去（locked，可能是首领次数用完），稍后再试")
                alt = farm if (farm != target and self._stage_usable(bridge, farm, now)) else 0
                if not alt:
                    alt = self._pick_safe_farm_stage(bridge, cleared, now)
                if alt > 0 and alt != target:
                    self._stage_requested_at = now
                    self._last_target = alt
                    self._stage_seen_running = False
                    bridge.call("start_stage", stage=alt)
                    log_line(f"改去关卡 {alt} 挂机")
            else:
                log_line(f"无法开始关卡 {target}：{err}")

    def _inventory_hud(self, bridge: Bridge) -> str:
        """背包界面节点路径（调用它自己的装备方法，等价于玩家手动点“装备”）。"""
        if self._inventory_hud_path:
            probe = bridge.call("node", path=self._inventory_hud_path, prop="is_open")
            if probe.get("ok"):
                return self._inventory_hud_path
            self._inventory_hud_path = ""
        for hit in bridge.call("tree").get("hits", []):
            if str(hit.get("script") or "").endswith("inventory_hud.gd"):
                self._inventory_hud_path = str(hit.get("path") or "")
                break
        return self._inventory_hud_path

    def _equip_via_inventory_ui(self, bridge: Bridge, slot: int, kind: str,
                                item_id: str) -> bool:
        """用背包界面自己的装备方法换装（= 玩家手动点“装备”的同一条路径）。

        实测背包界面关闭时它内部的背包快照可能过期，对部分格子不生效；
        所以没打开时先 toggle() 打开并等界面刷新，换完再关回原状态。
        """
        try:
            hud = self._inventory_hud(bridge)
        except BridgeError:
            return False
        if not hud:
            return False

        def _worn() -> str:
            try:
                eq = bridge.call("node", path="/root/HeroState", prop="equipment").get("value") or {}
            except BridgeError:
                return ""
            return str(eq.get(kind, "") or "")

        opened = False
        try:
            try:
                was_open = bool(bridge.call("node", path=hud, prop="is_open").get("value"))
            except BridgeError:
                was_open = True
            if not was_open:
                bridge.call("callnode", path=hud, method="toggle")
                opened = True
                # 1.1.6 的 toggle() 是异步展开界面（返回 GDScriptFunctionState），
                # 要等 is_open 真正变 true 再操作，否则内部快照还没刷新会没反应。
                for _ in range(14):
                    time.sleep(0.4)
                    try:
                        if bool(bridge.call("node", path=hud, prop="is_open").get("value")):
                            break
                    except BridgeError:
                        pass
            # 玩家手动点「装备」走的是先选中背包格、再触发 _equip_selected
            try:
                bridge.call("callnode", path=hud, method="_select_inventory", args=[slot])
                time.sleep(0.5)
                bridge.call("callnode", path=hud, method="_equip_selected")
            except BridgeError:
                pass
            # Steam 在线库存物品的换装是异步服务端动作，实测约 5 秒才回写
            # equipment；这里都等最多 20 秒再下结论，避免误判为“未生效”。
            for _ in range(40):
                time.sleep(0.5)
                if _worn() == str(item_id):
                    return True
            try:
                bridge.call("callnode", path=hud, method="_equip_inventory", args=[slot, kind])
            except BridgeError:
                pass
            for _ in range(12):
                time.sleep(0.5)
                if _worn() == str(item_id):
                    return True
            return False
        finally:
            if opened:
                try:
                    bridge.call("callnode", path=hud, method="toggle")
                except BridgeError:
                    pass

    def _equip_with_intent(self, bridge: Bridge, slot: int, kind: str,
                           item_id: str, cur_id: str) -> tuple[bool, str]:
        """换装：本地/普通装备直接 HeroState.equip 很快生效；Steam 来源的
        装备走背包界面（先选中再 _equip_selected，= 玩家手动点“装备”的同一条
        路），并等待服务端异步确认（约 5 秒，最长等 20 秒）。

        不再兜底调用 unequip：它和 equip 一样是异步服务端动作，网络/同步异常
        时返回 true 也不代表已脱下，反而可能把槽位清空或留下重复队列。
        """
        def _equipment() -> dict:
            return bridge.call("node", path="/root/HeroState", prop="equipment").get("value") or {}

        if str(_equipment().get(kind, "") or "") == str(item_id):
            return True, ""
        try:
            res = bridge.call("equip", index=slot, kind=kind)
        except BridgeError as exc:
            res = {"ok": False, "error": str(exc)}
        for _ in range(5):
            time.sleep(0.4)
            if str(_equipment().get(kind, "")) == str(item_id):
                return True, ""
        # 背包界面路径（Steam 在线库存装备的换装走游戏自己的异步确认流程）
        if self._equip_via_inventory_ui(bridge, slot, kind, item_id):
            return True, ""
        detail = str(res.get("error") or "未生效")
        return False, (f"直接换装未生效({detail})；背包界面换装尚未确认"
                       "（可能是服务器连接异常，稍后重试）")

    def tick_equip(self, bridge: Bridge, rules: dict[str, Any]) -> None:
        gear = bridge.call("gear")
        if not gear.get("ok"):
            return
        STATE["gear"] = gear.get("gear", [])
        now = time.time()
        smart = bool(rules.get("equip_smart", True))
        eval_cands: list[dict[str, Any]] | None = None
        if smart:
            eval_cands, _meta = self._equip_eval_ready(bridge, rules, now)
        if now - self.last_equip < 30:
            return                      # do not spam the equip flow
        if smart:
            if not eval_cands:
                return
            picks = []
            for cand in eval_cands:
                if cand.get("where") != "bag" or not cand.get("ok"):
                    continue
                key = f"{cand.get('slot')}:{cand.get('id')}"
                if key in self._equip_revert_blocked:
                    continue
                if now < self._equip_skip_until.get(key, 0.0):
                    continue
                picks.append(cand)
            if not picks:
                return
            self.last_equip = now
            cand = picks[0]
            key = f"{cand.get('slot')}:{cand.get('id')}"
            try:
                bag = bridge.call("bag").get("items") or []
            except BridgeError:
                return
            slot = next((int(x["slot"]) for x in bag
                         if str(x.get("id")) == str(cand.get("id"))), None)
            if slot is None:
                return
            before_power = self._status_power(bridge)
            ok, err = self._equip_with_intent(
                bridge, slot, str(cand["slot"]), str(cand.get("id")),
                str(cand.get("cur_id") or ""))
            after_power = self._status_power(bridge)
            if not ok:
                n = self._equip_fail_counts.get(key, 0) + 1
                self._equip_fail_counts[key] = n
                if n >= 3:
                    self._equip_skip_until[key] = now + 1800
                    self._equip_fail_counts.pop(key, None)
                    log_line(f"智能换装 {cand['slot']} 连续 {n} 次未生效，暂停尝试 30 分钟"
                             f"（{cand.get('id')}；{err}）")
                else:
                    self._equip_skip_until[key] = now + 60 * n
                    log_line(f"智能换装 {cand['slot']} 未生效（{n}/3：{err}），{60 * n} 秒后重试")
                return
            self._equip_fail_counts.pop(key, None)
            self._equip_skip_until.pop(key, None)
            log_line(
                f"智能换装（DPS/EHP）{cand['slot']}: {cand.get('cur_id') or '-'} -> {cand['id']}"
                f"（{cand['name']}；DPS {(float(cand['dps_ratio']) - 1) * 100:+.1f}%，"
                f"EHP {(float(cand['ehp_ratio']) - 1) * 100:+.1f}%，"
                f"综合 {(float(cand['score_ratio']) - 1) * 100:+.1f}%，"
                f"总战力 {before_power:.0f}→{after_power:.0f}）")
            # 换装后不按纸面战力回退；DPS/EHP 评估器会重新扫描并判断
            self._invalidate_equip_eval()
            return
        picks = gear_suggestions(STATE["gear"], float(rules.get("equip_min_gain", 0.0)))
        if picks:
            # 防止智能换装被“纸面战力略高但实战更弱”的旧装备换回去：
            # 若当前装备的有效进攻/被动属性明显强于候选、且候选的战力收益在
            # 容差 2% 以内，则不回退
            try:
                inst = bridge.call("node", path="/root/HeroState", prop="item_instances").get("value") or {}
                eq = bridge.call("node", path="/root/HeroState", prop="equipment").get("value") or {}
            except BridgeError:
                inst, eq = {}, {}
            tol = abs(float(rules.get("equip_power_tolerance_pct", 0.02)))
            kept = []
            for pick in picks:
                pick_key = f"{pick.get('kind')}:{pick.get('id')}"
                if now < self._equip_skip_until.get(pick_key, 0.0):
                    continue              # 连续未生效过，冷却后再试
                cand_raw0 = inst.get(str(pick.get("id")))
                if isinstance(cand_raw0, dict) and (bool(cand_raw0.get("sealed"))
                                                    or not bool(cand_raw0.get("revealed", True))):
                    continue              # 未鉴定的封印装备不能直接穿
                cur_id = str(eq.get(pick.get("kind"), "") or "")
                gain = float(pick.get("gain", 0.0) or 0.0)
                base = max(1.0, float(pick.get("equipped_power", 0.0) or 0.0))
                cur_raw = inst.get(cur_id)
                cand_raw = inst.get(str(pick.get("id")))
                if (isinstance(cur_raw, dict) and isinstance(cand_raw, dict)
                        and gain <= tol * base):
                    try:
                        cur_s = _effective_stats(bridge.call("call", method="effective_item_view",
                                                              args=[cur_raw]).get("result"))
                        cand_s = _effective_stats(bridge.call("call", method="effective_item_view",
                                                               args=[cand_raw]).get("result"))
                    except BridgeError:
                        cur_s, cand_s = {}, {}
                    guard = _smart_stat_note(cur_s, cand_s)
                    if guard:
                        key = f"{pick.get('kind')}:{pick.get('id')}"
                        if key not in self._smart_guard_logged:
                            self._smart_guard_logged.add(key)
                            log_line(f"跳过战力回退 {pick.get('kind')}: {pick.get('equipped_id')} -> "
                                     f"{pick.get('id')}（纸面 +{gain:.0f}，但当前实战更强：{guard}）")
                        continue
                kept.append(pick)
            picks = kept
        if picks:
            self.last_equip = now
            for pick in picks:
                key = f"{pick.get('kind')}:{pick.get('id')}"
                if key in self._equip_revert_blocked:
                    continue
                try:
                    bag = bridge.call("bag").get("items") or []
                except BridgeError:
                    return
                slot = next((int(x["slot"]) for x in bag
                             if str(x.get("id")) == str(pick.get("id"))), None)
                if slot is None:
                    continue
                before_power = self._status_power(bridge)
                ok, err = self._equip_with_intent(
                    bridge, slot, str(pick["kind"]), str(pick.get("id")),
                    str(pick.get("equipped_id") or ""))
                after_power = self._status_power(bridge)
                if not ok:
                    n = self._equip_fail_counts.get(key, 0) + 1
                    self._equip_fail_counts[key] = n
                    if n >= 3:
                        self._equip_skip_until[key] = now + 1800
                        self._equip_fail_counts.pop(key, None)
                        log_line(f"自动装备 {pick['kind']} 连续 {n} 次未生效，暂停尝试 30 分钟"
                                 f"（{pick.get('id')}；{err}）")
                    else:
                        self._equip_skip_until[key] = now + 60 * n
                        log_line(f"自动装备 {pick['kind']} 未生效（{n}/3：{err}），{60 * n} 秒后重试")
                    continue
                self._equip_fail_counts.pop(key, None)
                self._equip_skip_until.pop(key, None)
                if before_power > 0 and after_power > 0 and after_power + 0.5 < before_power:
                    self._revert_equip(bridge, str(pick["kind"]), str(pick["id"]),
                                       str(pick.get("equipped_id") or ""),
                                       before_power, after_power, "自动装备")
                    continue
                log_line(
                    f"自动装备 {pick['kind']}: {pick['equipped_id']}({pick['equipped_power']:.0f})"
                    f" -> {pick['id']}({pick['power']:.0f}, +{pick['gain']:.0f}，"
                    f"总战力 {before_power:.0f}→{after_power:.0f})")
            return
        # equip_smart 关闭时只走上面的纸面战力逻辑，不再做旧版启发式智能换装
        return

    def refresh_museum(self, bridge: Bridge) -> None:
        """Read-only museum snapshot so the panel always has numbers.

        Scanning never donates anything - the actual lighting stays behind
        auto_museum, because that one is still unreliable server-side.
        """
        now = time.time()
        if now - self.last_museum < 120:
            return
        self.last_museum = now
        scan = bridge.call("museum_scan")
        if scan.get("ok"):
            STATE["museum"] = {
                "total": scan.get("total", 0),
                "done": scan.get("done", 0),
                "feasible": scan.get("feasible") or [],
                "blocked_by_upgrade": scan.get("blocked_by_upgrade", 0),
            }

    def _museum_bad_item(self, iid: str, now: float) -> bool:
        return now < self._museum_bad_orders.get("item:" + str(iid), 0.0)

    def _museum_mark_bad_items(self, picks: list[str], now: float,
                               seconds: float = 1800.0) -> None:
        for iid in picks:
            if iid:
                self._museum_bad_orders["item:" + str(iid)] = now + seconds
        save_museum_bad_orders(self._museum_bad_orders)

    def _museum_clear_bad_items(self, picks: list[str]) -> None:
        changed = False
        for iid in picks:
            if self._museum_bad_orders.pop("item:" + str(iid), None) is not None:
                changed = True
        if changed:
            save_museum_bad_orders(self._museum_bad_orders)

    def _museum_picks_for(self, bridge: Bridge, oid: str, ctx: dict[str, Any],
                          now: float, fallback: list[Any] | None = None) -> list[str]:
        """为某个展品挑可捐候选，跳过服务器已拒绝过的物品，优先 registered。"""
        orders = museum_orders_meta()
        order = orders.get(oid) if isinstance(orders, dict) else None
        reqs = order.get("requirements") if isinstance(order, dict) else None
        if not isinstance(reqs, list) or not reqs:
            picks = [str(x) for x in (fallback or []) if x]
            return [p for p in picks if not self._museum_bad_item(p, now)]
        progress = (((ctx.get("progress") or {}).get(oid) or {})
                    if isinstance(ctx, dict) else {})
        picks: list[str] = []
        for rq in reqs:
            if not isinstance(rq, dict):
                continue
            rid = str(rq.get("id") or "")
            if not rid:
                continue
            try:
                if float(progress.get(rid, 0.0) or 0.0) >= 1.0:
                    continue
            except (TypeError, ValueError):
                pass
            res = bridge.call("call", method="museum_candidates", args=[oid, rid, ctx])
            cs = res.get("result") if isinstance(res.get("result"), list) else []
            chosen = ""
            fallback_id = ""
            for cand in cs:
                if not isinstance(cand, dict):
                    continue
                cid = str(cand.get("id") or "")
                if not cid or self._museum_bad_item(cid, now):
                    continue
                if bool(cand.get("registered", False)):
                    chosen = cid
                    break
                if not fallback_id:
                    fallback_id = cid
            if not chosen:
                chosen = fallback_id
            if chosen:
                picks.append(chosen)
        return picks

    def tick_museum(self, bridge: Bridge, rules: dict[str, Any]) -> bool:
        """点亮博物馆展品，同时为公会“博物馆捐赠”契约留余量。

        有捐赠契约时优先点亮（按需求件数）；没有时只点亮超出
        museum_reserve_orders 的部分，保留至少 N 个可直接捐的展品。
        1.0.4 起战斗中捐赠会被拒绝（status=battle），所以需要先回城；
        返回 True 表示“正在回城/处理博物馆”，这一轮别去开新关卡。
        """
        now = time.time()
        if self._museum_hold_stage:
            try:
                town = bridge.call("call", method="constellation_in_town").get("result") is True
            except BridgeError:
                town = False
            if not town:
                if now - self._museum_home_at >= 10:
                    self._museum_home_at = now
                    try:
                        bridge.call("home")
                    except BridgeError:
                        pass
                return True
        elif now - self.last_museum < 60:
            return False
        self.last_museum = now
        scan = bridge.call("museum_scan")
        if not scan.get("ok"):
            return False
        STATE["museum"] = scan
        feasible = scan.get("feasible") or []
        auto = bool(rules.get("auto_museum"))
        guild_on = bool(rules.get("auto_guild_task", True))
        need = int(self.guild_museum_need or 0) if guild_on else 0
        reserve = int(rules.get("museum_reserve_orders", 1) or 0) if guild_on else 0
        if not feasible:
            self._museum_hold_stage = False
            note = "empty"
            if note != self._museum_reserve_note:
                self._museum_reserve_note = note
                log_line("博物馆当前没有可直接捐赠的展品（事件物品/强化等级不足或展品暂时冷却）")
            return False
        if need > 0:
            ordered = sorted(feasible, key=lambda f: len(f.get("items") or []))
            targets = ordered[:min(need, len(ordered))]
        elif auto:
            if len(feasible) <= reserve:
                self._museum_hold_stage = False
                note = f"reserve:{len(feasible)}/{reserve}"
                if note != self._museum_reserve_note:
                    self._museum_reserve_note = note
                    log_line(f"博物馆留 {len(feasible)} 个可捐展品给公会捐赠任务（不点亮）")
                return False
            ordered = sorted(feasible, key=lambda f: len(f.get("items") or []))
            targets = ordered[reserve:]       # 保留需要物品最少的几个
        else:
            self._museum_hold_stage = False
            return False
        # 被服务器判 item_not_owned 的旧物品展品冷却 6 小时，避免反复重试（见下方标记）
        targets = [row for row in targets
                   if now >= self._museum_bad_orders.get(str(row.get("id") or ""), 0.0)]
        if not targets:
            self._museum_hold_stage = False
            return False
        # 每个展品都可能有多件同模板候选：服务器只认部分回执。这里按候选逐一
        # 排除服务器拒绝过的物品，而不是因为第一件不认就把整个展品封 30 分钟。
        try:
            ctx_res = bridge.call("call", method="museum_candidate_context")
            ctx = ctx_res.get("result") if isinstance(ctx_res.get("result"), dict) else {}
        except BridgeError:
            ctx = {}
        planned: list[tuple[dict[str, Any], list[str]]] = []
        for row in targets:
            oid = str(row.get("id") or "")
            if not oid:
                continue
            picks = self._museum_picks_for(bridge, oid, ctx, now, row.get("items"))
            if picks:
                planned.append((row, picks))
        if not planned:
            self._museum_hold_stage = False
            # 不要在这里重置成 guild:need/light:N，否则每 60 秒都会重复打印同一警告。
            note = "bad_items"
            if note != self._museum_reserve_note:
                self._museum_reserve_note = note
                log_line("博物馆：当前可捐展品的候选物品都被服务器拒绝（已冷却跳过；有新装备掉落时会自动再试）")
            return False
        self._museum_reserve_note = (f"guild:{need}" if need > 0
                                     else f"light:{len(targets)}")
        # 1.0.4：战斗中捐赠返回 status=battle（被拒绝），必须先回城
        try:
            town = bridge.call("call", method="constellation_in_town").get("result") is True
        except BridgeError:
            town = False
        if not town:
            if need > 0:
                self._museum_hold_stage = True
                if now - self._museum_home_at >= 10:
                    self._museum_home_at = now
                    try:
                        bridge.call("home")
                    except BridgeError:
                        pass
                    log_line("公会博物馆捐赠任务需要回城捐赠，自动回城")
                return True
            # 没有捐赠任务时，普通自动点亮只在自然回城时做，不打断关卡任务
            self._museum_hold_stage = False
            return False
        lit = 0
        failed = False
        for row, picks in planned:
            oid = str(row.get("id") or "")
            for iid in picks:
                if need > 0 and lit >= need:
                    break
                if not iid:
                    continue
                try:
                    prog_before = (bridge.call("call", method="museum_progress").get("result") or {}).get(oid)
                except BridgeError:
                    prog_before = None
                try:
                    env = bridge.call("call", method="donate_to_museum_many",
                                      args=[oid, [iid]])
                except BridgeError as exc:
                    log_line(f"博物馆捐赠请求失败 {oid}：{exc}")
                    failed = True
                    break
                if not env.get("ok"):
                    log_line(f"博物馆点亮失败 {oid}：{env.get('error') or '请求失败'}")
                    failed = True
                    break
                res = env.get("result")
                status = str(res.get("status", "")) if isinstance(res, dict) else ""
                fail_statuses = {"battle", "offline", "error", "failed", "invalid",
                                 "rejected", "inventory_stale", "unavailable", "busy",
                                 "no_candidates", "locked", "item_not_owned"}
                if isinstance(res, bool) and not res:
                    log_line(f"博物馆点亮失败 {oid}：服务器拒绝")
                    failed = True
                    break
                if not isinstance(res, dict):
                    log_line(f"博物馆点亮失败 {oid}：无效响应")
                    failed = True
                    break
                if status in fail_statuses:
                    log_line(f"博物馆点亮失败 {oid}：{status}")
                    if status == "item_not_owned":
                        # 旧本地回执被服务器永久判不认：冷却 6 小时；新掉落的
                        # 新物品 id 不受影响，会出现时立即再试。
                        self._museum_mark_bad_items([iid], now, seconds=21600.0)
                    elif status == "invalid":
                        self._museum_mark_bad_items([iid], now)
                    failed = True
                    break
                if status == "pending":
                    # pending 只是已提交，等服务器确认（progress 变化）才算成功
                    ok = False
                    deadline = time.time() + 12.0
                    while time.time() < deadline:
                        time.sleep(1.0)
                        try:
                            prog_now = (bridge.call("call", method="museum_progress").get("result") or {}).get(oid)
                        except BridgeError:
                            continue
                        if prog_now != prog_before:
                            ok = True
                            break
                    if ok:
                        lit += 1
                        self._museum_clear_bad_items([iid])
                        log_line(f"博物馆点亮 {oid}，消耗 {[iid]}（服务器已确认）")
                        continue
                    self._museum_mark_bad_items([iid], now)
                    log_line(f"博物馆捐赠未确认 {oid}（物品 {[iid]}，"
                             "服务器未确认，30 分钟内不再用该物品）")
                    failed = True
                    break
                # 其它非失败状态视为已提交成功
                lit += 1
                self._museum_clear_bad_items([iid])
                log_line(f"博物馆点亮 {oid}，消耗 {[iid]}")
            if failed or (need > 0 and lit >= need):
                break
        if need > 0 and lit > 0:
            self.guild_museum_need = max(0, need - lit)
            # 捐赠进度可能要等服务器同步，给 60 秒宽限，避免重复捐赠
            self._museum_pending_until = time.time() + 60
        self._museum_hold_stage = False
        return False

    def tick_museum_upgrade(self, bridge: Bridge, rules: dict[str, Any]) -> None:
        """Upgrade gear so blocked museum exhibits can be lit (spends resources)."""
        now = time.time()
        if now - self.last_museum_upgrade < 600:
            return
        self.last_museum_upgrade = now
        res = bridge.call("museum_upgrade",
                          max_gold=float(rules.get("museum_upgrade_max_gold", 50000)),
                          max_stones=float(rules.get("museum_upgrade_max_stones", 60)),
                          max_items=int(rules.get("museum_upgrade_max_items", 1)),
                          dry_run=False)
        if not res.get("ok"):
            return
        for row in res.get("done", []):
            log_line(f"博物馆强化 {row.get('order')} {row.get('name')}：{row.get('items')} 件，"
                     f"花费 {int(row.get('gold', 0))} 金 / {int(row.get('stones', 0))} 石")
        for row in res.get("skipped", []):
            log_line(f"博物馆强化跳过 {row.get('order')}：{row.get('reason')}")

    def tick_salvage(self, bridge: Bridge, rules: dict[str, Any], status: dict[str, Any]) -> None:
        used = int(status.get("bag_used", 0))
        bag_cap = int(status.get("bag_cap", 50))
        store_used = int(status.get("storage_used", 0))
        store_cap = int(status.get("storage_cap", 0))
        occupancy = float(status.get("occupancy", 0.0))
        threshold = float(rules.get("occupancy_threshold", 0.8))
        trigger = rules.get("trigger", "occupancy")
        occ_fire = (trigger == "always"
                    or (trigger == "occupancy" and occupancy >= threshold)
                    or (trigger == "bag_full" and used >= bag_cap))
        g = self.guild_dismantle if rules.get("auto_guild_task", True) else None
        guild_active = isinstance(g, dict) and float(g.get("need") or 0) > 0
        if not occ_fire and not guild_active:
            return
        limit = int(rules.get("batch_size", 10))
        cap = str(rules.get("rarity_cap", "Common"))
        keep = str(rules.get("keep_rarity", "Epic"))
        keep_rank = int(RARITY_ORDER.get(keep, 3))
        guild_slots: list[int] = []
        guild_take = 0
        guild_label = ""
        if guild_active and isinstance(g, dict):
            g_rarity = str(g.get("rarity") or "")
            g_slot = str(g.get("slot") or "")
            g_rank = int(RARITY_ORDER.get(g_rarity, 0)) if g_rarity else 0
            if g_rarity and g_rank >= keep_rank:
                key = f"{g.get('id')}|{g_rarity}|{g_slot}"
                if key != self._guild_dismantle_skip_logged:
                    self._guild_dismantle_skip_logged = key
                    log_line(f"公会分解任务需要 {g_rarity} 装备，达到保留档 {keep}，跳过自动分解")
            else:
                # 公会任务可能要求高于默认分解上限的稀有度；bridge 的 keep_from
                # 保护仍然生效，不会碰到传奇及以上。不限定稀有度的任务
                # （“分解 N 件装备”）允许从低到高补足到保留档以下，
                # 这样默认上限内的低稀有度被博物馆保护时也能完成任务。
                if g_rarity:
                    cap_req = (g_rarity if g_rank > int(RARITY_ORDER.get(cap, 0))
                               else cap)
                else:
                    max_cap_rank = max(0, keep_rank - 1)
                    cap_req = next((k for k, v in RARITY_ORDER.items()
                                    if v == max_cap_rank), cap)
                    if int(RARITY_ORDER.get(cap_req, 0)) < int(RARITY_ORDER.get(cap, 0)):
                        cap_req = cap
                cand = bridge.call("candidates", cap=cap_req)
                cands = cand.get("candidates", []) if cand.get("ok") else []
                # Steam 来源装备本地分解会返回 invalid（要游戏内走服务器分解），别选
                cands = [c for c in cands
                         if not str(c.get("id") or "").startswith("steam_")]
                matched = []
                for c in cands:
                    if g_rarity and str(c.get("rarity") or "") != g_rarity:
                        continue
                    if g_slot and str(c.get("kind") or "") != g_slot:
                        continue
                    if int(RARITY_ORDER.get(str(c.get("rarity") or ""), 9)) >= keep_rank:
                        continue
                    matched.append(c)
                # 优先用低稀有度装备凑数
                matched.sort(key=lambda c: (int(RARITY_ORDER.get(str(c.get("rarity") or ""), 9)),
                                            int(c.get("slot") or 0)))
                want = int(float(g.get("need") or 0))
                take = min(want, limit, len(matched))
                if take > 0:
                    guild_slots = [int(c["slot"]) for c in matched[:take]]
                    guild_take = len(guild_slots)
                    guild_label = " ".join(x for x in (g_rarity, g_slot) if x)
                else:
                    key = f"{g.get('id')}|nolocal|{g_rarity}|{g_slot}"
                    if key != self._guild_dismantle_skip_logged:
                        self._guild_dismantle_skip_logged = key
                        log_line("公会分解任务：背包里暂无可本地分解的装备"
                                 "（Steam 来源物品无法本地分解，不再重复尝试）")
        normal_slots: list[int] = []
        if occ_fire:
            remain_limit = max(0, limit - len(guild_slots))
            if remain_limit:
                data = bridge.call("candidates")
                cands = data.get("candidates", [])
                cands = [c for c in cands
                         if not str(c.get("id") or "").startswith("steam_")]
                if rules.get("auto_sell", True):
                    # 要拿去卖钱的稀有度别拆成材料
                    sell_rank = int(RARITY_ORDER.get(str(rules.get("sell_rarity", "Common")), 0))
                    cands = [c for c in cands
                             if int(RARITY_ORDER.get(str(c.get("rarity") or ""), 9)) > sell_rank]
                normal_slots = pick_candidates(cands, cap, remain_limit, keep)
        slots = guild_slots + [s for s in normal_slots if s not in guild_slots]
        if not slots:
            return
        result = bridge.call("salvage", slots=slots)
        if result.get("ok") is False:
            log_line(f"分解失败：{result.get('error')}")
            return
        res = result.get("result", {})
        res_status = str(res.get("status") or "") if isinstance(res, dict) else ""
        if res_status != "dismantled":
            # 分解没生效（如 Steam 来源/被锁/服务器拒绝）就别记账，也别刷屏
            if res_status != self._salvage_fail_logged:
                self._salvage_fail_logged = res_status
                log_line(f"分解未生效（{res_status or 'unknown'}），已跳过这 {len(slots)} 件")
            return
        self._salvage_fail_logged = ""
        if guild_take and isinstance(g, dict):
            g["need"] = max(0, int(float(g.get("need") or 0)) - guild_take)
            mid = str(g.get("id") or "")
            base = float(g.get("progress") or 0.0)
            pend = self._dismantle_pending.get(mid)
            if isinstance(pend, dict):
                base = max(base, float(pend.get("expected") or 0.0))
            expected = base + guild_take
            target = float(g.get("target") or 0.0)
            if target > 0:
                expected = min(target, expected)
            # 1.0.4 起分解进度要等关卡结算/回城才同步到服务器，先按本地预期记账
            self._dismantle_pending[mid] = {"expected": expected, "at": time.time()}
            label = f" {guild_label}" if guild_label else ""
            log_line(f"为公会任务分解 {guild_take} 件{label}装备"
                     f"（{g.get('id')} 还需 {g['need']} 件）")
            if g["need"] <= 0:
                try:
                    town = bridge.call("call", method="constellation_in_town").get("result") is True
                except BridgeError:
                    town = False
                if not town:
                    bridge.call("home")
                    # 给服务器结算留足时间：这期间先不重新开打，并让公会检查
                    # 下一轮立刻执行（进度入账后就能自动领取）
                    self._guild_sync_hold_until = time.time() + 20
                    self.last_guild_check = 0.0
                    log_line("公会分解任务已完成，自动回城同步进度")
        log_line(
            f"分解 {len(slots)} 件（占用 {occupancy * 100:.1f}% 背包 {used}+仓库 {store_used}"
            f"/{bag_cap}+{store_cap}）-> {res.get('status')} "
            f"rewards={json.dumps(res.get('rewards', {}), ensure_ascii=False)}")


def automation_loop(auto: Automation, stop: threading.Event, interval: float) -> None:
    while not stop.is_set():
        if STATE.get("stop_requested"):
            log_line("退出助手")
            stop.set()
            break
        # 只要不是用户在面板上手动暂停，即使游戏侧 paused=True（重测子进程会临时暂停
        # 游戏）也要守护游戏进程：游戏崩了/退出了必须自动重启，否则会永久卡住
        if not user_paused():
            auto.supervise_game()
        try:
            auto.tick()
        except Exception as exc:            # keep the loop alive
            STATE["last_error"] = str(exc)
            log_line(f"自动化异常：{exc}")
        stop.wait(interval)


# ------------------------------------------------------------------ panel

PANEL_HTML = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Mini Legends Idle 挂机助手</title>
<style>
:root{color-scheme:dark;--bg:#0e1116;--panel:#171c23;--inset:#12171e;--line:#2b323d;--text:#e7e9ee;--muted:#8e98a8;
--gold:#e5ba73;--gold-dim:#3d3222;--green:#7bd1a8;--red:#ef9b9b;--blue:#7cb7ff;
--ok:#3fb950;--warn:#d29922;--bad:#f85149;--accent:#58a6ff;--r0:#8b949e;--r1:#3fb950;--r2:#58a6ff;--r3:#bc8cff;--r4:#d29922;--r5:#f85149}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);font:13px/1.6 "Microsoft YaHei UI","Microsoft YaHei","Segoe UI",sans-serif}
button,input,select{font:inherit;color:var(--text)}
button{cursor:pointer}
h1,h2,h3,p{margin:0}
small{color:var(--muted)}
[hidden]{display:none!important}
.topbar{display:flex;align-items:center;gap:14px;flex-wrap:wrap;padding:10px 18px;background:linear-gradient(180deg,#1a212a,#151a21);border-bottom:1px solid var(--line);position:sticky;top:0;z-index:20}
.brand{display:flex;align-items:center;gap:10px;min-width:210px}
.brand-mark{width:34px;height:34px;border-radius:9px;display:flex;align-items:center;justify-content:center;font-size:18px;background:radial-gradient(circle at 30% 25%,#4a3a22,#1d1710);border:1px solid #6f5937;color:var(--gold)}
.brand strong{display:block;font-size:14px;letter-spacing:.4px;font-weight:650}
.brand strong span{color:var(--gold);font-weight:500}
.brand small{display:block;font-size:10px;margin-top:1px}
.topbar-status{display:flex;gap:6px;flex-wrap:wrap;flex:1;min-width:260px}
.pill{display:inline-flex;align-items:center;gap:6px;padding:3px 10px;border-radius:20px;font-size:11px;border:1px solid var(--line);background:var(--inset);color:var(--muted);white-space:nowrap}
.pill.on{color:var(--green);border-color:#38614c;background:#183025}
.pill.off{color:var(--red);border-color:#633b43;background:#352327}
.pill.wait{color:var(--warn);border-color:#5a4823;background:#2a2416}
.pill.bad{color:var(--red);border-color:#633b43;background:#352327}
.topbar-actions{display:flex;align-items:center;gap:7px;flex-wrap:wrap}
.clock{font-size:11px;color:var(--muted);min-width:56px;text-align:right;font-variant-numeric:tabular-nums}
.btn,.tbtn,.chip{background:#21262d;border:1px solid var(--line);border-radius:7px;padding:5px 11px;font-size:12px;color:var(--text);cursor:pointer;transition:.12s}
.btn:hover,.chip:hover{background:#2d333b;border-color:#3d444d}
.btn.primary{background:rgba(88,166,255,.16);border-color:rgba(88,166,255,.45);color:var(--accent)}
.btn.gold{background:rgba(229,186,115,.13);border-color:#6f5937;color:var(--gold)}
.btn.ok{background:rgba(63,185,80,.16);border-color:rgba(63,185,80,.5);color:var(--ok)}
.btn.warn{background:rgba(210,153,34,.13);border-color:#5a4823;color:var(--warn)}
.btn.danger{background:rgba(248,81,73,.1);border-color:#5a2c30;color:var(--red)}
.btn.small{padding:3px 8px;font-size:11px}
.tabs{display:flex;gap:4px;flex-wrap:wrap;align-items:center;padding:0 18px;background:#131820;border-bottom:1px solid var(--line);position:sticky;top:55px;z-index:19}
.tab{background:transparent;border:0;border-bottom:2px solid transparent;padding:10px 14px;font-size:12px;color:var(--muted);cursor:pointer}
.tab:hover{color:var(--text)}
.tab.active{color:var(--gold);border-bottom-color:var(--gold)}
#monitor{margin-left:auto;font-size:11px;color:var(--green);padding:4px 0}
#monitor.paused{color:var(--warn)}
main{padding:14px 18px 26px;max-width:1440px;margin:0 auto}
.page{display:block}
.page[hidden]{display:none!important}
.page-heading{display:flex;align-items:flex-end;justify-content:space-between;gap:12px;flex-wrap:wrap;margin:2px 0 12px}
.page-heading h1{font-size:19px;font-weight:650;letter-spacing:.3px}
.page-heading p{font-size:11px;color:var(--muted);margin-top:4px;line-height:1.7}
.heading-actions{display:flex;gap:7px;flex-wrap:wrap;align-items:center}
.panel{background:var(--panel);border:1px solid var(--line);border-radius:11px;padding:14px;margin-bottom:12px}
.panel-title{display:flex;align-items:center;justify-content:space-between;gap:10px;font-size:12px;color:var(--gold);font-weight:600;margin-bottom:10px}
.panel-title small{font-weight:400}
.metrics{display:grid;grid-template-columns:repeat(auto-fit,minmax(132px,1fr));gap:9px;margin-bottom:12px}
.metric{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:11px 13px;min-width:0}
.metric span{display:block;font-size:11px;color:var(--muted)}
.metric strong{display:block;font-size:19px;font-weight:650;margin-top:3px;font-variant-numeric:tabular-nums;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.metric small{display:block;font-size:10px;margin-top:2px}
.bar{height:8px;background:#0d1117;border-radius:5px;overflow:hidden;border:1px solid var(--line)}
.bar>i{display:block;height:100%;width:0;background:linear-gradient(90deg,#3fb950,#d29922 70%,#f85149);transition:width .4s}
.row{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin-bottom:9px}
.row:last-child{margin-bottom:0}
.seg{display:inline-flex;gap:4px;padding:4px;background:var(--inset);border:1px solid var(--line);border-radius:9px;flex-wrap:wrap}
.chip{border-radius:7px;padding:5px 12px;font-size:12px;background:transparent;border-color:transparent;color:var(--muted)}
.chip:hover{color:var(--text);background:#1c242e}
.chip.on{background:rgba(229,186,115,.14);border-color:#6f5937;color:var(--gold)}
.switch-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(230px,1fr));gap:8px}
.switch-card{display:flex;gap:10px;align-items:flex-start;padding:10px 12px;background:var(--inset);border:1px solid var(--line);border-radius:9px;cursor:pointer;transition:.12s}
.switch-card:hover{border-color:#4a5668}
.switch-card input{accent-color:var(--gold);width:16px;height:16px;margin:2px 0 0;flex-shrink:0;cursor:pointer}
.switch-card strong{display:block;font-size:12px;font-weight:500}
.switch-card small{display:block;font-size:10px;line-height:1.65;margin-top:2px;color:var(--muted)}
.field-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(180px,1fr));gap:9px}
.field{display:flex;flex-direction:column;gap:4px;font-size:11px;color:var(--muted)}
.field input,.field select{background:var(--inset);border:1px solid var(--line);border-radius:7px;padding:6px 9px;font-size:12px;color:var(--text);width:100%}
.field input:focus,.field select:focus{outline:2px solid var(--gold);outline-offset:1px}
.hint{font-size:11px;color:var(--muted);line-height:1.8}
.kv{display:flex;justify-content:space-between;gap:10px;padding:5px 0;border-bottom:1px dashed #20262e;font-size:12px}
.kv:last-child{border-bottom:0}
.kv span:first-child{color:var(--muted)}
.pick{user-select:all;-webkit-user-select:all;cursor:copy}
table{width:100%;border-collapse:collapse}
td,th{padding:5px 6px;text-align:left;border-bottom:1px solid #20262e;font-size:12px}
th{color:var(--muted);font-weight:600;font-size:11px}
.table-wrap{overflow:auto}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(78px,1fr));gap:6px}
.slot{background:#11161d;border:1px solid var(--line);border-radius:8px;padding:7px 4px 5px;font-size:11px;overflow:hidden;min-width:0;text-align:center}
.slot .icon{width:38px;height:38px;margin:0 auto 5px;border-radius:9px;display:flex;align-items:center;justify-content:center;font-size:20px;line-height:1;background:#0d1117;border:1px solid #2b323d;padding:1px;overflow:hidden}
.slot .icon .tile{display:block;width:34px;height:34px;background-repeat:no-repeat;background-size:272px 272px;background-color:transparent}
.slot .nm{font-size:10px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.slot .id{font-size:9px;color:#6e7681;margin-top:2px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.r0{border-left:3px solid var(--r0)}.r1{border-left:3px solid var(--r1)}.r2{border-left:3px solid var(--r2)}
.r3{border-left:3px solid var(--r3)}.r4{border-left:3px solid var(--r4)}.r5{border-left:3px solid var(--r5)}
.slot.r0 .icon{border-color:#5a6470;background:#1a2028}
.slot.r1 .icon{border-color:#2f7a52;background:#13251c}
.slot.r2 .icon{border-color:#2f5f9a;background:#12203a}
.slot.r3 .icon{border-color:#6a4b9a;background:#211834}
.slot.r4 .icon{border-color:#8a6a2f;background:#2a2113}
.slot.r5 .icon{border-color:#8f3b3b;background:#2c1717}
.log{font-family:Consolas,monospace;font-size:11px;height:52vh;min-height:280px;overflow:auto;background:#0d1117;border:1px solid var(--line);border-radius:8px;padding:10px;white-space:pre-wrap;line-height:1.75}
.log div{color:#9fb0c0;padding:1px 0}
.log div:last-child{color:var(--text)}
.log .tag-hunt{color:var(--gold)}
.log .tag-fail{color:var(--red)}
.log .tag-ok{color:var(--green)}
.search{background:var(--inset);border:1px solid var(--line);border-radius:7px;padding:6px 10px;font-size:12px;min-width:200px;flex:1;max-width:320px}
.footnote{font-size:10px;color:var(--muted);margin-top:8px;line-height:1.8}
@media(max-width:760px){main{padding:12px}.topbar{gap:8px}.tabs{top:auto;position:static}.brand small{display:none}}
</style></head><body>
<header class="topbar">
  <div class="brand">
    <div class="brand-mark">⚔</div>
    <div><strong>MINI LEGENDS IDLE <span>挂机助手</span></strong><small>v<span id="b-ver">-</span> · 自动挂机 · 飞升 · 公会 · 博物馆 · 狩猎图鉴</small></div>
  </div>
  <div class="topbar-status">
    <span class="pill" id="b-game">游戏 -</span>
    <span class="pill" id="b-link">bridge -</span>
    <span class="pill" id="b-auto">自动化 -</span>
    <span class="pill" id="b-stage">关卡 -</span>
    <span class="pill" id="b-occ">占用 -</span>
    <span class="pill" id="b-gold">金币 -</span>
  </div>
  <div class="topbar-actions">
    <span class="hint" id="upd-inline" style="font-size:11px"></span>
    <button id="btn-update" class="btn ghost" onclick="checkUpdate()">🔄 检查更新</button>
    <button id="btn-pause" class="btn primary" onclick="togglePause()">⏸ 暂停自动化</button>
    <button class="btn ghost" onclick="act('enter')">进入世界</button>
    <button class="btn danger" onclick="act('stop')">退出助手</button>
    <span class="clock" id="clock"></span>
  </div>
</header>
<nav class="tabs">
  <button class="tab active" data-tab="overview">概览</button>
  <button class="tab" data-tab="automation">自动化设置</button>
  <button class="tab" data-tab="gear">背包与仓库</button>
  <button class="tab" data-tab="museum">博物馆 · 狩猎</button>
  <button class="tab" data-tab="achievements">成就</button>
  <button class="tab" data-tab="logs">日志</button>
  <button class="tab" data-tab="about">反馈</button>
  <span id="monitor">● 运行中</span>
</nav>
<main>
<div class="panel" id="update-banner" hidden>
  <div class="panel-title">🆕 发现助手新版本 <span id="upd-latest"></span> <small id="upd-current"></small></div>
  <div id="upd-notes" class="hint" style="white-space:pre-wrap;max-height:150px;overflow:auto;line-height:1.7"></div>
  <div class="row" style="margin-top:8px">
    <button class="btn gold" id="btn-install-update" onclick="installUpdate()">⬇️ 自动更新并重启</button>
    <button class="btn small" onclick="act('open_release')">打开下载页</button>
    <button class="btn small" onclick="dismissUpdate()">忽略此版本</button>
    <span class="hint" id="upd-status"></span>
  </div>
</div>
<!-- ============ 概览 ============ -->
<section class="page" id="page-overview">
  <div class="page-heading">
    <div><h1>总览</h1><p id="ov-sub">实时读取游戏状态，每秒刷新。</p></div>
    <div class="heading-actions">
      <button class="btn" onclick="act('equip')">立即换装</button>
      <button class="btn" onclick="act('salvage')">立即分解</button>
      <button class="btn" onclick="act('start_game')">启动游戏</button>
      <button class="btn gold" onclick="saveRules()">保存规则</button>
    </div>
  </div>
  <div class="metrics" id="metrics"></div>
  <div class="panel">
    <div class="panel-title">占用与材料 <small id="occ-text"></small></div>
    <div class="bar"><i id="occbar"></i></div>
    <div class="row" style="margin-top:10px" id="stats"></div>
  </div>
  <div class="panel">
    <div class="panel-title">策略快捷选择</div>
    <div class="row">
      <div class="seg" id="mode-seg">
        <button class="chip" id="chip-hunt" onclick="toggleRule('auto_hunt')">🏹 自动狩猎</button>
        <button class="chip" id="chip-gold" onclick="toggleGoldMode()">💰 刷金币优先</button>
        <button class="chip" id="chip-museum" onclick="toggleRule('auto_museum')">🏛 自动博物馆</button>
      </div>
    </div>
    <div class="row">
      <div class="seg">
        <button class="chip" onclick="act('set_stage',{stage:parseInt(document.getElementById('ov-stage').value||'0',10)})">切到关卡</button>
      </div>
      <input class="search" id="ov-stage" type="number" min="1" placeholder="输入关卡号" style="max-width:120px;flex:0 0 110px">
      <button class="btn small" onclick="lockCurrent()">🔒 锁定当前关卡</button>
      <button class="btn small" onclick="act('unlock')">解除锁定</button>
      <span class="hint" id="lock-hint"></span>
    </div>
    <div class="row">
      <span class="hint" id="rules-hint"></span>
    </div>
  </div>
  <div class="panel">
    <div class="panel-title">装备与战力</div>
    <div class="table-wrap"><table><thead><tr><th>部位</th><th>当前装备</th><th>战力</th><th>更优装备</th><th>预计</th><th>提升</th></tr></thead>
    <tbody id="gear-ov"></tbody></table></div>
  </div>
</section>
<!-- ============ 自动化设置 ============ -->
<section class="page" id="page-automation" hidden>
  <div class="page-heading">
    <div><h1>自动化设置</h1><p>点选开关即时生效并保存到本机规则文件。</p></div>
    <div class="heading-actions">
      <button class="btn" onclick="act('enter')">进入世界</button>
      <button class="btn" onclick="act('salvage')">立即分解</button>
      <button class="btn gold" onclick="saveRules()">保存规则</button>
    </div>
  </div>
  <div class="panel">
    <div class="panel-title">功能开关</div>
    <div class="switch-grid" id="switch-grid"></div>
  </div>
  <div class="panel">
    <div class="panel-title">关卡与推图</div>
    <div class="field-grid">
      <label class="field">锁定关卡（0=不锁）<input type="number" id="lock_stage" min="0"></label>
      <label class="field">经验挂机关（0=最高已通）<input type="number" id="xp_farm_stage" min="0"></label>
      <label class="field">金币挂机关（刷金币优先）<input type="number" id="gold_farm_stage" min="0"></label>
      <label class="field">连续阵亡回退次数<input type="number" id="defeat_back_after" min="1" max="20"></label>
      <label class="field">推图冷却（分钟）<input type="number" id="push_retry_minutes" min="0"></label>
      <label class="field">战力提升提前重试（%）<input type="number" id="push_retry_power_gain" step="0.01" min="0"></label>
      <label class="field">卡关判定（分钟）<input type="number" id="push_stall_minutes" min="1"></label>
      <label class="field">每关经验实测秒数<input type="number" id="xp_bench_seconds" min="5"></label>
      <label class="field">每关金币实测秒数<input type="number" id="gold_bench_seconds" min="5"></label>
    </div>
    <div class="row" style="margin-top:10px">
      <label class="hint">切到关卡</label>
      <input class="search" id="set_stage" type="number" min="1" placeholder="关卡号" style="max-width:120px;flex:0 0 110px">
      <button class="btn small" onclick="act('set_stage',{stage:parseInt(document.getElementById('set_stage').value||'0',10)})">切换</button>
      <button class="btn small" onclick="act('lock_stage',{stage:parseInt(document.getElementById('set_stage').value||'0',10)})">锁定</button>
      <button class="btn small" onclick="act('unlock')">解锁</button>
    </div>
  </div>
  <div class="panel">
    <div class="panel-title">分解与出售</div>
    <div class="field-grid">
      <label class="field">自动分解上限<select id="rarity_cap"><option>Common</option><option>Uncommon</option><option>Rare</option><option>Epic</option><option>Legendary</option><option>Excellent</option></select></label>
      <label class="field">保留档（该档及以上不拆）<select id="keep_rarity"><option>Epic</option><option>Legendary</option><option>Excellent</option></select></label>
      <label class="field">触发方式<select id="trigger"><option value="occupancy">占用率阈值</option><option value="bag_full">背包满</option><option value="always">始终</option></select></label>
      <label class="field">占用率阈值（0~1）<input type="number" id="occupancy_threshold" step="0.05" min="0" max="1"></label>
      <label class="field">每批分解件数<input type="number" id="batch_size" min="1" max="50"></label>
      <label class="field">自动出售到哪一档<select id="sell_rarity"><option>Common</option><option>Uncommon</option><option>Rare</option></select></label>
      <label class="field">出售检查间隔（秒）<input type="number" id="sell_interval_seconds" min="5"></label>
      <label class="field">保留普通锻造石<input type="number" id="material_keep_common" min="0"></label>
      <label class="field">保留罕见锻造石<input type="number" id="material_keep_uncommon" min="0"></label>
      <label class="field">保留稀有锻造石<input type="number" id="material_keep_rare" min="0"></label>
      <label class="field">换装最小战力提升<input type="number" id="equip_min_gain" min="0"></label>
      <label class="field">旧版智能换装容差（%）<input type="number" id="equip_power_tolerance_pct" step="0.01" min="0"></label>
      <label class="field">DPS/EHP 换装 DPS 权重<input type="number" id="equip_eval_dps_weight" step="0.05" min="0"></label>
      <label class="field">DPS/EHP 换装 EHP 权重<input type="number" id="equip_eval_ehp_weight" step="0.05" min="0"></label>
      <label class="field">换装综合提升门槛（%）<input type="number" id="equip_eval_min_score_gain_pct" step="0.1" min="0"></label>
      <label class="field">换装 DPS 保底比例<input type="number" id="equip_eval_min_dps_ratio" step="0.01" min="0"></label>
      <label class="field">换装 EHP 保底比例<input type="number" id="equip_eval_min_ehp_ratio" step="0.01" min="0"></label>
      <label class="field">换装评估扫描间隔（秒）<input type="number" id="equip_eval_interval_seconds" min="10"></label>
    </div>
  </div>
  <div class="panel">
    <div class="panel-title">定时与其它</div>
    <div class="field-grid">
      <label class="field">公会升级检查间隔（秒）<input type="number" id="guild_upgrade_interval_seconds" min="10"></label>
      <label class="field">邮箱检查间隔（秒）<input type="number" id="mail_check_interval_seconds" min="30"></label>
      <label class="field">成就检查间隔（秒）<input type="number" id="achievement_check_interval_seconds" min="15"></label>
      <label class="field">博物馆预留展品数<input type="number" id="museum_reserve_orders" min="0"></label>
    </div>
    <div class="footnote">规则保存在 %LOCALAPPDATA%\\MiniLegendsIdleAssistant\\config\\rules.json；修改后立即写入。</div>
  </div>
</section>
<!-- ============ 背包与装备 ============ -->
<section class="page" id="page-gear" hidden>
  <div class="page-heading">
    <div><h1>背包与仓库</h1><p>当前穿戴、可替换装备、背包与仓库存货一览。</p></div>
    <div class="heading-actions">
      <button class="btn" onclick="act('equip')">立即换装</button>
      <button class="btn" onclick="act('salvage')">立即分解</button>
    </div>
  </div>
  <div class="panel">
    <div class="panel-title">背包物品 <small id="bagcount"></small></div>
    <div class="grid" id="bag"></div>
  </div>
  <div class="panel">
    <div class="panel-title">仓库物品 <small id="storagecount"></small></div>
    <div class="grid" id="storage"></div>
  </div>
</section>
<!-- ============ 博物馆 · 狩猎 ============ -->
<section class="page" id="page-museum" hidden>
  <div class="page-heading">
    <div><h1>博物馆 · 狩猎图鉴</h1><p>自动点亮展品与自动狩猎选关信息。</p></div>
    <div class="heading-actions">
      <button class="btn" onclick="saveRules()">保存规则</button>
    </div>
  </div>
  <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(300px,1fr));gap:12px">
    <div class="panel"><div class="panel-title">博物馆</div><div id="museum"></div></div>
    <div class="panel">
      <div class="panel-title">自动狩猎 <small>图鉴升阶加成</small></div>
      <div id="hunt"></div>
    </div>
  </div>
</section>
<!-- ============ 成就 ============ -->
<section class="page" id="page-achievements" hidden>
  <div class="page-heading">
    <div><h1>成就系统</h1><p>自动领取已达成的成就称号（永久叠加、全账号生效），并展示 Steam 成就进度。</p></div>
    <div class="heading-actions">
      <button class="btn" onclick="act('claim_achievements')">立即检查并领取</button>
      <button class="btn gold" onclick="saveRules()">保存规则</button>
    </div>
  </div>
  <div class="metrics" id="ach-metrics"></div>
  <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(320px,1fr));gap:12px">
    <div class="panel"><div class="panel-title">可领取称号 <small id="ach-ready-text"></small></div><div id="ach-ready"></div></div>
    <div class="panel"><div class="panel-title">进行中 <small>进度最接近的成就</small></div><div id="ach-progress"></div></div>
  </div>
  <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(320px,1fr));gap:12px">
    <div class="panel"><div class="panel-title">称号分组 <small id="ach-group-text"></small></div><div id="ach-groups"></div></div>
    <div class="panel"><div class="panel-title">Steam 成就 <small id="steam-count"></small></div><div id="steam-list" style="max-height:340px;overflow:auto"></div></div>
  </div>
</section>
<!-- ============ 日志 ============ -->
<section class="page" id="page-logs" hidden>
  <div class="page-heading">
    <div><h1>事件日志</h1><p>最近 400 条运行事件，自动滚动到最新。</p></div>
    <div class="heading-actions">
      <input class="search" id="log-filter" placeholder="过滤关键词，如 狩猎 / 飞升 / 分解 / 失败">
    </div>
  </div>
  <div class="panel" style="padding:10px"><div class="log" id="log"></div></div>
</section>
<!-- ============ 反馈 ============ -->
<section class="page" id="page-about" hidden>
  <div class="page-heading"><div><h1>遇到问题？</h1><p>加群时请附上下面这些信息，方便快速定位。</p></div></div>
  <div class="panel">
    <div class="kv"><span>反馈 QQ 群</span><span class="pick">1140287927</span></div>
    <div class="kv"><span>运行日志</span><span class="pick">%LOCALAPPDATA%\\MiniLegendsIdleAssistant\\data\\runtime\\assistant.log</span></div>
    <div class="kv"><span>配置文件</span><span class="pick">%LOCALAPPDATA%\\MiniLegendsIdleAssistant\\config\\rules.json</span></div>
    <div class="footnote">请附上：助手版本、游戏版本、你想做什么、实际发生了什么，以及 assistant.log 最后 20 行。</div>
  </div>
</section>
</main>
<script>
const RI={Common:0,Uncommon:1,Rare:2,Epic:3,Legendary:4,Excellent:5};
let rules={}, lastLog='', lastState={}, uiPaused=false;
function togglePause(){ act(uiPaused?'resume':'pause'); }
const recent={};
function touch(k){recent[k]=Date.now()+2500;}
function isRecent(k){return (recent[k]||0)>Date.now();}
async function api(p,o){try{const r=await fetch(p,o);return await r.json()}catch(e){return{}}}
function hint(t){const e=document.getElementById('rules-hint');if(e)e.textContent=t||'';}
function esc(s){return String(s==null?'':s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));}
function showTab(name){
  const btn=document.querySelector('.tab[data-tab="'+name+'"]'); if(!btn) return;
  document.querySelectorAll('.tab').forEach(x=>x.classList.toggle('active',x===btn));
  document.querySelectorAll('.page').forEach(p=>{p.hidden=(p.id!=='page-'+name);});
}
function switchTabs(){
  document.querySelectorAll('.tab').forEach(b=>{
    b.onclick=()=>{
      showTab(b.dataset.tab);
      try{history.replaceState(null,'','#'+b.dataset.tab);}catch(e){}
    };
  });
  const h=(location.hash||'').replace('#','');
  if(h) showTab(h);
}
function buildSwitchCards(){
  const defs=[
    ['auto_stage','自动推图 / 回退','自动推进关卡，连续阵亡自动回退挂机'],
    ['auto_equip','自动换装（背包）','背包里有更强装备自动换上'],
    ['auto_equip_storage','自动换装（仓库）','仓库里更强装备自动取出换上'],
    ['equip_smart','智能换装（DPS/EHP）','按当前总属性评估实战输出与生存，综合更优就换'],
    ['auto_ascend','自动飞升','满级且材料够了自动回城飞升'],
    ['auto_hunt','自动狩猎','冷却挂机时去图鉴物种升阶关卡刷怪'],
    ['auto_difficulty','自动切换难度','当前难度通关 107 且更高难度解锁时自动切换'],
    ['auto_xp_bench','自动经验关重测','等级/战力变化后自动实测最优经验关'],
    ['auto_sell','自动出售装备','按出售档位把装备卖给商店'],
    ['auto_clean_storage','自动清理仓库旧装备','占用高时把仓库低稀有度旧装备取出卖给商店'],
    ['auto_sell_excess_materials','出售多余锻造石','背包快满时卖掉超保留量的锻造石'],
    ['auto_guild_claim','公会契约自动领取','完成契约后自动领取并解封印验证'],
    ['auto_guild_task','公会任务自动前往','公会指定关卡击杀任务自动去做'],
    ['auto_guild_reroll_cursed','公会诅咒任务自动更换','遇到需要诅咒关卡的公会委托时用每日免费次数更换掉'],
    ['auto_guild_upgrade','公会能力自动升级','用公会代币自动点满能力升级'],
    ['auto_mail_claim','邮箱定时领取','定期刷新邮箱并领取未领附件'],
    ['auto_claim_achievements','成就称号自动领取','达成条件后自动领取永久叠加的属性加成'],
    ['auto_pvp','每日 PvP 自动对决','自动消耗入场券挑最弱对手并领取结算'],
    ['auto_museum','自动博物馆点亮','自动捐赠可点亮展品'],
    ['auto_museum_upgrade','博物馆自动强化','花资源强化到门槛再点亮（默认关）'],
    ['respect_loot_filter','遵守游戏筛选','只分解游戏筛选设为分解的物品'],
    ['auto_enter','自动进入世界','角色大厅自动点进入世界'],
    ['auto_start_game','自动启动游戏','助手启动时游戏没开就通过 Steam 启动'],
  ];
  const box=document.getElementById('switch-grid');
  box.innerHTML=defs.map(([k,t,d])=>{
    return '<label class="switch-card"><input type="checkbox" id="sw-'+k+'" data-rule="'+k+'"><span><strong>'+esc(t)+'</strong><small>'+esc(d)+'</small></span></label>';
  }).join('');
  box.querySelectorAll('input[data-rule]').forEach(el=>{
    el.onchange=()=>{const k=el.dataset.rule;rules[k]=el.checked;touch(k);saveRules(true);};
  });
}
function bindField(id,key,kind){
  const el=document.getElementById(id); if(!el) return;
  el.onchange=()=>{
    let v=el.value;
    if(kind==='int') v=parseInt(v||'0',10)||0;
    else if(kind==='float') v=parseFloat(v||'0')||0;
    rules[key]=v; touch(key); saveRules(true);
  };
}
function bindAllFields(){
  bindField('lock_stage','lock_stage','int');
  bindField('xp_farm_stage','xp_farm_stage','int');
  bindField('gold_farm_stage','gold_farm_stage','int');
  bindField('defeat_back_after','defeat_back_after','int');
  bindField('push_retry_minutes','push_retry_minutes','float');
  bindField('push_retry_power_gain','push_retry_power_gain','float');
  bindField('push_stall_minutes','push_stall_minutes','float');
  bindField('xp_bench_seconds','xp_bench_seconds','int');
  bindField('gold_bench_seconds','gold_bench_seconds','int');
  for(const k of ['rarity_cap','keep_rarity','trigger','sell_rarity']){bindField(k,k,'str');}
  for(const [k,kind] of [['occupancy_threshold','float'],['batch_size','int'],['sell_interval_seconds','float'],
    ['material_keep_common','int'],['material_keep_uncommon','int'],['material_keep_rare','int'],
    ['equip_min_gain','float'],['equip_power_tolerance_pct','float'],
    ['equip_eval_dps_weight','float'],['equip_eval_ehp_weight','float'],
    ['equip_eval_min_score_gain_pct','float'],['equip_eval_min_dps_ratio','float'],
    ['equip_eval_min_ehp_ratio','float'],['equip_eval_interval_seconds','float'],
    ['guild_upgrade_interval_seconds','float'],['mail_check_interval_seconds','float'],
    ['achievement_check_interval_seconds','int'],['museum_reserve_orders','int']]) bindField(k,k,kind);
}
async function saveRules(silent){
  const res=await api('/api/action',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action:'save',rules:rules})});
  if(!silent){ hint(res&&res.message?res.message:'规则已保存'); }
  else if(res&&res.message){ hint('已保存'); setTimeout(()=>{const e=document.getElementById('rules-hint');if(e&&e.textContent==='已保存')e.textContent='';},1600); }
  refresh();
}
async function act(a,extra){
  const body=Object.assign({action:a,rules:rules},extra||{});
  if(a==='pause'){ uiPaused=true; setPaused(true); }
  if(a==='resume'){ uiPaused=false; setPaused(false); }
  const res=await api('/api/action',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
  if(res&&res.message) hint(res.message);
  refresh();
}
function lockCurrent(){
  const cur=(lastState.stage||{}).current||0;
  if(cur>0) act('lock_stage',{stage:cur}); else hint('当前没有关卡');
}
function toggleRule(k){
  rules[k]=!rules[k]; touch(k);
  const sw=document.getElementById('sw-'+k); if(sw) sw.checked=!!rules[k];
  saveRules(true);
}
async function toggleGoldMode(){
  const on=!(rules.gold_priority);
  const res=await api('/api/action',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action:'gold_priority',enabled:on})});
  if(res&&res.message) hint(res.message);
  refresh();
}
function setPaused(p){
  const pb=document.getElementById('btn-pause');
  if(pb){pb.textContent=p?'▶ 继续挂机':'⏸ 暂停自动化';pb.className='btn '+(p?'ok':'primary');}
  const m=document.getElementById('monitor');
  if(m){m.textContent=p?'● 已暂停':'● 运行中';m.className=p?'paused':'';}
}
function pill(id,cls,txt){const e=document.getElementById(id);if(e){e.className='pill '+cls;e.textContent=txt;}}
const KIND_ICON={weapon:'⚔️',helmet:'🪖',chest:'🛡️',pants:'👖',boots:'🥾',earring:'💠',ring:'💍',necklace:'📿',gloves:'🧤',shoulder:'🎽',wings:'🪽',offhand:'🛡️',material:'📦'};
function itemIcon(it){
  const k=String(it.kind||'').replace(/_[0-9]+$/,'');
  if(k==='material'){
    const n=String(it.name_cn||it.name||'');
    if(n.indexOf('锻造石')>=0||n.indexOf('重铸石')>=0) return '🔨';
    if(n.indexOf('宝石')>=0) return '💎';
    if(n.indexOf('飞升')>=0) return '🔮';
    if(n.indexOf('石')>=0||n.indexOf('核心')>=0) return '🪨';
    return '📦';
  }
  return KIND_ICON[k]||'❔';
}
let TILES={}, MTILES={};
function tileStyle(it){
  const tpl=String(it.template||'');
  if(!tpl) return '';
  if(tpl in TILES){
    const idx=Number(TILES[tpl])||0;
    const page=Math.floor(idx/64), r=idx%64, col=r%8, row=Math.floor(r/8);
    return "background-image:url('/assets/panel_icons/page_"+page+".webp');background-position:-"+(col*34)+"px -"+(row*34)+"px";
  }
  if(tpl in MTILES){
    const idx=Number(MTILES[tpl])||0;
    const col=idx%8, row=Math.floor(idx/8);
    const mrows=Math.max(1,Math.ceil(Object.keys(MTILES).length/8));
  return "background-image:url('/assets/panel_icons/material_sheet.webp');background-position:-"+(col*34)+"px -"+(row*34)+"px;background-size:272px "+(mrows*34)+"px";
  }
  return '';
}
function matStyle(it){
  const ri=RI[it.rarity]||0;
  const col=ri%3, row=Math.floor(ri/3);
  return "background-image:url('/assets/panel_icons/material_rarity.webp');background-position:-"+(col*34)+"px -"+(row*34)+"px;background-size:102px 68px";
}
function slotHtml(it,withLv){
  const ri=RI[it.rarity]||0;
  const nm=it.name_cn||it.name||it.kind_cn||it.id;
  const lv=withLv&&it.item_level?('Lv'+it.item_level+' '):'';
  const sub=[it.kind_cn||'',it.rarity_cn||''].filter(Boolean).join(' · ');
  const tip=esc((it.id||'')+' '+(nm||'')+' '+(it.template||''));
  const k=String(it.kind||'').replace(/_[0-9]+$/,'');
  let ts=tileStyle(it);
  if(!ts && k==='material') ts=matStyle(it);
  const ic=ts?('<i class="tile" style="'+ts+'"></i>'):itemIcon(it);
  return '<div class="slot r'+ri+'" title="'+tip+'"><div class="icon">'+ic+'</div><div class="nm">'+esc(nm)+'</div><div class="id">'+esc(lv+sub)+'</div></div>';
}
Promise.all([
  fetch('/assets/panel_icons/tiles.json').then(r=>r.json()).catch(()=>({})),
  fetch('/assets/panel_icons/material_tiles.json').then(r=>r.json()).catch(()=>({}))
]).then(([a,b])=>{TILES=a||{};MTILES=b||{};lastLog='';refresh();});
function gearRows(gear){
  return (gear||[]).map(r=>{
    const c=r.candidate||{};
    const cur=r.equipped_id?(r.equipped_name||r.equipped_id):'（空槽）';
    const cand=c.id?((c.name_cn||c.name||c.id)+' · '+(c.rarity_cn||c.rarity||'')):'已是最优';
    return '<tr><td>'+esc(r.kind_cn||r.kind)+'</td><td title="'+esc(r.equipped_id||'')+'">'+esc(cur)+'</td><td>'+Math.round(r.equipped_power||0)+'</td>'+
      '<td title="'+esc(c.id||'')+'">'+esc(cand)+'</td><td>'+(c.id?Math.round(c.power):'—')+'</td><td>'+(c.id?'+'+Math.round(r.gain):'—')+'</td></tr>';
  }).join('');
}
let dismissedUpdate='';
try{dismissedUpdate=localStorage.getItem('mli_update_dismissed')||'';}catch(e){}
function renderUpdate(u,ver){
  const el=document.getElementById('update-banner'); if(!el) return;
  if(!u||!u.has_update){ el.hidden=true; return; }
  if(dismissedUpdate&&String(dismissedUpdate)===String(u.latest)){ el.hidden=true; return; }
  el.hidden=false;
  const lt=document.getElementById('upd-latest'); if(lt) lt.textContent='v'+(u.latest||'');
  const cu=document.getElementById('upd-current'); if(cu) cu.textContent='（当前 v'+(u.current||ver||'')+'）';
  const nt=document.getElementById('upd-notes'); if(nt) nt.textContent=(u.notes||'').replace(/\\r/g,'')||'点击下方按钮前往 GitHub Releases 下载新版本。';
  const st=document.getElementById('upd-status'); if(st) st.textContent=u.checked_at?('检查于 '+new Date(u.checked_at*1000).toLocaleString()):'';
}
async function checkUpdate(){
  const ib=document.getElementById('upd-inline'); if(ib) ib.textContent='检查中…';
  const btn=document.getElementById('btn-update'); if(btn) btn.disabled=true;
  const r=await api('/api/update/check');
  if(btn) btn.disabled=false;
  if(r&&r.ok){
    renderUpdate(r,lastState&&lastState.version);
    if(ib) ib.textContent=r.has_update?('发现新版本 v'+r.latest):('已是最新 v'+(r.current||''));
  }else{
    if(ib) ib.textContent='检查失败：'+((r&&r.error)||'网络不可用');
  }
}
function dismissUpdate(){
  const u=(lastState&&lastState.update)||{};
  if(u.latest){dismissedUpdate=String(u.latest);try{localStorage.setItem('mli_update_dismissed',dismissedUpdate);}catch(e){}}
  renderUpdate(u);
}
function renderUpdateProgress(pr){
  if(!pr||!pr.phase) return;
  const st=document.getElementById('upd-status');
  const ib=document.getElementById('upd-inline');
  const btn=document.getElementById('btn-install-update');
  const busy=['starting','downloading','verifying','extracting','applying'].includes(pr.phase);
  let txt='';
  if(pr.phase==='starting') txt=pr.message||'检查最新版本…';
  else if(pr.phase==='downloading') txt='正在下载 '+(pr.percent!=null?Number(pr.percent).toFixed(1)+'% ':'')+(pr.message||'');
  else if(pr.phase==='verifying') txt='校验 SHA-256…';
  else if(pr.phase==='extracting') txt='解压更新包…';
  else if(pr.phase==='applying') txt=pr.message||'正在替换并重启助手…';
  else if(pr.phase==='error') txt='更新失败：'+(pr.error||'未知错误');
  if(st) st.textContent=txt;
  if(ib) ib.textContent=busy?('更新：'+txt):(pr.phase==='error'?txt:'');
  if(btn){
    btn.disabled=busy;
    btn.textContent=pr.phase==='error'?'⬇️ 重试自动更新':(busy?'⏳ 正在更新…':'⬇️ 自动更新并重启');
  }
}
async function installUpdate(){
  if(!confirm('将自动下载新版本、校验并替换重启助手（不会关闭游戏），继续吗？')) return;
  const ib=document.getElementById('upd-inline'); if(ib) ib.textContent='准备更新…';
  const res=await api('/api/action',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action:'install_update'})});
  const pr=(res&&res.result)||{};
  if(!pr.ok){ if(ib) ib.textContent='无法开始更新：'+(pr.error||'未知错误'); }
  refresh();
}
async function refresh(){
  const d=await api('/api/state');
  lastState=d;
  const ver=d.version||''; const bv=document.getElementById('b-ver'); if(bv&&ver) bv.textContent=ver;
  renderUpdate(d.update||{},ver);
  renderUpdateProgress(d.update_progress||{});
  const nr=d.rules||{};
  for(const k in nr){ if(!isRecent(k)) rules[k]=nr[k]; else if(!(k in rules)) rules[k]=nr[k]; }
  const st=d.status||{}, stage=d.stage||{}, ach=d.achievements||{};
  pill('b-game', d.game_running?'on':'off', d.game_running?'游戏运行中':'游戏未运行');
  pill('b-link', d.connected?'on':'wait', d.connected?'bridge 已连接':'bridge 未连接');
  pill('b-auto', d.paused?'wait':(d.automation?'on':'off'), d.paused?'已暂停':(d.automation?'自动化运行中':'自动化已暂停'));
  uiPaused=!!d.paused;
  setPaused(uiPaused);
  pill('b-stage','wait','关卡 '+(stage.current||'-')+' / 已通 '+(stage.highest_cleared!=null?stage.highest_cleared:'-'));
  const occ=(st.occupancy||0)*100;
  pill('b-occ', occ>=(rules.occupancy_threshold||0.8)*100?'bad':'on','占用 '+occ.toFixed(1)+'%');
  pill('b-gold','wait','金币 '+(st.gold?Number(st.gold).toLocaleString():'-'));
  const oc=document.getElementById('occbar'); if(oc) oc.style.width=Math.min(100,occ)+'%';
  const ot=document.getElementById('occ-text'); if(ot) ot.textContent='背包 '+(st.bag_used||0)+'/'+(st.bag_cap||0)+' · 仓库 '+(st.storage_used||0)+'/'+(st.storage_cap||0);
  const mat=d.materials||{};
  const stoneNames={common:'普通',uncommon:'罕见',rare:'稀有',epic:'史诗',legendary:'传奇'};
  const matTxt=['common','uncommon','rare','epic','legendary'].filter(r=>mat['upgrade_stone_'+r]!=null).map(r=>stoneNames[r]+' '+mat['upgrade_stone_'+r]).join(' / ')||'—';
  const liveN=(d.bag||[]).length+(d.storage||[]).length+((d.gear||[]).filter(r=>r.equipped_id).length);
  const up=Math.floor((d.uptime||0)/60);
  document.getElementById('metrics').innerHTML=[
    ['角色等级',(st.level||'—'),'满级 80 可飞升'],
    ['总战力',st.power?Math.round(st.power).toLocaleString():'—','自动换装保护'],
    ['金币',st.gold?Number(st.gold).toLocaleString():'—','出售与关卡收益'],
    ['背包',(st.bag_used||0)+'/'+(st.bag_cap||0),'容量'],
    ['仓库',(st.storage_used||0)+'/'+(st.storage_cap||0),'容量'],
    ['占用率',occ.toFixed(1)+'%','阈值 '+Math.round((rules.occupancy_threshold||0.8)*100)+'%'],
    ['当前关卡',stage.current||'—','最高已通 '+(stage.highest_cleared!=null?stage.highest_cleared:'—')],
    ['成就称号',(ach.total?((ach.owned||0)+'/'+ach.total):'—'),'可领 '+((ach.claimable||[]).length)+' 个'],
    ['运行时长',up>=60?Math.floor(up/60)+' 时 '+(up%60)+' 分':up+' 分','本次会话'],
  ].map(([k,v,s])=>'<div class="metric"><span>'+esc(k)+'</span><strong>'+esc(v)+'</strong><small>'+esc(s)+'</small></div>').join('');
  document.getElementById('stats').innerHTML=[['锻造石',matTxt],['物品总数',liveN]].map(([k,v])=>'<div class="kv"><span>'+k+'</span><span>'+esc(v)+'</span></div>').join('');
  const gh=gearRows(d.gear);
  const gov=document.getElementById('gear-ov'); if(gov) gov.innerHTML=gh;
  const gfu=document.getElementById('gear-full'); if(gfu) gfu.innerHTML=gh;
  const items=d.bag||[];
  document.getElementById('bagcount').textContent=items.length+' 件';
  document.getElementById('bag').innerHTML=items.map(it=>slotHtml(it,false)).join('');
  const store=d.storage||[];
  const scEl=document.getElementById('storagecount'); if(scEl) scEl.textContent=store.length+' 件';
  const stEl=document.getElementById('storage');
  if(stEl) stEl.innerHTML=store.map(it=>slotHtml(it,true)).join('');
  const mz=d.museum||{};
  const mzTotal=mz.total||0, mzDone=mz.done||0;
  const mzPct=mzTotal?((mzDone/mzTotal)*100).toFixed(1):'0.0';
  const mzFeasible=(mz.feasible||[]);
  const muse=document.getElementById('museum');
  if(muse) muse.innerHTML=
    '<div class="kv"><span>展品总数</span><span>'+mzTotal+'</span></div>'+
    '<div class="kv"><span>已点亮</span><span>'+mzDone+'（'+mzPct+'%）</span></div>'+
    '<div class="kv"><span>现在能点亮</span><span>'+mzFeasible.length+'</span></div>'+
    '<div class="kv"><span>卡强化等级</span><span>'+(mz.blocked_by_upgrade||0)+'</span></div>'+
    '<div class="kv"><span>可点亮展品</span><span>'+esc(mzFeasible.slice(0,3).map(f=>f.name_cn||f.name||f.id).join('、')||'—')+'</span></div>';
  const h=d.hunt||{};
  const hh=document.getElementById('hunt');
  if(hh) hh.innerHTML=
    '<div class="kv"><span>当前目标物种</span><span title="'+esc(h.target||'')+'">'+esc(h.target_name||h.target||'—')+'</span></div>'+
    '<div class="kv"><span>离升阶还差</span><span>'+(h.remaining!=null?h.remaining:'—')+' 只</span></div>'+
    '<div class="kv"><span>前往关卡</span><span>'+(h.stage||'—')+'</span></div>'+
    '<div class="kv"><span>自动狩猎</span><span>'+(rules.auto_hunt?'开启':'关闭')+'</span></div>'+
    '<div class="footnote">图鉴按物种累计击杀数升阶，提供伤害/生命/防御/金币/掉落/经验等永久加成。</div>';
  const achEl=document.getElementById('ach-metrics');
  if(achEl){
    if(!ach.available || !ach.total){
      achEl.innerHTML='<div class="hint">'+(ach.error?('读取成就失败：'+esc(ach.error)):'尚未同步成就数据')+'</div>';
      ['ach-ready','ach-progress','ach-groups','steam-list'].forEach(id=>{const e=document.getElementById(id);if(e)e.innerHTML='';});
    }else{
      const pend=d.achievement_pending||ach.pending||'';
      const claim=ach.claimable||[];
      achEl.innerHTML=[
        ['称号已领取',(ach.owned||0)+' / '+ach.total,'共 '+ach.total+' 个成就称号'],
        ['可领取称号',claim.length,rules.auto_claim_achievements===false?'自动领取已关闭':'自动领取已开启'],
        ['称号加成总计',ach.bonuses_text||'—','永久叠加 · 全账号生效'],
        ['Steam 成就',ach.steam.done+' / '+ach.steam.total,'解锁后由游戏自动同步'],
      ].map(([k,v,s])=>'<div class="metric"><span>'+esc(k)+'</span><strong>'+esc(v)+'</strong><small>'+esc(s)+'</small></div>').join('');
      const readyEl=document.getElementById('ach-ready');
      const rt=document.getElementById('ach-ready-text');
      if(rt) rt.textContent=claim.length?('可领 '+claim.length+' 个'):'暂无';
      if(readyEl) readyEl.innerHTML=claim.length?claim.map(c=>'<div class="kv"><span>'+esc(c.name)+' <small style="color:var(--muted)">'+esc(c.group_name)+'</small></span><span>'+esc(c.requirement)+' · '+esc(c.bonus_text)+(pend===c.id?' · 领取中…':'')+'</span></div>').join(''):'<div class="hint">当前没有可领取的称号。'+(rules.auto_claim_achievements?'已开启自动领取，达成后会在这里出现并自动领取。':'')+'</div>';
      const progEl=document.getElementById('ach-progress');
      const prog=ach.in_progress||[];
      if(progEl) progEl.innerHTML=prog.length?prog.map(t=>'<div class="kv"><span>'+esc(t.name)+' <small style="color:var(--muted)">'+esc(t.group_name)+'</small></span><span>'+esc(t.requirement)+' · '+esc(t.cur_text)+'/'+esc(t.target_text)+'</span></div><div class="bar" style="height:4px;margin:0 0 6px"><i style="width:'+Math.max(0,Math.min(100,t.percent||0))+'%"></i></div>').join(''):'<div class="hint">暂无进行中的成就</div>';
      const grpEl=document.getElementById('ach-groups');
      const gt=document.getElementById('ach-group-text');
      if(gt) gt.textContent='已领取 '+(ach.owned||0)+' / '+ach.total;
      if(grpEl) grpEl.innerHTML=(ach.groups||[]).map(g=>'<div class="kv"><span>'+esc(g.name)+'</span><span>已领 '+g.owned+' / '+g.total+(g.claimable?(' · 可领 '+g.claimable):'')+'</span></div>').join('')+'<div class="footnote">领取称号后，增益永久叠加，全账号生效，无需展示称号。</div>';
      const steamEl=document.getElementById('steam-list');
      const sct=document.getElementById('steam-count');
      if(sct) sct.textContent=ach.steam.done+' / '+ach.steam.total;
      if(steamEl) steamEl.innerHTML=(ach.steam.items||[]).map(a=>'<div class="kv" style="'+(a.done?'opacity:.55':'')+'"><span title="'+esc(a.id)+'">'+(a.done?'✓ ':'○ ')+esc(a.name)+'</span><span style="text-align:right;max-width:60%">'+esc(a.desc)+'</span></div>').join('');
    }
  }
  const ev=d.events||[];
  const filt=(document.getElementById('log-filter')||{}).value||'';
  const shown=filt?ev.filter(l=>l.indexOf(filt)>=0):ev;
  const txt=shown.join('\\n');
  if(txt!==lastLog){
    lastLog=txt;
    const l=document.getElementById('log');
    if(l){l.innerHTML=shown.map(line=>{
      let cls='';
      if(/失败|错误|locked|异常/.test(line)) cls='tag-fail';
      else if(/自动狩猎|狩猎/.test(line)) cls='tag-hunt';
      else if(/完成|已领取|已保存|成功/.test(line)) cls='tag-ok';
      return '<div class="'+cls+'">'+esc(line)+'</div>';
    }).join(''); l.scrollTop=l.scrollHeight;}
  }
  // sync switches & fields
  document.querySelectorAll('input[data-rule]').forEach(el=>{
    const k=el.dataset.rule;
    if(!isRecent(k)) el.checked=!!rules[k];
  });
  for(const k of ['rarity_cap','keep_rarity','trigger','sell_rarity']){
    const e=document.getElementById(k); if(e&&!isRecent(k)&&document.activeElement!==e) e.value=rules[k];
  }
  for(const k of ['lock_stage','xp_farm_stage','gold_farm_stage','defeat_back_after','push_retry_minutes','push_retry_power_gain','push_stall_minutes','xp_bench_seconds','gold_bench_seconds','occupancy_threshold','batch_size','sell_interval_seconds','material_keep_common','material_keep_uncommon','material_keep_rare','equip_min_gain','equip_power_tolerance_pct','equip_eval_dps_weight','equip_eval_ehp_weight','equip_eval_min_score_gain_pct','equip_eval_min_dps_ratio','equip_eval_min_ehp_ratio','equip_eval_interval_seconds','guild_upgrade_interval_seconds','mail_check_interval_seconds','achievement_check_interval_seconds','museum_reserve_orders']){
    const e=document.getElementById(k); if(e&&!isRecent(k)&&document.activeElement!==e) e.value=(rules[k]==null?'':rules[k]);
  }
  const ch=document.getElementById('chip-hunt'); if(ch) ch.classList.toggle('on',!!rules.auto_hunt);
  const cg=document.getElementById('chip-gold'); if(cg){const on=!!rules.gold_priority;cg.classList.toggle('on',on);cg.textContent=on?'💰 刷金币优先：开启':'💰 刷金币优先';}
  const cm=document.getElementById('chip-museum'); if(cm) cm.classList.toggle('on',!!rules.auto_museum);
  const lh=document.getElementById('lock-hint'); if(lh) lh.textContent=rules.lock_stage?('已锁定关卡 '+rules.lock_stage):(rules.xp_farm_stage?('经验挂机关 '+rules.xp_farm_stage):'');
  const lf=document.getElementById('log-filter'); if(lf&&!lf.oninput) lf.oninput=()=>{lastLog='';refresh();};
  document.getElementById('clock').textContent=new Date().toLocaleTimeString();
}
switchTabs(); buildSwitchCards(); bindAllFields();
setInterval(refresh,1000); refresh();
</script></body></html>"""


class PanelHandler(BaseHTTPRequestHandler):
    server_version = "MLIAssistant"

    def log_message(self, fmt: str, *args: Any) -> None:  # keep the console clean
        pass

    def _send(self, code: int, body: bytes, ctype: str = "application/json; charset=utf-8") -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(body)
        except OSError:
            pass

    def _json(self, data: Any, code: int = 200) -> None:
        self._send(code, json.dumps(data, ensure_ascii=False).encode("utf-8"))

    def do_GET(self) -> None:
        if self.path in ("/", "/index.html"):
            self._send(200, PANEL_HTML.encode("utf-8"), "text/html; charset=utf-8")
            return
        if self.path == "/api/state":
            self._json(panel_state())
            return
        if self.path == "/api/update":
            self._json(STATE.get("update") or {"ok": False, "current": app_version()})
            return
        if self.path == "/api/update/check":
            self._json(update_check_and_store())
            return
        if self.path.startswith("/assets/panel_icons/"):
            name = os.path.basename(self.path)
            if name in ("tiles.json", "material_tiles.json", "page_0.webp", "page_1.webp",
                        "page_2.webp", "page_3.webp", "page_4.webp",
                        "material_sheet.webp", "material_rarity.webp"):
                path = panel_icons_dir() / name
                if path.is_file():
                    ctype = "application/json; charset=utf-8" if name.endswith(".json") else "image/webp"
                    self._send(200, path.read_bytes(), ctype)
                    return
            self._json({"error": "not found"}, 404)
            return
        self._json({"error": "not found"}, 404)

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        try:
            req = json.loads(raw.decode("utf-8"))
        except ValueError:
            self._json({"message": "bad json"}, 400)
            return
        action = str(req.get("action", ""))
        rules = STATE.get("rules") or load_rules()
        if action == "save":
            new_rules = req.get("rules") or {}
            for key, value in new_rules.items():
                if key in DEFAULT_RULES:
                    rules[key] = value
            save_rules(rules)
            STATE["rules"] = rules
            log_line("规则已更新")
            self._json({"message": "规则已保存"})
            return
        self._json({"message": f"已触发 {action}", "result": panel_action(action, req, rules)})


def panel_state() -> dict[str, Any]:
    status = STATE.get("status") or {}
    return {
        "version": app_version(),
        "update": STATE.get("update") or {},
        "update_progress": STATE.get("update_progress") or {},
        "rules": STATE.get("rules") or {},
        "connected": STATE.get("connected", False),
        "loaded": STATE.get("loaded", False),
        "paused": STATE.get("paused", False),
        "stop_requested": STATE.get("stop_requested", False),
        "game_running": STATE.get("game_running", False),
        "automation": STATE.get("automation", True),
        "restarts": STATE.get("restarts", 0),
        "status": status,
        "materials": STATE.get("materials") or status.get("materials") or {},
        "gear": STATE.get("gear") or [],
        "museum": STATE.get("museum") or {},
        "stage": STATE.get("stage") or {},
        "bag": STATE.get("bag") or [],
        "storage": STATE.get("storage") or [],
        "hunt": STATE.get("hunt") or {},
        "achievements": STATE.get("achievements") or {},
        "achievement_pending": STATE.get("achievement_pending") or "",
        "events": STATE.get("events") or [],
        "last_error": STATE.get("last_error", ""),
        "uptime": int(time.time() - STATE.get("started_at", time.time())),
    }


def panel_action(action: str, req: dict[str, Any], rules: dict[str, Any]) -> Any:
    if action == "install_update":
        return start_update_install()
    if action == "open_release":
        url = str((STATE.get("update") or {}).get("url") or RELEASES_PAGE)
        if not url.startswith(RELEASES_PAGE):
            url = RELEASES_PAGE
        try:
            webbrowser.open(url)
            return {"ok": True, "url": url}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": str(exc)}
    try:
        bridge = open_bridge(rules)
    except BridgeError as exc:
        return {"ok": False, "error": str(exc)}
    try:
        if action == "gold_priority":
            enabled = bool(req.get("enabled"))
            rules["gold_priority"] = enabled
            if enabled:
                # 开启时重新实测最优金币关
                rules["gold_farm_stage"] = 0
                meta = load_gold_bench_meta()
                if meta:
                    meta.pop("failed_at", None)
                    try:
                        gold_bench_meta_file().parent.mkdir(parents=True, exist_ok=True)
                        gold_bench_meta_file().write_text(json.dumps(meta, ensure_ascii=False),
                                                          encoding="utf-8")
                    except OSError:
                        pass
            save_rules(rules)
            STATE["rules"] = rules
            if CURRENT_AUTO is not None:
                try:
                    CURRENT_AUTO.last_gold_bench_check = 0.0
                except Exception:
                    pass
            log_line("刷金币优先：开启，自动实测最优刷金币关卡" if enabled else "刷金币优先：关闭，恢复正常挂机")
            return {"ok": True, "gold_priority": enabled,
                    "gold_farm_stage": int(rules.get("gold_farm_stage") or 0)}
        if action in ("pause", "resume"):
            paused = action == "pause"
            if paused and CURRENT_AUTO is not None:
                try:
                    CURRENT_AUTO.abort_bench_processes("已暂停自动化")
                except Exception:
                    pass
            res = bridge.call("control", paused=paused)
            if paused:
                bridge.call("home")          # stop the auto combat as well
            mark_user_paused(paused)         # 防止经验重测子进程结束后擅自恢复
            STATE["paused"] = paused         # 面板立刻反映状态，不用等下一轮 tick
            log_line("已暂停自动化" if paused else "已继续自动化")
            return res
        if action == "stop":
            res = bridge.call("control", stop=True)
            bridge.call("auto", auto_repeat=False, auto_advance=False)
            bridge.call("home")
            STATE["stop_requested"] = True
            log_line("已请求退出助手（角色回城、自动重复已关）")
            return res
        if action == "salvage":
            bridge.call("set", cap=rules.get("rarity_cap", "Common"),
                        keep_from=rules.get("keep_rarity", "Epic"),
                        respect_filter=bool(rules.get("respect_loot_filter", True)))
            data = bridge.call("candidates")
            slots = pick_candidates(data.get("candidates", []), rules.get("rarity_cap", "Common"),
                                    int(rules.get("batch_size", 10)), rules.get("keep_rarity", "Epic"))
            if not slots:
                return {"ok": True, "message": "没有符合条件的可分解物品"}
            res = bridge.call("salvage", slots=slots)
            log_line(f"手动分解 {len(slots)} 件 -> {res.get('result', {}).get('status')}")
            return res
        if action == "equip":
            gear = bridge.call("gear")
            picks = gear_suggestions(gear.get("gear", []), float(rules.get("equip_min_gain", 0.0)))
            done = []
            auto = CURRENT_AUTO
            for pick in picks:
                bag = bridge.call("bag").get("items") or []
                slot = next((int(x["slot"]) for x in bag
                             if str(x.get("id")) == str(pick.get("id"))), None)
                if slot is None:
                    done.append({"kind": pick["kind"], "ok": False, "error": "新装备不在背包"})
                    continue
                if auto is not None:
                    ok, err = auto._equip_with_intent(
                        bridge, slot, str(pick["kind"]), str(pick.get("id")),
                        str(pick.get("equipped_id") or ""))
                    if not ok:
                        err = err or "未生效"
                else:
                    ok, err = False, "自动化尚未启动"
                done.append({"kind": pick["kind"], "ok": ok, "error": None if ok else err})
                if ok:
                    log_line(f"手动换装 {pick['kind']} -> {pick['id']} (+{pick['gain']:.0f})")
            return {"ok": True, "equipped": done}
        if action == "set_stage":
            stage = int(req.get("stage", 0))
            res = bridge.call("set_stage", stage=stage)
            if res.get("ok"):
                log_line(f"切到关卡 {stage}")
            return res
        if action == "claim_achievements":
            auto = CURRENT_AUTO
            if auto is None:
                return {"ok": False, "error": "自动化尚未启动"}
            auto.tick_achievements(bridge, rules, force=True, manual=True)
            return {"ok": True, "achievements": STATE.get("achievements") or {}}
        if action == "lock_stage":
            stage = int(req.get("stage", 0))
            rules["lock_stage"] = stage
            save_rules(rules)
            STATE["rules"] = rules
            log_line(f"锁定关卡 {stage}")
            return {"ok": True}
        if action == "unlock":
            rules["lock_stage"] = 0
            save_rules(rules)
            STATE["rules"] = rules
            log_line("解除关卡锁定")
            return {"ok": True}
        if action == "enter":
            res = bridge.call("enter")
            if res.get("ok"):
                log_line("已请求进入世界")
            return res
        if action == "start_game":
            ok = launch_game()
            log_line("已请求启动游戏" if ok else "启动游戏失败")
            return {"ok": ok}
        if action == "toggle":
            STATE["automation"] = not STATE.get("automation", True)
            log_line("自动化 " + ("开启" if STATE["automation"] else "暂停"))
            return {"ok": True, "automation": STATE["automation"]}
    finally:
        bridge.close()
    return {"ok": False, "error": "unknown action"}


# ------------------------------------------------------------- subcommands

def find_pack_tool() -> Path | None:
    """Locate the pck patcher that sits next to the launcher."""
    candidates = [TOOLS_DIR / "MLIPackTool.exe", TOOLS_DIR / "tools" / "mli_assistant" / "dist" / "MLIPackTool.exe"]
    for c in candidates:
        if c.exists():
            return c
    return None


def bridge_installed() -> bool:
    """True when the shipped pck carries our autoload and the exe lets it run.

    新版本游戏（build 27679247 起）的 pck 目录/文件都加密了，文件表里看不到
    明文标记；交给 mli_pck_patch 解析目录判断（需要时从游戏 exe 取密钥）。
    新版 exe 还会校验 pck 的 SHA-256，需要同时确认 exe 的校验分支已绕过
    （Steam 校验/更新把 exe 还原成官方版时这里会变回 False 并触发重新注入）。
    """
    try:
        import mli_pck_patch as _pck
        if not _pck.pck_has_bridge(str(pck_path())):
            return False
        if not _pck.pck_bridge_current(str(pck_path())):
            return False
        return _pck.exe_patched(str(game_dir() / GAME_EXE))
    except BaseException:
        pass
    # 旧版明文 pck 兜底：开头 8MB 里直接找 marker
    markers = (b"live_sync_bridge.gd", b"autoload/LiveSyncBridge")
    try:
        with open(pck_path(), "rb") as handle:
            head = handle.read(8 * 1024 * 1024)
            return any(m in head for m in markers)
    except OSError:
        return False


def ensure_bridge() -> bool:
    """Inject the bridge if the current pack does not have it yet."""
    if bridge_installed():
        return True
    if game_running():
        log_line("游戏正在运行且资源包未注入（常见于游戏刚更新）")
        log_line("稍后会自动关闭游戏、重新注入 bridge 并重启，无需手动处理")
        return False
    log_line("检测到游戏资源包未注入，正在安装 bridge…")
    tool = find_pack_tool()
    if tool is not None:
        result = _run_hidden([str(tool)], capture_output=True, text=True)
    elif not getattr(sys, "frozen", False):
        result = _run_hidden([sys.executable, str(PATCH_SCRIPT)], capture_output=True, text=True)
    else:
        log_line("找不到 MLIPackTool.exe，无法自动注入")
        return False
    ok = bridge_installed()
    log_line("bridge 注入 " + ("成功" if ok else "失败"))
    if not ok and getattr(result, "returncode", 0) != 0:
        lines = (result.stdout or result.stderr or "").strip().splitlines()
        if lines:
            log_line("注入工具输出：" + lines[-1])
    return ok


def cmd_museum(args: argparse.Namespace) -> int:
    rules = load_rules()
    bridge = open_bridge(rules)
    try:
        scan = bridge.call("museum_scan")
        if not scan.get("ok"):
            print("bridge:", scan.get("error"))
            return 1
        feasible = scan.get("feasible") or []
        print(f"博物馆展品总数 {scan.get('total')}，已点亮 {scan.get('done')}"
              f"，还差强化等级的有 {scan.get('blocked_by_upgrade')} 个")
        if not feasible:
            print("当前没有能直接点亮的展品（材料/等级/强化不满足）")
        for item in feasible:
            print(f"  {item.get('id')}  {item.get('tier'):<10} {item.get('name'):<24} 需要 {item.get('items')}")
        if feasible and args.light:
            print("  注意：当前游戏版本的服务端捐赠未落地（物品会被服务器回滚），此处仅本地试算。")
            res = bridge.call("museum_light", all=True)
            for row in res.get("lit", []):
                print(f"  已点亮 {row.get('order')}，消耗 {row.get('items')}")
            for row in res.get("errors", []):
                print(f"  失败 {row.get('order')}: {row.get('error')}")
        if args.upgrade:
            max_gold = args.max_gold if args.max_gold is not None else float(rules["museum_upgrade_max_gold"])
            max_stones = args.max_stones if args.max_stones is not None else float(rules["museum_upgrade_max_stones"])
            max_items = args.max_items if args.max_items is not None else int(rules["museum_upgrade_max_items"])
            res = bridge.call("museum_upgrade", max_gold=max_gold, max_stones=max_stones,
                              max_items=max_items, dry_run=args.dry_run)
            if not res.get("ok"):
                print("bridge:", res.get("error"))
                return 1
            if not res.get("done"):
                print("  当前没有预算内可强化的展品")
            for row in res.get("done", []):
                print(f"  {'[干跑] ' if args.dry_run else ''}强化 {row.get('order')} {row.get('name')} "
                      f"（{row.get('items')} 件）-> {int(row.get('gold', 0))} 金 / {int(row.get('stones', 0))} 石")
            print(f"  合计消耗 {int(res.get('spent_gold', 0))} 金币 / {int(res.get('spent_stones', 0))} 石头")
    finally:
        bridge.close()
    return 0


def start_panel(port: int) -> tuple[ThreadingHTTPServer, int]:
    """Bind the panel, walking forward if the port is taken.

    Two assistants, or a leftover process, would otherwise make the panel
    silently missing while everything else keeps working.
    """
    last: OSError | None = None
    for candidate in range(port, port + 10):
        try:
            return ThreadingHTTPServer(("127.0.0.1", candidate), PanelHandler), candidate
        except OSError as exc:
            last = exc
            continue
    raise SystemExit(f"端口 {port}-{port + 9} 都被占用了，面板起不来：{last}")


def cmd_launcher(args: argparse.Namespace) -> int:
    """Double-click entry point: install, launch the game, show the panel."""
    log_line("=== Mini Legends Idle 挂机助手 启动器 ===")
    ensure_bridge()
    if not game_running():
        clear_crash_reports()      # 上次异常退出留下的报告，否则登录必弹窗
        log_line("正在通过 Steam 启动游戏…")
        launch_game()
    rules = load_rules()
    STATE["rules"] = rules
    port = int(args.panel_port)
    server, port = start_panel(port)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{port}/"
    log_line(f"面板地址：{url}")
    start_update_check_async()

    stop = threading.Event()
    global CURRENT_AUTO, _MAIN_WINDOW
    auto = Automation(rules)
    CURRENT_AUTO = auto
    interval = float(rules.get("interval_seconds", 5))
    threading.Thread(target=automation_loop, args=(auto, stop, interval), daemon=True).start()

    opened = False
    try:
        import webview  # type: ignore
        _MAIN_WINDOW = webview.create_window("Mini Legends Idle 挂机助手", url, width=1360, height=900,
                                             min_size=(960, 640), text_select=True)
        webview.start()
        opened = True
    except Exception as exc:
        log_line(f"内嵌窗口不可用（{exc}），改用浏览器打开")
    if not opened:
        try:
            webbrowser.open(url)
        except Exception:
            pass
        try:
            while not stop.is_set():
                time.sleep(0.5)
        except KeyboardInterrupt:
            pass
    stop.set()
    server.shutdown()
    log_line("已退出")
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    rules = load_rules()
    bridge = open_bridge(rules)
    try:
        data = bridge.call("status")
        if not data.get("ok"):
            print("bridge:", data.get("error"))
            return 1
        print(format_status(data))
    finally:
        bridge.close()
    return 0


def cmd_bag(args: argparse.Namespace) -> int:
    rules = load_rules()
    bridge = open_bridge(rules)
    try:
        data = bridge.call("bag")
        items = data.get("items", [])
        if not items:
            print("背包是空的")
            return 0
        print(f"{'槽位':>4}  {'稀有度':<10} {'部位':<10} {'等级':>4}  名称")
        for item in items:
            flags = []
            if item.get("equipped"):
                flags.append("装备中")
            if item.get("locked"):
                flags.append("锁定")
            if item.get("forge_level"):
                flags.append(f"强化+{item['forge_level']}")
            mark = (" [" + ",".join(flags) + "]") if flags else ""
            print(f"{item['slot']:>4}  {item.get('rarity',''):<10} {item.get('kind',''):<10} "
                  f"{item.get('item_level',0):>4}  {item.get('name','')}{mark}")
        print(f"共 {len(items)} 件")
    finally:
        bridge.close()
    return 0


def cmd_salvage(args: argparse.Namespace) -> int:
    rules = load_rules()
    cap = args.rarity or rules["rarity_cap"]
    keep = rules.get("keep_rarity", "Epic")
    limit = args.limit if args.limit is not None else int(rules["batch_size"])
    bridge = open_bridge(rules)
    try:
        bridge.call("set", cap=cap, keep_from=keep)
        data = bridge.call("candidates")
        if not data.get("ok"):
            print("bridge:", data.get("error"))
            return 1
        slots = pick_candidates(data.get("candidates", []), cap, limit, keep)
        if not slots:
            print("没有符合条件的可分解物品")
            return 0
        print(f"准备分解槽位 {slots}（上限 {cap}，{keep} 及以上保留）")
        if args.dry_run:
            return 0
        result = bridge.call("salvage", slots=slots)
        if not result.get("ok"):
            print("分解失败:", result.get("error"))
            return 1
        print("结果:", json.dumps(result.get("result", {}), ensure_ascii=False))
        print("背包:", result.get("bag_used"))
    finally:
        bridge.close()
    return 0


def cmd_gear(args: argparse.Namespace) -> int:
    rules = load_rules()
    min_gain = args.min_gain if args.min_gain is not None else float(rules["equip_min_gain"])
    bridge = open_bridge(rules)
    try:
        data = bridge.call("gear")
        if not data.get("ok"):
            print("bridge:", data.get("error"))
            return 1
        gear = data.get("gear", [])
        print(f"{'部位':<10} {'当前装备':<22} {'战力':>8}   {'建议换上':<22} {'战力':>8} {'提升':>8}")
        for row in gear:
            cand = row.get("candidate") or {}
            cand_text = f"{cand.get('id','')} ({cand.get('rarity','')})" if cand else "-"
            cand_power = f"{cand.get('power', 0):.0f}" if cand else "-"
            gain = f"{row.get('gain', 0):.0f}" if cand else "-"
            print(f"{row.get('kind',''):<10} {row.get('equipped_id',''):<22} {row.get('equipped_power',0):>8.0f}   "
                  f"{cand_text:<22} {cand_power:>8} {gain:>8}")
        picks = gear_suggestions(gear, min_gain)
        print(f"\n可自动替换 {len(picks)} 处（战力提升 ≥ {min_gain}）")
        for pick in picks:
            print(f"  {pick['kind']}: {pick['equipped_id']} ({pick['equipped_power']:.0f}) "
                  f"-> {pick['id']} ({pick['power']:.0f}, +{pick['gain']:.0f})")
        if picks and not args.dry_run:
            for pick in picks:
                res = bridge.call("equip", index=pick["index"], kind=pick["kind"])
                if res.get("ok"):
                    print(f"  已装备 {pick['kind']} <- {pick['id']}（现在是 {res.get('after')}）")
                else:
                    print(f"  装备 {pick['kind']} 失败：{res.get('error')}")
        elif picks:
            print("  （--dry-run，未实际装备）")
    finally:
        bridge.close()
    return 0


def cmd_equip_eval(args: argparse.Namespace) -> int:
    rules = load_rules()
    if getattr(args, "enemy_defense", None) is not None:
        rules = dict(rules)
        rules["equip_eval_enemy_defense"] = float(args.enemy_defense)
    bridge = open_bridge(rules)
    try:
        res = evaluate_equipment(bridge, rules)
        if not res.get("ok"):
            print("评估失败:", res.get("error"))
            return 1
        meta = res.get("meta") or {}
        base_eval = meta.get("base_eval") or {}
        base_stats = meta.get("base_stats") or {}
        if getattr(args, "json", False):
            print(json.dumps({"meta": meta, "candidates": res.get("candidates", [])},
                             ensure_ascii=False, indent=2))
            return 0
        print(f"当前等级 {meta.get('level')}  战力 {float(meta.get('power') or 0):.0f}")
        print(f"当前属性: 伤害 {float(base_stats.get('damage') or 0):.1f}  "
              f"攻速 {float(base_stats.get('attack_speed') or 0):.3f}  "
              f"暴击 {float(base_stats.get('critical_chance') or 0) * 100:.1f}%×"
              f"{float(base_stats.get('critical_damage') or 0) * 100:.1f}%  "
              f"生命 {float(base_stats.get('health') or 0):.0f}  "
              f"防御 {float(base_stats.get('defense') or 0):.0f}")
        print(f"当前预测: DPS {float(base_eval.get('dps') or 0):.0f}"
              f"（普攻 {float(base_eval.get('basic_dps') or 0):.0f} + 技能 "
              f"{float(base_eval.get('skill_dps') or 0):.0f} + 持续/额外 "
              f"{float(base_eval.get('proc_dps') or 0):.0f}）  "
              f"EHP {float(base_eval.get('ehp') or 0):.0f}")
        weights = meta.get("weights") or {}
        print(f"评分权重: DPS {float(weights.get('dps') or 0):.2f} / EHP "
              f"{float(weights.get('ehp') or 0):.2f}  参考敌人防御 "
              f"{float(meta.get('enemy_defense') or 0):.0f}")
        rows = list(res.get("candidates") or [])
        if not args.all:
            rows = [r for r in rows if r.get("ok")]
        rows = rows[:max(1, int(args.limit))]
        if not rows:
            print("没有达到门槛的可换装备" + ("" if args.all else "（加 --all 查看全部候选）"))
            return 0
        print(f"\n{'部位':<10} {'位置':<7} {'装备':<26} {'DPS':>8} {'EHP':>8} {'综合':>8} {'可换':>4}  当前 -> 候选")
        for row in rows:
            print(f"{str(row.get('slot') or ''):<10} {str(row.get('where') or ''):<7} "
                  f"{str(row.get('name') or '')[:24]:<26} "
                  f"{(float(row.get('dps_ratio') or 1) - 1) * 100:>+7.1f}% "
                  f"{(float(row.get('ehp_ratio') or 1) - 1) * 100:>+7.1f}% "
                  f"{(float(row.get('score_ratio') or 1) - 1) * 100:>+7.1f}% "
                  f"{'是' if row.get('ok') else '否':>4}  "
                  f"{str(row.get('cur_id') or '')[:22]} -> {row.get('id')}")
    finally:
        bridge.close()
    return 0


def cmd_stage(args: argparse.Namespace) -> int:
    rules = load_rules()
    bridge = open_bridge(rules)
    try:
        state = bridge.call("stage")
        if not state.get("ok"):
            print("bridge:", state.get("error"))
            return 1
        print(f"当前关卡   : {state.get('current')}")
        print(f"已通关关卡 : {state.get('highest_cleared')}")
        print(f"难度       : {state.get('difficulty')}")
        print(f"阵亡回退   : {'开' if state.get('repeat_on_defeat') else '关'}")
        if args.set_stage:
            res = bridge.call("set_stage", stage=args.set_stage)
            if not res.get("ok"):
                print("切换失败:", res.get("error"))
                return 1
            print(f"已切到关卡 {res.get('current')}")
        if args.lock is not None:
            rules["lock_stage"] = args.lock
            save_rules(rules)
            print(f"锁定关卡 = {args.lock}" + ("（0=取消锁定）" if args.lock else ""))
    finally:
        bridge.close()
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    """Unattended mode: keep the game alive, act on it, and show the panel."""
    rules = load_rules()
    STATE["rules"] = rules
    STATE["automation"] = not args.pause
    port = int(args.panel_port)
    server, port = start_panel(port)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{port}/"
    log_line(f"实时面板：{url}")
    start_update_check_async()
    if rules.get("auto_open_panel", False):
        try:
            webbrowser.open(url)
        except Exception:
            pass
    stop = threading.Event()
    global CURRENT_AUTO
    auto = Automation(rules)
    CURRENT_AUTO = auto
    interval = float(rules.get("interval_seconds", 5))
    log_line("挂机模式启动（Ctrl+C 结束）")
    try:
        automation_loop(auto, stop, interval)
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
    log_line("已退出")
    return 0


def cmd_watch(args: argparse.Namespace) -> int:
    rules = load_rules()
    STATE["rules"] = rules
    cap = args.rarity or rules["rarity_cap"]
    keep = rules.get("keep_rarity", "Epic")
    interval = args.interval or float(rules["interval_seconds"])
    trigger = args.trigger or rules["trigger"]
    rules["rarity_cap"] = cap
    rules["keep_rarity"] = keep
    rules["trigger"] = trigger
    log_line(f"watch 启动：cap={cap} keep={keep} interval={interval}s trigger={trigger}")
    stop = threading.Event()
    auto = Automation(rules)
    auto.lock_stage = int(rules.get("lock_stage", 0) or 0)
    try:
        automation_loop(auto, stop, interval)
    except KeyboardInterrupt:
        log_line("watch 已停止")
    return 0


def cmd_rules(args: argparse.Namespace) -> int:
    rules = load_rules()
    if args.set:
        for item in args.set:
            if "=" not in item:
                print("规则格式应为 key=value")
                return 1
            key, value = item.split("=", 1)
            key = key.strip()
            if key not in DEFAULT_RULES:
                print(f"未知规则项 {key}，可用：{', '.join(DEFAULT_RULES)}")
                return 1
            current = rules.get(key)
            if isinstance(current, bool):
                value = value.strip().lower() in ("1", "true", "yes", "on")
            elif isinstance(current, int):
                value = int(value)
            elif isinstance(current, float):
                value = float(value)
            rules[key] = value
        save_rules(rules)
    print(json.dumps(rules, ensure_ascii=False, indent=2))
    return 0


def cmd_install(args: argparse.Namespace) -> int:
    if game_running():
        print("游戏正在运行。请先完全退出游戏再注入，")
        print("否则游戏可能读到写了一半的资源包（也可能被 Steam 判定为文件损坏）。")
        return 1
    pck = pck_path()
    backup = pck_backup()
    if not pck.exists():
        print(f"找不到游戏资源包：{pck}")
        return 1
    if not backup.exists():
        print(f"找不到原始备份 {backup}，先复制一份再注入。")
        return 1
    if backup.stat().st_size == pck.stat().st_size:
        print("提示：当前 pck 与备份大小相同，可能已经是原版。")
    if getattr(sys, "frozen", False) and PACK_TOOL.exists():
        result = _run_hidden([str(PACK_TOOL)], capture_output=True, text=True)
    else:
        result = _run_hidden([sys.executable, str(PATCH_SCRIPT)], capture_output=True, text=True)
    print(result.stdout[-2000:])
    if result.returncode != 0:
        print(result.stderr[-2000:])
        return result.returncode
    log_line("bridge 已注入")
    return 0


def cmd_uninstall(args: argparse.Namespace) -> int:
    pck = pck_path()
    backup = pck_backup()
    exe = game_dir() / GAME_EXE
    exe_backup = game_dir() / (GAME_EXE + ".bak")
    if not backup.exists() and not exe_backup.exists():
        print(f"找不到原始备份 {backup}")
        return 1
    if getattr(sys, "frozen", False) and PACK_TOOL.exists():
        result = _run_hidden([str(PACK_TOOL), "--restore"], capture_output=True, text=True)
        print(result.stdout[-2000:])
        if result.returncode != 0:
            print(result.stderr[-2000:])
            return result.returncode
    else:
        import shutil
        if game_running():
            print("游戏还在运行，先关掉游戏再还原。")
            return 1
        if backup.exists():
            shutil.copy2(backup, pck)
            print(f"已复制官方备份回 {pck}")
        if exe_backup.exists():
            shutil.copy2(exe_backup, exe)
            print(f"已复制官方备份回 {exe}")
    try:
        same = (not backup.exists()) or (
            pck.stat().st_size == backup.stat().st_size and
            pck.read_bytes() == backup.read_bytes())
        exe_same = (not exe_backup.exists()) or (
            exe.stat().st_size == exe_backup.stat().st_size and
            exe.read_bytes() == exe_backup.read_bytes())
    except OSError:
        same = False
        exe_same = False
    if not same or not exe_same:
        print("还原未完成：当前文件与官方备份不一致（游戏是否还在运行？）")
        return 1
    log_line("已还原官方 pck 与 exe")
    return 0


def cmd_enter(args: argparse.Namespace) -> int:
    rules = load_rules()
    bridge = open_bridge(rules)
    try:
        data = bridge.call("enter")
        if not data.get("ok"):
            print("进入世界失败:", data.get("error"))
            return 1
        print("已触发进入世界:", data)
    finally:
        bridge.close()
    return 0


def cmd_clean_crash(args: argparse.Namespace) -> int:
    n = clear_crash_reports()
    print(f"已清理 {n} 份待上报的诊断报告（游戏内弹窗的来源）")
    return 0


VERIFIED_GAME_VERSION = "1.1.0"
PROBE_COMMANDS = ("status", "bag", "gear", "stage", "boss_route", "trade", "museum_scan")


def game_version_info() -> tuple[str, str]:
    """Read the game version from what the game itself writes (no injection needed)."""
    logs = game_logs_dir()
    try:
        text = (logs / "last-session.json").read_text(encoding="utf-8", errors="ignore")
    except OSError:
        text = ""
    match = re.search(r'"version"\s*:\s*"([0-9][0-9.]*)"', text)
    if match:
        return match.group(1), "last-session.json"
    try:
        tail = (logs / "last-events.log").read_text(encoding="utf-8", errors="ignore")[-4000:]
    except OSError:
        tail = ""
    match = re.search(r"session_start\s+([0-9][0-9.]*)", tail)
    if match:
        return match.group(1), "last-events.log"
    return "", ""


def cmd_doctor(args: argparse.Namespace) -> int:
    """Answer one question: will this work on this machine?"""
    failed = False

    def row(label: str, value: str, level: str = "OK", hint: str = "") -> None:
        nonlocal failed
        if level == "FAIL":
            failed = True
        mark = {"OK": "OK", "WARN": "注意", "FAIL": "失败"}[level]
        print(f"  {label:<12} {value}")
        print(f"  {'':<12} [{mark}]" + (f"  {hint}" if hint else ""))

    print("== 环境自检 ==")
    print()

    try:
        gd = game_dir()
        row("游戏目录", str(gd))
    except SystemExit as exc:
        first = str(exc).splitlines()[0]
        row("游戏目录", "找不到", "FAIL", first)
        print()
        print("结论：无法运行。先用 --game-dir 指定游戏安装目录。")
        return 1

    row("游戏进程", "运行中" if game_running() else "未运行",
        "WARN" if game_running() else "OK",
        "注入前需要先退出游戏" if game_running() else "")

    pck = pck_path()
    backup = pck_backup()
    if not pck.is_file():
        row("资源包", f"缺失 {pck.name}", "FAIL", "Steam 里验证游戏文件完整性")
    elif backup.is_file() and pck.stat().st_size != backup.stat().st_size:
        row("资源包", "已注入 bridge")
    elif bridge_installed():
        row("资源包", "已注入 bridge")
    else:
        row("资源包", "原版（未注入）", "WARN", "运行 install 注入")
    row("官方备份", f"存在 ({backup.stat().st_size // 1048576} MB)" if backup.is_file()
        else "缺失", "OK" if backup.is_file() else "WARN",
        "" if backup.is_file() else "首次 install 会自动创建")

    version, source = game_version_info()
    if not version:
        row("游戏版本", "读不到", "WARN", "游戏至少启动过一次才有记录")
    elif version == VERIFIED_GAME_VERSION:
        row("游戏版本", f"{version}（读自 {source}）")
    else:
        row("游戏版本", f"{version}（读自 {source}），已验证的是 {VERIFIED_GAME_VERSION}",
            "WARN", "游戏更新可能改动了 UI 路径或内部方法，部分功能可能失效")

    rules = load_rules()
    try:
        bridge = open_bridge(rules)
    except BridgeError as exc:
        row("bridge", "连不上", "FAIL", str(exc))
    else:
        try:
            status = bridge.call("status")
            loaded = bool(status.get("loaded"))
            row("bridge", "已连接，" + ("角色已加载" if loaded else "角色未加载"),
                "OK" if loaded else "WARN",
                "" if loaded else "先进游戏角色再跑一次")
            broken = []
            for cmd in PROBE_COMMANDS:
                try:
                    res = bridge.call(cmd)
                except BridgeError:
                    broken.append(cmd)
                    continue
                if not res.get("ok"):
                    broken.append(cmd)
            row("接口探测", f"{len(PROBE_COMMANDS) - len(broken)}/{len(PROBE_COMMANDS)} 可用",
                "OK" if not broken else "WARN",
                ("不可用: " + ", ".join(broken)) if broken else "")
        finally:
            bridge.close()

    root = data_root()
    try:
        root.mkdir(parents=True, exist_ok=True)
        probe = root / ".write-test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        row("配置目录", str(root))
    except OSError as exc:
        row("配置目录", str(root), "FAIL", f"不可写: {exc}")

    print()
    if failed:
        print("结论：有阻塞项，按上面的提示处理后重跑 doctor。")
        return 1
    print("结论：可以运行。")
    return 0


def cmd_sell_common(args: argparse.Namespace) -> int:
    """把普通装备卖给商店换金币：背包里的随时能卖，仓库里的要先回城取出。"""
    rules = load_rules()
    rarity = args.rarity or str(rules.get("sell_rarity", "Common"))
    bridge = open_bridge(rules)
    paused_here = False
    try:
        if args.dry_run:
            bags = bag_sell_targets(bridge, rarity)
            stores = storage_sell_targets(bridge, rarity)
            print(f"可卖的 {rarity} 及以下装备：背包 {len(bags)} 件，仓库 {len(stores)} 件")
            for it in bags[:40]:
                print(f"  [背包 {int(it['slot']):2d}] {it.get('name_cn') or it.get('name')}"
                      f"（{it.get('rarity_cn') or it.get('rarity')}）")
            if len(bags) > 40:
                print(f"  …… 背包还有 {len(bags) - 40} 件")
            for it in stores[:40]:
                print(f"  [仓库 {int(it['slot']):3d}] {it.get('name_cn') or it.get('name')}"
                      f"（{it.get('rarity_cn') or it.get('rarity')}）")
            if len(stores) > 40:
                print(f"  …… 仓库还有 {len(stores) - 40} 件")
            return 0

        town = bridge.call("call", method="constellation_in_town").get("result") is True
        if not town:
            # 仓库物品只有回城才取得出；顺手暂停自动化，避免它立刻又开局
            try:
                bridge.call("control", paused=True)
                paused_here = True
            except BridgeError:
                pass
            bridge.call("home")
            for _ in range(20):
                time.sleep(1.0)
                town = bridge.call("call", method="constellation_in_town").get("result") is True
                if town:
                    break
            if not town:
                print("没能回到城镇（可能还停在关卡结算界面）。请先手动回城再运行 sell-common。")
                return 1

        shop = find_shop_path(bridge)
        if not shop:
            print("找不到商店节点（shop_hud.gd），无法出售。")
            return 1
        sold_total = 0
        for _ in range(40):
            bags = bag_sell_targets(bridge, rarity)
            if bags:
                res = _sell_at_shop(bridge, shop, [int(x["slot"]) for x in bags[:6]])
                if not res.get("ok"):
                    print(f"出售失败：{res.get('error')}")
                    break
                done = int(res.get("selected", 0))
                sold_total += done
                print(f"  卖出背包 {done} 件{rarity}装备", flush=True)
                time.sleep(0.6)
                shop = find_shop_path(bridge) or shop
                continue
            stores = storage_sell_targets(bridge, rarity)
            if not stores:
                break
            st = bridge.call("status")
            free = int(st.get("bag_cap", 50)) - int(st.get("bag_used", 0))
            if free <= 0:
                print("背包已满，仓库里的装备取不出来了。")
                break
            moved = 0
            for it in stores[:min(free, 24)]:
                r = bridge.call("call", method="withdraw_item", args=[int(it["slot"])])
                if r.get("result") is not True:
                    print(f"  取不出来：{it.get('name_cn') or it.get('name')}"
                          f"（{r.get('error') or '被拒绝'}）")
                    break
                if not _wait_in_bag(bridge, str(it.get("id"))):
                    print("  !! 取出后没有进背包，立即停止，避免继续丢物品。")
                    return 1
                moved += 1
                time.sleep(1.0)       # 放慢点，连续快速取仓库物品曾让游戏崩过
            if not moved:
                break
            print(f"  从仓库存出 {moved} 件", flush=True)
        print(f"共卖出 {sold_total} 件{rarity}装备。"
              "金币按游戏结算规则在下次开始关卡时到账。")
        return 0
    finally:
        if paused_here and getattr(args, "resume", False):
            try:
                bridge.call("control", paused=False)
            except BridgeError:
                pass
        bridge.close()


def _bench_go_town(bridge: Bridge, timeout: float = 12.0) -> bool:
    try:
        bridge.call("home")
    except BridgeError:
        return False
    end = time.time() + timeout
    while time.time() < end:
        time.sleep(0.6)
        try:
            if bridge.call("call", method="constellation_in_town").get("result") is True:
                time.sleep(1.0)
                return True
        except BridgeError:
            pass
    return False


def _bench_hero_xp(bridge: Bridge) -> tuple[int, int]:
    lvl = int(bridge.call("node", path="/root/HeroState", prop="level").get("value") or 1)
    exp = int(bridge.call("node", path="/root/HeroState", prop="experience").get("value") or 0)
    return lvl, exp


def _bench_one_stage(bridge: Bridge, stage: int, seconds: float) -> dict[str, Any]:
    ok = False
    for _ in range(2):
        try:
            bridge.call("start_stage", stage=stage)
        except BridgeError as exc:
            return {"stage": stage, "error": str(exc)}
        t0 = time.time()
        while time.time() - t0 < 14.0:
            st = bridge.call("stage")
            if int(st.get("active_level") or 0) == stage and st.get("running"):
                ok = True
                break
            time.sleep(0.6)
        if ok:
            break
        _bench_go_town(bridge)
        time.sleep(0.8)
    if not ok:
        return {"stage": stage, "error": "进不去（首领关/条件不足）"}
    time.sleep(2.0)
    lvl0, exp0 = _bench_hero_xp(bridge)
    defeats0 = int(bridge.call("stage").get("defeats") or 0)
    t_start = time.time()
    deaths = 0
    while True:
        left = seconds - (time.time() - t_start)
        if left <= 0:
            break
        time.sleep(min(2.0, left))
        st = bridge.call("stage")
        deaths = int(st.get("defeats") or 0) - defeats0
        if deaths > 0:
            break
    elapsed = max(0.5, time.time() - t_start)
    lvl1, exp1 = _bench_hero_xp(bridge)
    if lvl1 == lvl0:
        xp = exp1 - exp0
    else:
        need = int(bridge.call("call", method="required_experience_for_level",
                               args=[lvl0, hero_ascension(bridge)]).get("result") or 0)
        xp = max(0, need - exp0) + exp1
    journal = bridge.call("node", path="/root/HeroState",
                          prop="stage_experience_journal").get("value") or {}
    kills = sum(int(r.get("count") or 0) for r in (journal.get("rows") or []))
    _bench_go_town(bridge)
    return {"stage": stage, "elapsed": elapsed, "xp": xp,
            "xp_per_hour": xp / elapsed * 3600.0,
            "kills": kills, "deaths": deaths, "level": lvl0, "exp": exp0}


def cmd_xp_bench(args: argparse.Namespace) -> int:
    """实测各关卡的每小时经验，找出当前等级/战力下最适合刷经验的关卡。"""
    import urllib.request
    rules = load_rules()
    bridge = open_bridge(rules)
    prev_paused = True
    try:
        ctl = bridge.call("control")
        prev_paused = bool(ctl.get("paused"))
        stg = bridge.call("stage")
        highest = int(stg.get("highest_cleared") or 0)
        difficulty = int(stg.get("difficulty") or 0)
        status = bridge.call("status")
        level = int(status.get("level") or 1)
        asc = hero_ascension(bridge)
        lvl, exp = _bench_hero_xp(bridge)
        level = lvl
        need = int(bridge.call("call", method="required_experience_for_level",
                               args=[level, asc]).get("result") or 0) - exp

        access_max = max_accessible_stage(bridge, highest)
        if args.stages:
            stages: list[int] = []
            for tok in re.split(r"[\s,]+", str(args.stages).strip()):
                if tok.isdigit() and int(tok) not in stages:
                    stages.append(int(tok))
        else:
            stages = []

            def add_stage(s: int) -> None:
                if s < 1:
                    return
                s = min(s, 107)
                if s not in stages:
                    stages.append(s)

            # 顶部候选（靠近最高已通关）+ 中低段保底：高关打不过/会死时仍能测出结果
            for off in (0, 3, 7, 11):
                add_stage(highest - off)
            for s in (highest // 2, 10, 5, 1):
                add_stage(s)
            cur = int(rules.get("xp_farm_stage") or 0)
            if 0 < cur <= highest:
                add_stage(cur)       # 保留当前经验关参与实测，避免测不到它而误换
        seconds = max(5.0, float(args.seconds))
        print(f"角色 {level} 级，最高通关 {highest} 关；每个候选采样 {seconds:.0f} 秒。")
        if need > 0:
            print(f"升到 {level + 1} 级还差 {need} 经验。")
        bridge.call("control", paused=True)
        time.sleep(0.8)

        results: list[dict[str, Any]] = []
        for stage in stages:
            if highest > 0 and stage > highest:
                print(f"  关卡 {stage}: 还没通关，跳过")
                continue
            try:
                caption = str(bridge.call("call", method="boss_stage_caption",
                                          args=[stage]).get("result") or "")
            except BridgeError:
                caption = ""
            if caption:
                print(f"  关卡 {stage}: 首领关（{caption.split(' · ')[0]}），跳过", flush=True)
                continue
            _bench_go_town(bridge)
            row = _bench_one_stage(bridge, stage, seconds)
            if "error" in row:
                print(f"  关卡 {stage}: {row['error']}", flush=True)
                continue
            results.append(row)
            print(f"  关卡 {stage}: {row['xp']} 经验 / {row['elapsed']:.0f} 秒 "
                  f"= {row['xp_per_hour']:.0f} 经验/小时"
                  f"（击杀 {row['kills']}，阵亡 {row['deaths']}）", flush=True)

        results = [r for r in results if r.get("deaths", 1) == 0 and r.get("xp", 0) > 0]
        results.sort(key=lambda r: r["xp_per_hour"], reverse=True)
        print()
        if not results:
            print("没有测到有效数据。")
            return 1
        print("排名  关卡   经验/小时   击杀   状态")
        for i, r in enumerate(results, 1):
            print(f"  {i:>2}  {r['stage']:>4}  {r['xp_per_hour']:>10.0f}  {r['kills']:>5}   安全")
        best = int(results[0]["stage"])
        if need > 0:
            for r in results[:3]:
                print(f"  关卡 {r['stage']} 升到 {level + 1} 级预计需要 "
                      f"{need / r['xp_per_hour']:.2f} 小时")
        print(f"\n最适合刷经验的关卡：{best}")
        try:
            final_status = bridge.call("status")
            meta = {
                "at": time.time(),
                "level": int(final_status.get("level") or level),
                "power": float(final_status.get("power") or 0.0),
                "ascension": asc,
                "difficulty": difficulty,
                "best_stage": best,
                "results": [{"stage": r["stage"], "xp_per_hour": round(r["xp_per_hour"]),
                             "kills": r["kills"]} for r in results],
            }
            xp_bench_meta_file().parent.mkdir(parents=True, exist_ok=True)
            xp_bench_meta_file().write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
        except (OSError, BridgeError):
            pass

        if args.apply:
            applied = False
            try:
                payload = json.dumps({"action": "save",
                                      "rules": {"xp_farm_stage": best}}).encode("utf-8")
                req = urllib.request.Request("http://127.0.0.1:8767/api/rules", data=payload,
                                             headers={"Content-Type": "application/json"})
                urllib.request.urlopen(req, timeout=5).read()
                applied = True
            except Exception:
                pass
            if not applied:
                rules["xp_farm_stage"] = best
                save_rules(rules)
            print(f"已把冷却期挂机关设为 {best}（xp_farm_stage={best}）；"
                  "仍会按周期去试推下一关，其它时间刷这关经验。")
        return 0
    finally:
        try:
            if not prev_paused and not getattr(args, "no_resume", False):
                bridge.call("control", paused=False)
        except BridgeError:
            pass
        bridge.close()


def _bench_gold_earn(bridge: Bridge) -> dict[str, float]:
    """读取当前所有 earn_gold 公会契约进度，作为“战利品金币”的参照量。"""
    out: dict[str, float] = {}
    try:
        gp = bridge.call("node", path="/root/HeroState", prop="guild_progress").get("value") or {}
        for e in gp.get("active") or []:
            if not isinstance(e, dict):
                continue
            m = bridge_service(bridge, "res://hero/guild_catalog.gd", "resolved", [e], False)
            if isinstance(m, dict) and str(m.get("type") or "") == "earn_gold":
                out[str(e.get("uid") or "")] = float(e.get("progress") or 0.0)
    except BridgeError:
        pass
    return out


def _bench_combat_defeated(bridge: Bridge) -> int:
    try:
        hits = bridge.call("tree", pattern="", depth=8).get("hits") or []
        for h in hits:
            if "combat_director" in str(h.get("script") or ""):
                return int(bridge.call("node", path=h.get("path"), prop="defeated").get("value") or 0)
    except BridgeError:
        pass
    return 0


def cmd_gold_bench(args: argparse.Namespace) -> int:
    """实测各关卡的金币每小时收益，找出最适合挂机刷金币的关卡。

    游戏进入关卡时就会把本局的金币/掉落收据预生成在
    TimedStageEconomy.run.gold_validation.receipts 里，所以不需要等几分钟通关：
    进入关卡读取本局预计金币，再采样几秒击杀速度，就能估算金币/小时。
    """
    import urllib.request
    rules = load_rules()
    bridge = open_bridge(rules)
    prev_paused = True
    try:
        ctl = bridge.call("control")
        prev_paused = bool(ctl.get("paused"))
        stg = bridge.call("stage")
        highest = int(stg.get("highest_cleared") or 0)
        difficulty = int(stg.get("difficulty") or 0)
        status = bridge.call("status")
        level = int(status.get("level") or 1)
        power = float(status.get("power") or 0.0)
        if args.stages:
            stages: list[int] = []
            for tok in re.split(r"[\s,]+", str(args.stages).strip()):
                if tok.isdigit() and int(tok) not in stages:
                    stages.append(int(tok))
        else:
            stages = []

            def add_stage(s: int) -> None:
                if 1 <= s <= highest and s not in stages:
                    stages.append(s)

            for off in (0, 3, 7, 12, 17):
                add_stage(highest - off)
            for s in (highest // 2, 5, 3, 1):
                add_stage(s)
            xp_stage = int(rules.get("xp_farm_stage") or 0)
            if 0 < xp_stage <= highest:
                add_stage(xp_stage)
        seconds = max(5.0, float(args.seconds))
        print(f"金币效率实测：角色 {level} 级，最高通关 {highest} 关；"
              f"每关进关后采样 {seconds:.0f} 秒击杀速度，用本局预生成金币收据估算金币/小时。", flush=True)
        bridge.call("control", paused=True)
        time.sleep(0.8)
        results: list[dict[str, Any]] = []
        for stage in stages:
            if stage > highest and highest > 0:
                print(f"  关卡 {stage}: 还没通关，跳过")
                continue
            try:
                can = bool(bridge.call("call", method="can_enter_stage",
                                       args=[stage]).get("result"))
            except BridgeError:
                can = False
            if not can:
                print(f"  关卡 {stage}: 当前进不去，跳过", flush=True)
                continue
            try:
                caption = str(bridge.call("call", method="boss_stage_caption",
                                          args=[stage]).get("result") or "")
            except BridgeError:
                caption = ""
            if caption:
                print(f"  关卡 {stage}: 首领关，跳过", flush=True)
                continue
            _bench_go_town(bridge)
            ok = False
            for _ in range(2):
                try:
                    bridge.call("start_stage", stage=stage)
                except BridgeError as exc:
                    print(f"  关卡 {stage}: 出错 {exc}")
                    ok = False
                    break
                t_enter = time.time()
                while time.time() - t_enter < 18.0:
                    st = bridge.call("stage")
                    if int(st.get("active_level") or 0) == stage and st.get("running"):
                        ok = True
                        break
                    time.sleep(0.6)
                if ok:
                    break
                _bench_go_town(bridge)
                time.sleep(0.8)
            if not ok:
                print(f"  关卡 {stage}: 进不去，跳过")
                continue
            time.sleep(1.0)
            run = bridge.call("node", path="/root/TimedStageEconomy", prop="run").get("value") or {}
            try:
                if int(float(run.get("stage") or 0)) != stage:
                    time.sleep(1.0)
                    run = bridge.call("node", path="/root/TimedStageEconomy",
                                      prop="run").get("value") or {}
            except (TypeError, ValueError):
                pass
            recs = ((run.get("gold_validation") or {}).get("receipts") or [])
            gold_sum = sum(float(x.get("gold") or 0.0) + float(x.get("sale_gold") or 0.0)
                           for x in recs if isinstance(x, dict))
            enemy_count = float(run.get("base_enemy_count") or 0.0)
            time.sleep(2.0)
            d0 = _bench_combat_defeated(bridge)
            st0 = bridge.call("stage")
            deaths0 = int(st0.get("defeats") or 0)
            t0 = time.time()
            while time.time() - t0 < seconds:
                time.sleep(min(1.0, seconds - (time.time() - t0)) if seconds > 0 else 1.0)
                if time.time() - t0 >= seconds:
                    break
            dt = max(1.0, time.time() - t0)
            d1 = _bench_combat_defeated(bridge)
            st1 = bridge.call("stage")
            deaths_delta = int(st1.get("defeats") or 0) - deaths0
            kills = max(0, d1 - d0)
            kill_rate = kills / dt if dt > 0 else 0.0
            clear_time = enemy_count / kill_rate if (enemy_count > 0 and kill_rate > 0) else 0.0
            gph = gold_sum / clear_time * 3600.0 if clear_time > 0 else 0.0
            row = {
                "stage": stage, "seconds": round(dt, 1),
                "kills": kills, "kill_rate": round(kill_rate, 3),
                "enemy_count": int(enemy_count),
                "gold_per_clear": round(gold_sum, 1),
                "clear_seconds_est": round(clear_time, 1),
                "gold_per_hour": round(gph, 1),
                "deaths": deaths_delta,
            }
            results.append(row)
            print(f"  关卡 {stage}: 约 {gph:.0f} 金/小时"
                  f"（本局金币 {gold_sum:.0f} / {int(enemy_count)} 怪，"
                  f"采样 {dt:.0f}s 击杀 {kills}，估算通关 {clear_time:.0f}s，阵亡 {deaths_delta}）",
                  flush=True)
            _bench_go_town(bridge)
            time.sleep(0.8)
        valid = [r for r in results
                 if r.get("deaths", 0) == 0 and r.get("kills", 0) >= 1
                 and r.get("enemy_count", 0) > 0 and r.get("gold_per_clear", 0) > 0
                 and r.get("gold_per_hour", 0) > 0]
        valid.sort(key=lambda r: r["gold_per_hour"], reverse=True)
        print()
        if not valid:
            print("没有测到有效的金币数据。")
            return 1
        print("排名  关卡   金币/小时   本局金币   怪数   估算通关")
        for i, r in enumerate(valid, 1):
            print(f"  {i:>2}  {r['stage']:>4}  {r['gold_per_hour']:>10.0f}  "
                  f"{r['gold_per_clear']:>8.0f}  {r['enemy_count']:>4}  {r['clear_seconds_est']:>7.0f}s")
        best = int(valid[0]["stage"])
        print(f"\n最适合刷金币的关卡：{best}（约 {valid[0]['gold_per_hour']:.0f} 金/小时）")
        meta = {"at": time.time(), "level": level, "power": power,
                "ascension": hero_ascension(bridge), "difficulty": difficulty,
                "best_stage": best, "results": valid}
        try:
            gold_bench_meta_file().parent.mkdir(parents=True, exist_ok=True)
            gold_bench_meta_file().write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
        except OSError:
            pass
        if args.apply:
            payload = json.dumps({"action": "save",
                                  "rules": {"gold_farm_stage": best}}).encode("utf-8")
            try:
                req = urllib.request.Request("http://127.0.0.1:8767/api/rules", data=payload,
                                             headers={"Content-Type": "application/json"})
                urllib.request.urlopen(req, timeout=5).read()
            except Exception:
                pass
            print(f"已把刷金币优先挂机关设为 {best}（gold_farm_stage={best}）。")
        return 0
    finally:
        try:
            if not prev_paused and not getattr(args, "no_resume", False):
                bridge.call("control", paused=False)
        except BridgeError:
            pass
        bridge.close()

def cmd_guild_claim(args: argparse.Namespace) -> int:
    """立即检查并领取已完成的公会契约；遇到 Guild Seal 自动解出并提交。"""
    rules = load_rules()
    bridge = open_bridge(rules)
    try:
        for _ in range(8):
            v = bridge_service(bridge, "res://hero/guild_service.gd", "verification")
            if isinstance(v, dict) and v.get("kind") == "seal" and v.get("slides"):
                ans, margin = guild_solve_seal(v)
                if ans is None:
                    print("公会封印验证线索无法识别。")
                    return 1
                names = [GUILD_SYMBOLS[i] if 0 <= i < len(GUILD_SYMBOLS) else str(i)
                         for i in ans]
                print(f"公会封印验证：答案 {ans}（{'/'.join(names)}），置信差 {margin:.2f}")
                if margin < 0.04:
                    print("识别把握不足，未提交（避免浪费尝试次数）。")
                    return 1
                if args.dry_run:
                    return 0
                bridge_service(bridge, "res://hero/guild_service.gd", "verify",
                               [str(v.get("id") or ""), ans])
                time.sleep(2.0)
                left = bridge_service(bridge, "res://hero/guild_service.gd", "verification")
                if isinstance(left, dict) and left.get("id"):
                    print(f"验证未通过（失败 {int(left.get('failed_attempts') or 0)}/3）。")
                else:
                    print("验证通过。")
                continue
            try:
                gp = bridge.call("node", path="/root/HeroState", prop="guild_progress").get("value") or {}
            except BridgeError:
                break
            target_entry = None
            for entry in gp.get("active") or []:
                if not isinstance(entry, dict):
                    continue
                uid = str(entry.get("uid") or "")
                mid = str(entry.get("id") or "")
                if not uid or not mid:
                    continue
                mission = bridge_service(bridge, "res://hero/guild_catalog.gd", "mission",
                                         [mid], False)
                if not isinstance(mission, dict):
                    continue
                target = float(mission.get("target") or 0)
                progress = float(entry.get("progress") or 0)
                if target > 0 and progress >= target:
                    target_entry = (uid, mid, progress, target)
                    break
            if target_entry is None:
                print("没有可领取的已完成公会契约。")
                break
            uid, mid, progress, target = target_entry
            print(f"契约 {mid} 已完成 {progress:.0f}/{target:.0f}")
            if args.dry_run:
                break
            bridge_service(bridge, "res://hero/guild_service.gd", "claim", [uid])
            print("已请求领取。")
            time.sleep(3.5)       # 服务器响应可能要 2~4 秒
        return 0
    finally:
        bridge.close()


def cmd_storage_clean(args: argparse.Namespace) -> int:
    """腾仓库：把低稀有度装备取出来分解。

    关键点：withdraw_item() 只有在城镇里才把物品放进背包，在关卡里调用会
    直接把物品从仓库移除且不落地（实测丢过一件）。所以这里每条都验证
    「取出来的物品确实出现在背包里」，没有就立刻停手。
    """
    rules = load_rules()
    bridge = open_bridge(rules)
    paused_here = False
    try:
        cap_rank = RARITY_ORDER.get(args.rarity, 0)

        def candidates() -> list[tuple[int, str, str, str]]:
            props = bridge.call("props").get("props", {})
            store = props.get("storage", [])
            inst = props.get("item_instances", {})
            out: list[tuple[int, str, str, str]] = []
            for i, iid in enumerate(store):
                d = inst.get(iid, {})
                if d.get("slot") in ("", "material"):
                    continue
                if int(RARITY_ORDER.get(d.get("rarity"), 9)) > cap_rank:
                    continue
                if d.get("dismantle_locked"):
                    continue
                out.append((i, iid, str(d.get("name", iid)), str(d.get("rarity", ""))))
            return out

        if args.dry_run:
            found = candidates()
            print(f"仓库里有 {len(found)} 件 {args.rarity} 及以下的装备可以清")
            for _, _, name, rarity in found[:args.need]:
                print(f"  {name}（{rarity}）")
            print(f"\n本次目标：腾 {args.need} 格")
            return 0

        # 暂停自动化并回城，避免挂着关卡往下操作
        try:
            if not bridge.call("control", paused=True).get("paused"):
                pass
            paused_here = True
        except BridgeError:
            pass
        bridge.call("home")
        time.sleep(3.0)

        freed = 0
        while freed < args.need:
            found = candidates()
            if not found:
                print("仓库里没有符合条件的装备了。")
                break
            idx, iid, name, rarity = found[0]
            res = bridge.call("call", method="withdraw_item", args=[idx])
            if res.get("result") is not True:
                print(f"  取不出来：{name}（{res.get('error') or '被拒绝'}）")
                break
            time.sleep(args.delay)

            props = bridge.call("props").get("props", {})
            inv = props.get("inventory", [])
            if iid not in inv:
                print(f"  !! {name} 没有进背包，立即停止。")
                print("     说明当前不在城镇或状态异常 —— 继续搬会继续丢东西。")
                print("     先在游戏里回城，再重跑这条命令。")
                bridge.close()
                return 1
            slot = inv.index(iid)
            bridge.call("salvage", slots=[slot])
            time.sleep(args.delay)
            freed += 1
            print(f"  [{freed}/{args.need}] 取出并分解 {name}（{rarity}）")

        print()
        st = bridge.call("status")
        free = int(st.get("storage_cap", 0)) - int(st.get("storage_used", 0))
        print(f"腾出 {freed} 格，仓库现在空闲 {free} 格。")
        if free:
            print("接下来可以跑：MLIAssistant.exe stash")
        return 0
    finally:
        if paused_here and getattr(args, "resume", False):
            try:
                bridge.call("control", paused=False)
            except BridgeError:
                pass
        bridge.close()


def cmd_stash(args: argparse.Namespace) -> int:
    """Move bag materials into the storage tabs.

    deposit_item() returns false when storage is full and leaves the item
    untouched, so a failed call is harmless.  The bag re-indexes after every
    move, so the loop re-reads it instead of trusting a stale slot list.
    """
    rules = load_rules()
    bridge = open_bridge(rules)
    try:
        status = bridge.call("status")
        if not status.get("ok"):
            print("bridge:", status.get("error"))
            return 1
        free = int(status.get("storage_cap", 0)) - int(status.get("storage_used", 0))
        mats = [x for x in bridge.call("bag").get("items", [])
                if (x.get("kind") or "") == "material"]
        if not mats:
            print("背包里没有材料。")
            return 0

        print(f"背包材料 {len(mats)} 件，仓库剩余 {free} 格")
        if args.dry_run:
            for x in mats:
                print(f"  格 {x['slot']:2d}  {x.get('name_cn') or x.get('name')}")
            if free < len(mats):
                print(f"\n仓库只够放 {free} 件，还差 {len(mats) - free} 格。")
            return 0

        moved, skipped = 0, 0
        while moved < free:
            items = [x for x in bridge.call("bag").get("items", [])
                     if (x.get("kind") or "") == "material"]
            if not items:
                break
            item = items[0]
            label = item.get("name_cn") or item.get("name") or item.get("id")
            try:
                res = bridge.call("call", method="deposit_item",
                                  args=[item["slot"], int(args.page)])
            except BridgeError as exc:
                print(f"  中断：{exc}")
                break
            if res.get("result") is not True:
                skipped += 1
                print(f"  放不进去：{label}（{res.get('error') or '仓库没有空间'}）")
                break
            moved += 1
            print(f"  存入 {label}")
            time.sleep(0.8)

        print()
        print(f"共存入 {moved} 件。")
        if skipped or moved < len(mats):
            rest = len(mats) - moved
            print(f"还有 {rest} 件留在背包：仓库空间不够（剩余 {free - moved} 格）。")
            print("仓库里的装备需要先清理，或者在游戏里扩充仓库页，然后重跑这条命令。")
        return 0
    finally:
        bridge.close()


def cmd_trade(args: argparse.Namespace) -> int:
    """Show, per bag item, whether the game considers it tradeable.

    Tradeable gear is never auto-equipped or auto-dismantled by the assistant
    (it is worth selling), so this is the table that explains each decision.
    """
    rules = load_rules()
    bridge = open_bridge(rules)
    try:
        data = bridge.call("trade")
        if not data.get("ok"):
            print("bridge:", data.get("error"))
            return 1
        items = data.get("items") or []
        if not items:
            print("背包里没有物品")
            return 0
        rows = [x for x in items if x.get("kind") not in ("", "material")]
        others = [x for x in items if x.get("kind") in ("", "material")]
        print(f"玩家市场会话: {'已连接' if data.get('has_session') else '未连接'}")
        print()
        print("装备:")
        print(f"  {'格':>3s}  {'槽位':10s} {'稀有度':8s} {'可交易':6s} {'可上架':6s} 判定依据 / 名称")
        for x in rows:
            print(f"  {x['slot']:3d}  {x['kind']:10s} {x['rarity']:8s} "
                  f"{'是' if x['tradeable'] else '否':6s} "
                  f"{'是' if x['can_offer'] else '否':6s} "
                  f"{x.get('reason') or '-'} | {x['name']}")
        tradeable = [x for x in rows if x["tradeable"]]
        print()
        if tradeable:
            print(f"可交易装备 {len(tradeable)} 件（不会自动穿戴/分解）：")
            for x in tradeable:
                print(f"  - {x['name']}（{x['rarity']} {x['kind']}，格 {x['slot']}）")
        else:
            print("当前没有可交易的装备。")
        if others:
            print()
            print(f"材料等其它物品 {len(others)} 件（不参与换装，按分解规则处理）")
    finally:
        bridge.close()
    return 0


def cmd_startup(args: argparse.Namespace) -> int:
    startup = Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
    startup.mkdir(parents=True, exist_ok=True)
    link = startup / "MiniLegendsIdleAssistant.cmd"
    if args.off:
        if link.exists():
            link.unlink()
            print("已取消开机自启")
        else:
            print("本来就没有开机自启")
        return 0
    if getattr(sys, "frozen", False):
        exe = Path(sys.executable).resolve()
        body = f'@echo off\r\nstart "" "{exe}" watch\r\n'
    else:
        body = (f'@echo off\r\n"{sys.executable}" "{Path(__file__).resolve()}" watch\r\n')
    link.write_text(body, encoding="ascii", errors="ignore")
    print(f"已写入开机自启：{link}")
    return 0


# ------------------------------------------------------------------- main

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mli_assistant",
        description="Mini Legends Idle 挂机助手（分解 / 换装 / 推图 / 实时面板）",
    )
    sub = parser.add_subparsers(dest="command")

    p_run = sub.add_parser("run", help="挂机模式：守护游戏 + 自动化 + 实时面板（浏览器）")
    p_run.add_argument("--panel-port", type=int, default=8767)
    p_run.add_argument("--pause", action="store_true", help="只开面板，不执行自动化")
    p_run.set_defaults(func=cmd_run)

    p_launcher = sub.add_parser("launcher", help="桌面启动器：安装 bridge + 启动游戏 + 内嵌窗口面板")
    p_launcher.add_argument("--panel-port", type=int, default=8767)
    p_launcher.set_defaults(func=cmd_launcher)

    sub.add_parser("status", help="查看游戏内实时状态").set_defaults(func=cmd_status)
    sub.add_parser("bag", help="列出背包物品").set_defaults(func=cmd_bag)

    p_salvage = sub.add_parser("salvage", help="立即分解一批")
    p_salvage.add_argument("--rarity", choices=sorted(RARITY_ORDER, key=RARITY_ORDER.get))
    p_salvage.add_argument("--limit", type=int)
    p_salvage.add_argument("--dry-run", action="store_true", help="只列出将要分解的槽位")
    p_salvage.set_defaults(func=cmd_salvage)

    p_watch = sub.add_parser("watch", help="常驻（无面板）")
    p_watch.add_argument("--rarity", choices=sorted(RARITY_ORDER, key=RARITY_ORDER.get))
    p_watch.add_argument("--interval", type=float)
    p_watch.add_argument("--limit", type=int)
    p_watch.add_argument("--trigger", choices=["bag_full", "occupancy", "always"])
    p_watch.set_defaults(func=cmd_watch)

    p_gear = sub.add_parser("gear", help="查看装备战力与可自动替换项")
    p_gear.add_argument("--min-gain", type=float, dest="min_gain")
    p_gear.add_argument("--dry-run", action="store_true")
    p_gear.set_defaults(func=cmd_gear)

    p_eval = sub.add_parser("equip-eval", help="按角色总属性评估换装的 DPS/EHP 收益")
    p_eval.add_argument("--all", action="store_true", help="显示未达到门槛的候选")
    p_eval.add_argument("--limit", type=int, default=15)
    p_eval.add_argument("--json", action="store_true")
    p_eval.add_argument("--enemy-defense", type=float, default=None, dest="enemy_defense",
                        help="覆盖评估用的参考敌人防御")
    p_eval.set_defaults(func=cmd_equip_eval)

    p_stage = sub.add_parser("stage", help="查看/设置当前关卡与锁定")
    p_stage.add_argument("--set", type=int, dest="set_stage", help="立即切到某一关")
    p_stage.add_argument("--lock", type=int, help="锁定刷某一关（0=取消）")
    p_stage.set_defaults(func=cmd_stage)

    p_rules = sub.add_parser("rules", help="查看/修改规则")
    p_rules.add_argument("--set", action="append", metavar="KEY=VALUE")
    p_rules.set_defaults(func=cmd_rules)

    sub.add_parser("install", help="把 bridge 注入游戏 pck").set_defaults(func=cmd_install)
    sub.add_parser("uninstall", help="还原官方 pck").set_defaults(func=cmd_uninstall)
    sub.add_parser("enter", help="让游戏自己进入世界（无需鼠标）").set_defaults(func=cmd_enter)
    p_museum = sub.add_parser("museum", help="扫描并点亮博物馆展品")
    p_museum.add_argument("--light", action="store_true", help="实际捐赠点亮")
    p_museum.add_argument("--upgrade", action="store_true", help="自动强化到门槛（花钱）")
    p_museum.add_argument("--max-gold", type=float, dest="max_gold")
    p_museum.add_argument("--max-stones", type=float, dest="max_stones")
    p_museum.add_argument("--max-items", type=int, dest="max_items")
    p_museum.add_argument("--dry-run", action="store_true")
    p_museum.set_defaults(func=cmd_museum)
    p_startup = sub.add_parser("startup", help="开机自启开关")
    p_startup.add_argument("--off", action="store_true")
    p_startup.set_defaults(func=cmd_startup)

    sub.add_parser("clean-crash", help="清理游戏待显示的崩溃报告").set_defaults(func=cmd_clean_crash)
    sub.add_parser("trade", help="每件物品能否交易（游戏自己的判定）").set_defaults(func=cmd_trade)
    p_stash = sub.add_parser("stash", help="把背包里的材料存进仓库")
    p_stash.add_argument("--page", type=int, default=0, help="目标仓库页（默认 0）")
    p_stash.add_argument("--dry-run", action="store_true", help="只列出来，不搬")
    p_stash.set_defaults(func=cmd_stash)
    p_clean = sub.add_parser("storage-clean", help="腾仓库：取出低稀有度装备并分解（需在城镇）")
    p_clean.add_argument("--need", type=int, default=20, help="要腾出多少格（默认 20）")
    p_clean.add_argument("--rarity", default="Common", help="清理到这一档为止（默认 Common）")
    p_clean.add_argument("--delay", type=float, default=2.0, help="每步等待秒数（默认 2）")
    p_clean.add_argument("--dry-run", action="store_true", help="只统计，不取出")
    p_clean.add_argument("--resume", action="store_true", help="结束后恢复自动化")
    p_clean.set_defaults(func=cmd_storage_clean)

    p_sell = sub.add_parser("sell-common", help="把普通装备卖成金币（背包 + 仓库，仓库需回城）")
    p_sell.add_argument("--rarity", default="", help="卖到这一稀有度为止（默认读规则 sell_rarity，即 Common）")
    p_sell.add_argument("--dry-run", action="store_true", help="只列出，不实际卖出")
    p_sell.add_argument("--resume", action="store_true", help="结束后恢复自动化")
    p_sell.set_defaults(func=cmd_sell_common)

    p_xp = sub.add_parser("xp-bench", help="实测各关每小时经验，选出当前最划算的刷经验关")
    p_xp.add_argument("--stages", default="", help="候选关卡，逗号分隔；默认按最高通关自动挑 7 档")
    p_xp.add_argument("--seconds", type=float, default=25.0, help="每关采样秒数（默认 25）")
    p_xp.add_argument("--apply", action="store_true", help="把最优关卡设为锁定挂机关（lock_stage）")
    p_xp.add_argument("--no-resume", action="store_true", help="结束后不自动恢复自动化（由主进程决定）")
    p_xp.set_defaults(func=cmd_xp_bench)

    p_gold = sub.add_parser("gold-bench", help="实测各关金币每小时收益，选出最适合刷金币的关卡")
    p_gold.add_argument("--stages", default="", help="候选关卡，逗号分隔；默认按最高通关自动挑 6 档")
    p_gold.add_argument("--seconds", type=float, default=20.0, help="每关击杀速度采样秒数（默认 20）")
    p_gold.add_argument("--apply", action="store_true", help="把最优关卡写入 gold_farm_stage")
    p_gold.add_argument("--no-resume", action="store_true", help="结束后不自动恢复自动化（由主进程决定）")
    p_gold.set_defaults(func=cmd_gold_bench)

    p_guild = sub.add_parser("guild-claim", help="领取已完成的公会契约，自动解 Guild Seal 验证")
    p_guild.add_argument("--dry-run", action="store_true", help="只检查与解验证，不提交")
    p_guild.set_defaults(func=cmd_guild_claim)
    sub.add_parser("doctor", help="环境自检：新机器先跑这个").set_defaults(func=cmd_doctor)
    return parser


class _NullWriter:
    """无控制台（windowed）打包下代替 sys.stdout/stderr 的空写入器。"""

    def write(self, s: str) -> int:
        return len(s)

    def flush(self) -> None:
        pass

    def isatty(self) -> bool:
        return False

    def reconfigure(self, **kwargs: Any) -> None:
        pass


class _FileWriter:
    """把 print 输出追加写到指定文件（重测子进程用它保留日志）。"""

    def __init__(self, path: str):
        self._path = path

    def write(self, s: str) -> int:
        try:
            with open(self._path, "a", encoding="utf-8") as fh:
                fh.write(s)
        except OSError:
            pass
        return len(s)

    def flush(self) -> None:
        pass

    def isatty(self) -> bool:
        return False

    def reconfigure(self, **kwargs: Any) -> None:
        pass


def ensure_stdio() -> None:
    """无控制台 exe 里 sys.stdout/stderr 是 None，补一个可用的输出流。"""
    if sys.stdout is None:
        path = os.environ.get("MLI_STDOUT_LOG")
        sys.stdout = _FileWriter(path) if path else _NullWriter()
    if sys.stderr is None:
        sys.stderr = sys.stdout


def fix_console_encoding() -> None:
    """Always emit UTF-8.

    CPython's Windows console IO writes through WriteConsoleW and always
    decodes the byte stream as UTF-8, no matter what the console code page
    is.  So the text stream must be UTF-8 as well - matching the console
    code page (cp936 on Chinese Windows) produces garbage instead.
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def _extract_game_dir_arg(argv: list[str]) -> list[str]:
    """Honour --game-dir anywhere on the command line, before sub-parsers run."""
    out: list[str] = []
    i = 0
    while i < len(argv):
        item = argv[i]
        if item == "--game-dir" and i + 1 < len(argv):
            os.environ["MLI_GAME_DIR"] = argv[i + 1]
            i += 2
            continue
        if item.startswith("--game-dir="):
            os.environ["MLI_GAME_DIR"] = item.split("=", 1)[1]
            i += 1
            continue
        out.append(item)
        i += 1
    return out


# commands that actually drive the game; two of them at once cancel each
# other out (one opens a stage, the other decides nothing is running and opens
# it again, forever).  read-only commands are never blocked.
DRIVING_COMMANDS = {"run", "watch", "launcher"}

_MUTEX_HANDLE = None


def acquire_driver_lock() -> bool:
    """True when this process is the only one allowed to drive the game."""
    global _MUTEX_HANDLE
    try:
        import ctypes
        kernel32 = ctypes.windll.kernel32
    except (ImportError, AttributeError):
        return True                     # non-Windows: nothing to guard
    _MUTEX_HANDLE = kernel32.CreateMutexW(None, False, "Local\\MiniLegendsIdleDriver")
    ERROR_ALREADY_EXISTS = 183
    if kernel32.GetLastError() == ERROR_ALREADY_EXISTS:
        return False
    return True


def main() -> int:
    ensure_stdio()
    fix_console_encoding()
    parser = build_parser()
    argv = _extract_game_dir_arg(list(sys.argv[1:]))
    # double-click (no arguments) -> desktop launcher
    if not argv:
        args = parser.parse_args(["launcher"])
    else:
        args = parser.parse_args(argv)

    command = getattr(args, "command", None) or "launcher"
    if command in DRIVING_COMMANDS and not acquire_driver_lock():
        print("已经有一个助手在驱动游戏了（同一时间只能有一个）。")
        print("多开会让两个实例互相打断：一个开打，另一个以为没在打又重开，")
        print("结果角色一直重开、永远打不完。")
        print()
        print("要换一个实例：先关掉原来的窗口（或结束它的进程）再启动。")
        print("只是想看状态的话，用只读命令：MLIAssistant.exe status")
        # 已经有一个助手在跑（通常已经打开了原生窗口）：把它的窗口提到前台；
        # 没找到窗口（例如后台 run 模式）就静默退出，不弹浏览器
        try:
            import ctypes
            hwnd = ctypes.windll.user32.FindWindowW(None, "Mini Legends Idle 挂机助手")
            if hwnd:
                ctypes.windll.user32.ShowWindow(hwnd, 9)        # SW_RESTORE
                ctypes.windll.user32.SetForegroundWindow(hwnd)
        except Exception:
            pass
        return 1

    try:
        return int(args.func(args))
    except BridgeError as exc:
        print(f"错误：{exc}")
        return 2
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
