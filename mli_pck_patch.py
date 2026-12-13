"""Patch MiniLegendsIdle.pck to add the LiveSync inject.

Two changes, both byte-level and reversible:

  1. project.binary  -> insert one property entry
         [u32 len]["autoload/LiveSyncInject"][u32 type=4][u32 len]
         ["*res://live_sync_inject.gd"]
     immediately after the last existing autoload entry.  Every other byte of
     the file is preserved exactly.

  2. two new pack entries:
         live_sync_inject.gd         (plain GDScript source)
         live_sync_inject.gd.remap   ([remap] pointing at the source)

The pack is rebuilt with the original file layout preserved (each file keeps
its offset) and the three modified/added files placed after the last one.
"""
import hashlib
import os
import shutil
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from mli_gamedir import PCK_NAME, find_game_dir  # noqa: E402

_game_dir = None


def _paths():
    """(game dir, pck, backup, temp) resolved lazily, once."""
    global _game_dir
    if _game_dir is None:
        _game_dir = find_game_dir()
    pck = os.path.join(_game_dir, PCK_NAME)
    return _game_dir, pck, pck + ".bak", pck + ".new"

NEW_SCRIPT = "live_sync_bridge.gd"
NEW_REMAP = "live_sync_bridge.gd.remap"


def _script_source():
    """Locate live_sync_bridge.gd without depending on the dev tree.

    Order: next to the exe (user can drop in an updated one) -> bundled inside
    the PyInstaller bundle -> the dev tree this file lives in.
    """
    here_src = globals().get("__file__", "") or ""
    here = os.path.dirname(os.path.abspath(sys.executable if getattr(sys, "frozen", False)
                                         else (here_src or ".")))
    repo = os.path.dirname(os.path.abspath(here_src or "."))
    candidates = [
        os.path.join(here, NEW_SCRIPT),
        os.path.join(getattr(sys, "_MEIPASS", "") or "", NEW_SCRIPT),
        os.path.join(repo, "gdscript", NEW_SCRIPT),
    ]
    for cand in candidates:
        if cand and os.path.exists(cand):
            return cand
    raise SystemExit("live_sync_bridge.gd not found; looked in: %s"
                     % ", ".join(c for c in candidates if c))


SCRIPT_SRC = _script_source()
AUTOLOAD_KEY = "autoload/LiveSyncBridge"
AUTOLOAD_VALUE = "*res://live_sync_bridge.gd"
REMAP_CONTENT = b'[remap]\n\npath="res://live_sync_bridge.gd"\n'


def build_entry(key, value):
    """Build one project.binary property entry.

    Layout (verified against every autoload entry in the shipped file):
        [u32 name_len][name]
        [u32 total][u32 type=4][u32 val_len][value][padding]
    where `total` = 4 (type) + 4 (val_len) + val_len + padding,
    and padding aligns the value to a 4-byte boundary.
    """
    kb = key.encode("utf-8")
    vb = value.encode("utf-8")
    pad = (-len(vb)) % 4
    total = 4 + 4 + len(vb) + pad
    return (struct.pack("<I", len(kb)) + kb +
            struct.pack("<I", total) + struct.pack("<I", 4) +
            struct.pack("<I", len(vb)) + vb + b"\x00" * pad)


def patch_project_binary(pb):
    """Insert the autoload property after the last autoload entry."""
    if AUTOLOAD_KEY.encode() in pb:
        raise SystemExit("autoload already present in project.binary")

    # Locate every autoload entry and parse the last one to find its end.
    import re
    hits = [m.start() - 4 for m in re.finditer(rb"autoload/[A-Za-z]+", pb)]
    if not hits:
        raise SystemExit("no autoload entries found")

    o = hits[-1]
    ln = struct.unpack("<I", pb[o:o + 4])[0]; o += 4
    name = pb[o:o + ln].decode("utf-8"); o += ln
    total = struct.unpack("<I", pb[o:o + 4])[0]; o += 4
    t = struct.unpack("<I", pb[o:o + 4])[0]; o += 4
    vl = struct.unpack("<I", pb[o:o + 4])[0]; o += 4
    val = pb[o:o + vl].decode("utf-8"); o += vl
    # skip the alignment padding
    pad = (-vl) % 4
    if pad:
        assert pb[o:o + pad] == b"\x00" * pad, f"unexpected padding after {name}"
        o += pad
    if t != 4:
        raise SystemExit(f"unexpected type {t} for {name}")
    # cross-check the `total` field against the rule
    expect = 4 + 4 + vl + pad
    if total != expect:
        raise SystemExit(f"total rule mismatch for {name}: {total} != {expect}")
    print(f"  last autoload: {name} = {val} (total={total}, vallen={vl}, pad={pad})")
    print(f"  entry ends at offset {o}")

    ins = build_entry(AUTOLOAD_KEY, AUTOLOAD_VALUE)
    out = pb[:o] + ins + pb[o:]
    print(f"  inserted {len(ins)} bytes at {o}; file {len(pb)} -> {len(out)}")

    # verify by re-parsing the inserted region
    p = o
    ln2 = struct.unpack("<I", out[p:p + 4])[0]; p += 4
    n2 = out[p:p + ln2].decode(); p += ln2
    tot2 = struct.unpack("<I", out[p:p + 4])[0]; p += 4
    t2 = struct.unpack("<I", out[p:p + 4])[0]; p += 4
    vl2 = struct.unpack("<I", out[p:p + 4])[0]; p += 4
    v2 = out[p:p + vl2].decode(); p += vl2
    pad2 = (-vl2) % 4
    assert out[p:p + pad2] == b"\x00" * pad2
    p += pad2
    assert n2 == AUTOLOAD_KEY and t2 == 4 and v2 == AUTOLOAD_VALUE, (n2, t2, v2)
    assert tot2 == 4 + 4 + vl2 + pad2, tot2
    print(f"  verified: {n2} = {v2} (total={tot2})")
    return out


