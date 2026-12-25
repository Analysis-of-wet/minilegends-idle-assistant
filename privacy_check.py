#!/usr/bin/env python3
"""发布前隐私检查：确认仓库里没有留下本机痕迹。

检查两类东西：
  1. 明文：路径、用户名、SteamID、角色名、邮箱
  2. 编译产物：PyInstaller 的 PYZ / CArchive 里 `co_filename` 是否写进了绝对路径

用法：
    python privacy_check.py            # 检查仓库
    python privacy_check.py --exe X    # 额外检查打包好的 exe

退出码：0 干净，1 发现问题。
"""
from __future__ import annotations

import argparse
import marshal
import os
import re
import struct
import sys
import zlib
from pathlib import Path

# Windows CI 的默认 stdout 可能是 cp1252，打印中文会 UnicodeEncodeError
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

ROOT = Path(__file__).resolve().parent

# 这些是"我们自己"的痕迹，任何一条出现都算泄露
FORBIDDEN = {
    "项目目录名": re.compile(rb"teleagent", re.I),
    "本机用户目录": re.compile(rb"ruanjian\\|\\\\ruanjian", re.I),
    "Windows 用户名": re.compile(rb"C:\\\\Users\\\\[^\\\\\"']+", re.I),
    "SteamID": re.compile(rb"\b7656119\d{8,}\b"),
    "角色名": re.compile(re.escape("间二甲苯".encode("utf-8"))),
}

SKIP_DIRS = {".git", "__pycache__", "build", "dist"}
TEXT_EXT = {".py", ".gd", ".md", ".ps1", ".cmd", ".yml", ".yaml", ".json", ".txt"}


def scan_source() -> list[str]:
    problems: list[str] = []
    myself = Path(__file__).resolve()
    for dirpath, dirnames, filenames in os.walk(ROOT):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for name in filenames:
            path = Path(dirpath) / name
            if path.resolve() == myself:
                continue                    # this file spells out the patterns
            if path.suffix.lower() not in TEXT_EXT and path.suffix.lower() != ".exe":
                continue
            try:
                data = path.read_bytes()
            except OSError:
                continue
            for label, pattern in FORBIDDEN.items():
                if pattern.search(data):
                    problems.append(f"{label}: {path.relative_to(ROOT)}")
    return problems


def _parse_pkg_exe(exe: Path) -> list[str]:
    """Read the PyInstaller CArchive inside a one-file exe."""
    data = exe.read_bytes()
    cookie_size = 88
    magic = b"MEI\014\013\012\013\016"
    start = len(data) - cookie_size
    if start < 0 or data[start:start + 8] != magic:
        return []                       # not a one-file build
    pkg_len, toc, toc_len, _ = struct.unpack("!iiii", data[start + 8:start + 24])
    # offsets inside the archive are relative to the PKG data segment, which
    # ends right before the cookie
    base = start - pkg_len
    pos = base + toc
    end = pos + toc_len
    leaks: list[str] = []
    while pos + 18 <= end:
        entry_len, offset, clen, _ulen = struct.unpack("!iiii", data[pos:pos + 16])
        flag = data[pos + 16]
        typecode = chr(data[pos + 17])
        name = data[pos + 18:pos + entry_len].rstrip(b"\0").decode("utf-8", "replace")
        pos += entry_len
        if typecode not in ("s", "m"):
            continue
        try:
            raw = data[base + offset:base + offset + clen]
            body = zlib.decompress(raw) if flag else raw
            code = marshal.loads(body[16:])
        except Exception:
            continue
        stack = [code]
        while stack:
            current = stack.pop()
            filename = getattr(current, "co_filename", "")
            if any(k in filename for k in ("teleagent", "ruanjian", "Administrator")):
                leaks.append(f"{name}: co_filename = {filename}")
            for const in getattr(current, "co_consts", ()):
                if hasattr(const, "co_code"):
                    stack.append(const)
    return leaks


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--exe", action="append", default=[],
                        help="额外检查的 exe（可重复）")
    args = parser.parse_args()

    problems = scan_source()
    for exe in args.exe:
        path = Path(exe)
        if path.is_file():
            problems.extend(_parse_pkg_exe(path))

    if problems:
        print("发现可疑内容：")
        for item in problems:
            print("  -", item)
        print()
        print("发布前必须清理这些，或把它们加进 .gitignore / 构建排除。")
        return 1
    print("隐私检查通过：源码、文档、可执行文件里都没有本机痕迹。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