def read_table(f):
    f.seek(0)
    magic = f.read(4)
    pack_ver = struct.unpack("<I", f.read(4))[0]
    ver = struct.unpack("<III", f.read(12))
    flags = struct.unpack("<I", f.read(4))[0]
    file_base = struct.unpack("<Q", f.read(8))[0]
    reserved = f.read(16 * 4)
    count = struct.unpack("<I", f.read(4))[0]
    entries = []
    for _ in range(count):
        plen = struct.unpack("<I", f.read(4))[0]
        praw = f.read(plen)
        f.read((-plen) % 4)
        off, size = struct.unpack("<QQ", f.read(16))
        md5 = f.read(16)
        eflags = struct.unpack("<I", f.read(4))[0]
        entries.append({"path": praw.rstrip(b"\x00").decode("utf-8"), "off": off,
                        "size": size, "md5": md5, "flags": eflags, "raw": praw})
    return magic, pack_ver, ver, flags, file_base, reserved, entries


MARKER = b"autoload/LiveSyncBridge"


def is_injected(path: str) -> bool:
    """True when the pack already carries our autoload entry."""
    try:
        with open(path, "rb") as handle:
            while True:
                chunk = handle.read(8 * 1024 * 1024)
                if not chunk:
                    return False
                if MARKER in chunk:
                    return True
    except OSError:
        return False


def refresh_backup() -> None:
    _, PCK, BAK, TMP = _paths()
    """Keep the pristine backup in sync with the shipped game.

    Steam updates replace the pack with a newer official build.  If we kept
    patching from the old backup we would silently downgrade the game, so
    whenever the live pack is *not* our own build we treat it as the new
    official one and refresh the backup from it.
    """
    if not os.path.exists(PCK):
        return
    if is_injected(PCK):
        print("live pack already carries the inject -> patching from backup")
        return
    if os.path.exists(BAK) and not is_injected(BAK):
        # the live pack is official; refresh the backup only when they differ
        if os.path.getsize(BAK) == os.path.getsize(PCK):
            print("live pack matches the backup -> nothing to refresh")
            return
    print("live pack differs from the backup (game updated?) -> refreshing backup")
    shutil.copy2(PCK, BAK)


def restore():
    _, PCK, BAK, TMP = _paths()
    """Copy the pristine backup back over the patched pack."""
    import subprocess
    if not os.path.exists(BAK):
        print("[ERROR] backup not found: %s" % BAK)
        return 1
    listing = subprocess.run(["tasklist", "/FI", "IMAGENAME eq MiniLegendsIdle.exe"],
                             capture_output=True, text=True).stdout
    if "MiniLegendsIdle.exe" in listing:
        print("[ERROR] the game is still running - close it first.")
        return 1
    shutil.copy2(BAK, PCK)
    print("[OK] original pack restored: %s" % PCK)
    return 0


def main():
    _, PCK, BAK, TMP = _paths()
    if "--restore" in sys.argv[1:]:
        return restore()
    refresh_backup()
    if not os.path.exists(BAK):
        print("creating backup ...")
        shutil.copy2(PCK, BAK)
    src = BAK
    print(f"source: {src} ({os.path.getsize(src)} bytes)")

    with open(src, "rb") as f:
        magic, pack_ver, ver, flags, file_base, reserved, entries = read_table(f)
        print(f"entries={len(entries)} file_base={file_base}")

        # 1. patch project.binary
        for e in entries:
            if e["path"] == "project.binary":
                f.seek(file_base + e["off"])
                pb = f.read(e["size"])
                break
        else:
            raise SystemExit("project.binary not found")
        new_pb = patch_project_binary(pb)

        script_bytes = open(SCRIPT_SRC, "rb").read()
        print(f"script: {len(script_bytes)} bytes")

        # 2. Layout.  Every original file keeps its exact relative offset, and
        #    the gaps between them are preserved too, so the table's offsets
        #    stay valid without touching a single one.  The patched
        #    project.binary and the two new files are appended after the
        #    last original file.
        max_end = max(e["off"] + e["size"] for e in entries if e["path"] != "project.binary")
        cursor = max_end

        for e in entries:
            if e["path"] == "project.binary":
                # project.binary must move (its size changed), so give it a
                # slot at the end.
                e["new_off"] = cursor
                e["new_size"] = len(new_pb)
                e["new_md5"] = hashlib.md5(new_pb).digest()
                e["moved"] = True
                cursor += len(new_pb)
            else:
                e["new_off"] = e["off"]
                e["new_size"] = e["size"]
                e["new_md5"] = e["md5"]
                e["moved"] = False

        new_entries = []
        for nm, content in ((NEW_SCRIPT, script_bytes), (NEW_REMAP, REMAP_CONTENT)):
            # The pack table stores each path padded to a 4-byte boundary with
            # NUL bytes, and the length field INCLUDES that padding (this is
            # how the game's own 5122 entries are written - Godot reads the
            # length and parses the string up to the first NUL).  Writing the
            # length without the padding shifts the whole table.
            raw = nm.encode("utf-8")
            raw += b"\x00" * ((-len(raw)) % 4)
            e = {"path": nm, "off": cursor, "size": len(content),
                 "md5": hashlib.md5(content).digest(), "flags": 0,
                 "raw": raw, "new_off": cursor,
                 "new_size": len(content), "new_md5": hashlib.md5(content).digest(),
                 "content": content}
            cursor += len(content)
            new_entries.append(e)

        all_entries = entries + new_entries
        # The table entry size is not fixed: it is 4 (path_len) + padded path
        # + 36 (offset/size/md5/flags). Recompute the real table size.
        def entry_size(e):
            p = len(e["raw"])
            return 4 + p + ((-p) % 4) + 36

        table_bytes = sum(entry_size(e) for e in all_entries)
        header_size = 100
        need = header_size + table_bytes
        # file_base is where the data area starts; file offsets are relative
        # to it. Growing file_base shifts the whole data area, which keeps
        # every relative offset valid.
        new_file_base = max(file_base, (need + 3) & ~3)
        shift = new_file_base - file_base
        print(f"table needs {need} bytes; file_base {file_base} -> {new_file_base} "
              f"(data area shifts by {shift})")

        # 3. write
        print("writing new pack (513 MB) ...")
        with open(TMP, "wb") as out:
            out.write(magic)
            out.write(struct.pack("<I", pack_ver))
            out.write(struct.pack("<III", *ver))
            out.write(struct.pack("<I", flags))
            out.write(struct.pack("<Q", new_file_base))
            out.write(reserved)
            out.write(struct.pack("<I", len(all_entries)))
            for e in all_entries:
                p = e["raw"]
                out.write(struct.pack("<I", len(p)))
                out.write(p)
                out.write(struct.pack("<QQ", e["new_off"], e["new_size"]))
                out.write(e["new_md5"])
                out.write(struct.pack("<I", e["flags"]))
            pad = new_file_base - out.tell()
            assert pad >= 0, "table overflows"
            out.write(b"\x00" * pad)

            # Write the data area preserving every original byte position.
            # Files keep their relative offsets, so the gaps between them
            # must be preserved as well - we copy the original bytes for
            # those regions verbatim.
            items = []
            for e in entries:
                if e["path"] == "project.binary":
                    # new copy lives at the end of the data area; the old
                    # slot is simply left as dead space (copied verbatim
                    # by the gap logic below).
                    items.append((e["new_off"], "new", new_pb))
                else:
                    items.append((e["new_off"], "copy", e))
            for e in new_entries:
                items.append((e["new_off"], "new", e["content"]))
            items.sort(key=lambda t: t[0])

            pos = 0  # relative position written so far
            for off, kind, payload in items:
                if off > pos:
                    # gap: copy the original bytes verbatim
                    f.seek(file_base + pos)
                    left = off - pos
                    while left > 0:
                        chunk = f.read(min(8 * 1024 * 1024, left))
                        if not chunk:
                            # source ran out: pad with zeros so the data area
                            # stays aligned with the table offsets.
                            out.write(b"\x00" * left)
                            left = 0
                            break
                        out.write(chunk)
                        left -= len(chunk)
                    pos = off
                if kind == "new":
                    out.write(payload)
                    pos += len(payload)
                else:
                    e = payload
                    f.seek(file_base + e["off"])
                    left = e["size"]
                    while left > 0:
                        chunk = f.read(min(8 * 1024 * 1024, left))
                        if not chunk:
                            raise SystemExit("short read on " + e["path"])
                        out.write(chunk)
                        left -= len(chunk)
                    pos += e["size"]

    print(f"new pack: {os.path.getsize(TMP)} bytes")
    print("swapping into place ...")
    os.replace(TMP, PCK)
    print("DONE")


if __name__ == "__main__":
    main()
