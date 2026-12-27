"""Patch MiniLegendsIdle.pck to add the LiveSync inject.

Two changes, both byte-level and reversible:

  1. project.binary  -> insert one property entry
         [u32 len]["autoload/LiveSyncBridge"][u32 type=4][u32 len]
         ["*res://live_sync_bridge.gd"]
     immediately after the last existing autoload entry.  Every other byte of
     the file is preserved exactly.
  2. two new pack entries:
         live_sync_bridge.gd         (plain GDScript source)
         live_sync_bridge.gd.remap   ([remap] pointing at the source)

The pack is rebuilt with the original file layout preserved (each file keeps
its offset) and the three modified/added files placed after the last one.

Since the 2026-12-26 game update (build 27679247) the official pack has
PACK_DIR_ENCRYPTED and every file is stored AES-256-CFB encrypted with the key
compiled into MiniLegendsIdle.exe.  Both the old plaintext format and the new
encrypted format are supported; the key is located at runtime from the game
exe (scanning its .data section) when needed.

The same update also made MiniLegendsIdle.exe verify SHA-256(MiniLegendsIdle.pck)
against a hash compiled into the exe (and reported in X-Client-Proof headers).
To keep that reported hash equal to the official build, we do NOT touch the
hash string: instead the six-byte conditional jump that leads to the
"Mini Legends content does not match the installed build." error is replaced
with NOPs.  The original exe is kept next to it as MiniLegendsIdle.exe.bak.
"""
import hashlib
import os
import re
import shutil
import struct
import sys

try:
    from Crypto.Cipher import AES
except Exception:  # pragma: no cover - missing dependency is reported at runtime
    AES = None

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from mli_gamedir import PCK_NAME, find_game_dir  # noqa: E402

_game_dir = None

PACK_DIR_ENCRYPTED = 1
PACK_FILE_ENCRYPTED = 1
PACK_FILE_REMOVAL = 2


def _paths():
    """(game dir, pck, backup, temp) resolved lazily, once."""
    global _game_dir
    if _game_dir is None:
        _game_dir = find_game_dir()
    pck = os.path.join(_game_dir, PCK_NAME)
    return _game_dir, pck, pck + ".bak", pck + ".new"


NEW_SCRIPT = "live_sync_bridge.gd"
NEW_REMAP = "live_sync_bridge.gd.remap"
REMAP_CONTENT = b'[remap]\n\npath="res://live_sync_bridge.gd"\n'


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


AUTOLOAD_KEY = "autoload/LiveSyncBridge"
AUTOLOAD_VALUE = "*res://live_sync_bridge.gd"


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
    pad = (-vl) % 4
    if pad:
        assert pb[o:o + pad] == b"\x00" * pad, f"unexpected padding after {name}"
        o += pad
    if t != 4:
        raise SystemExit(f"unexpected type {t} for {name}")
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
    assert n2 == AUTOLOAD_KEY and t2 == 4 and v2 == AUTOLOAD_VALUE, (n2, t2, v2)
    assert tot2 == 4 + 4 + vl2 + pad2, tot2
    print(f"  verified: {n2} = {v2} (total={tot2})")
    return out


# ------------------------------------------------------------ pck encryption

def _align(n, align):
    return (n + align - 1) & ~(align - 1)


def _entry_disk_size(entry):
    """Bytes an entry occupies in the data area."""
    size = int(entry["size"])
    if int(entry["flags"]) & PACK_FILE_ENCRYPTED:
        return 40 + _align(size, 16)
    return size


def _encrypt_blob(plain, key):
    """FileAccessEncrypted(no magic) format: md5[16] len[u64] iv[16] aes-cfb."""
    if AES is None:
        raise SystemExit("pycryptodome is required for encrypted pck")
    md5 = hashlib.md5(plain).digest()
    iv = os.urandom(16)
    padded = plain + b"\x00" * ((-len(plain)) % 16)
    ct = AES.new(key, AES.MODE_CFB, iv=iv, segment_size=128).encrypt(padded)
    return md5 + struct.pack("<Q", len(plain)) + iv + ct


def _decrypt_blob(blob, key, expect_md5=None):
    if AES is None:
        raise SystemExit("pycryptodome is required for encrypted pck")
    md5 = blob[:16]
    length = struct.unpack("<Q", blob[16:24])[0]
    iv = blob[24:40]
    ct = blob[40:]
    pt = AES.new(key, AES.MODE_CFB, iv=iv, segment_size=128).decrypt(ct)[:length]
    if hashlib.md5(pt).digest() != md5:
        raise SystemExit("decrypt failed: md5 mismatch")
    if expect_md5 is not None and md5 != expect_md5:
        raise SystemExit("decrypt failed: entry md5 mismatch")
    return pt


def read_pck(path, exe_path=None):
    """Parse pck header + (decrypted if needed) directory entries.

    Returns dict: magic, pack_ver, ver, flags, file_base, reserved, entries, key.
    Each entry: path, raw, off, size, md5, flags.
    """
    with open(path, "rb") as f:
        head = f.read(100)
        if len(head) < 100 or head[:4] != b"GDPC":
            raise SystemExit("not a GDPC pack: %s" % path)
        pack_ver = struct.unpack("<I", head[4:8])[0]
        ver = struct.unpack("<III", head[8:20])
        flags = struct.unpack("<I", head[20:24])[0]
        file_base = struct.unpack("<Q", head[24:32])[0]
        reserved = head[32:96]
        count = struct.unpack("<I", head[96:100])[0]

        key = None
        if flags & PACK_DIR_ENCRYPTED:
            if AES is None:
                raise SystemExit("pycryptodome is required for encrypted pck")
            dir_md5 = f.read(16)
            dir_len = struct.unpack("<Q", f.read(8))[0]
            iv = f.read(16)
            ct_len = _align(dir_len, 16)
            ct = f.read(ct_len)
            if len(ct) < ct_len:
                raise SystemExit("truncated encrypted pck directory")
            # try env / locate key in exe
            env = os.environ.get("MLI_PCK_KEY", "").strip()
            candidate = None
            if env:
                candidate = bytes.fromhex(env)
            if candidate is None:
                if exe_path is None:
                    exe_path = os.path.join(os.path.dirname(os.path.abspath(path)),
                                            "MiniLegendsIdle.exe")
                candidate = _locate_key(exe_path, dir_md5, dir_len, iv, ct)
            pt = AES.new(candidate, AES.MODE_CFB, iv=iv,
                         segment_size=128).decrypt(ct)[:dir_len]
            if hashlib.md5(pt).digest() != dir_md5:
                raise SystemExit("encrypted pck directory md5 mismatch (wrong key?)")
            key = candidate
            dir_data = pt
        else:
            dir_data = f.read(_align(count * 44 + 65536, 16))  # generous over-read
            # trim precisely while parsing below

    entries = []
    pos = 0
    for _ in range(count):
        if pos + 4 > len(dir_data):
            raise SystemExit("pck directory truncated")
        plen = struct.unpack("<I", dir_data[pos:pos + 4])[0]; pos += 4
        raw = dir_data[pos:pos + plen]; pos += plen
        path_s = raw.rstrip(b"\x00").decode("utf-8", "replace")
        if pos + 36 > len(dir_data):
            raise SystemExit("pck directory truncated")
        off, size, md5, efl = struct.unpack("<QQ16sI", dir_data[pos:pos + 36]); pos += 36
        entries.append({"path": path_s, "raw": raw, "off": off, "size": size,
                        "md5": md5, "flags": efl})
    return {"magic": b"GDPC", "pack_ver": pack_ver, "ver": ver, "flags": flags,
            "file_base": file_base, "reserved": reserved, "entries": entries,
            "key": key}


def read_pck_files(path, names, exe_path=None):
    """Read and decrypt selected entries from a pack in one pass.

    Returns {entry_path: bytes}; missing entries are simply absent.
    """
    info = read_pck(path, exe_path)
    wanted = set(names)
    found = {}
    file_base = info["file_base"]
    key = info.get("key")
    with open(path, "rb") as f:
        for entry in info["entries"]:
            if entry["path"] not in wanted:
                continue
            f.seek(file_base + int(entry["off"]))
            blob = f.read(_entry_disk_size(entry))
            if len(blob) < _entry_disk_size(entry):
                raise SystemExit("truncated pck entry: %s" % entry["path"])
            if int(entry["flags"]) & PACK_FILE_ENCRYPTED:
                data = _decrypt_blob(blob, key, entry["md5"])
            else:
                data = blob[:int(entry["size"])]
            found[entry["path"]] = data
    return found


def _locate_key(exe_path, dir_md5, dir_len, dir_iv, dir_ct):
    if AES is None:
        raise SystemExit("pycryptodome is required for encrypted pck")
    env = os.environ.get("MLI_PCK_KEY", "").strip()
    if env:
        return bytes.fromhex(env)
    try:
        exe = open(exe_path, "rb").read()
    except OSError as exc:
        raise SystemExit("cannot read game exe to locate pck key: %s" % exc)
    pe_off = struct.unpack("<I", exe[0x3C:0x40])[0]
    if exe[pe_off:pe_off + 4] != b"PE\0\0":
        raise SystemExit("game exe is not a PE file")
    nsec = struct.unpack("<H", exe[pe_off + 6:pe_off + 8])[0]
    opt_size = struct.unpack("<H", exe[pe_off + 20:pe_off + 22])[0]
    sec_off = pe_off + 24 + opt_size
    sections = []
    for i in range(nsec):
        s = exe[sec_off + i * 40: sec_off + (i + 1) * 40]
        name = s[:8].rstrip(b"\0").decode("ascii", "replace")
        vsize, vaddr, rsize, roff = struct.unpack("<IIII", s[8:24])
        sections.append((name, roff, rsize))
    # The key is a writable global array -> .data (fallback: .rdata only)
    ordered = [x for x in sections if x[0] == ".data"] + \
              [x for x in sections if x[0] == ".rdata" and x[2] > 0]
    ct0 = dir_ct[:16]
    for name, roff, rsize in ordered:
        data = exe[roff:roff + rsize]
        n = len(data) - 32
        for off in range(0, n + 1):
            key = data[off:off + 32]
            if key.count(0) > 28:
                continue
            try:
                ks = AES.new(key, AES.MODE_ECB).encrypt(dir_iv)
            except Exception:
                continue
            pt = bytes(a ^ b for a, b in zip(ct0, ks))
            plen = struct.unpack("<I", pt[:4])[0]
            if plen < 3 or plen > 200 or (plen & 3):
                continue
            if not all(32 <= b < 127 for b in pt[4:16]):
                continue
            try:
                dec = AES.new(key, AES.MODE_CFB, iv=dir_iv,
                              segment_size=128).decrypt(dir_ct)[:dir_len]
            except Exception:
                continue
            if hashlib.md5(dec).digest() == dir_md5:
                return key
    raise SystemExit("failed to locate pck encryption key in game exe")


def pck_has_bridge(path):
    """True when the pack's directory contains live_sync_bridge.gd."""
    try:
        info = read_pck(path)
    except BaseException:
        return False
    return any(e["path"] in (NEW_SCRIPT, NEW_REMAP) for e in info["entries"])


def is_injected(path: str) -> bool:
    """True when the pack already carries our autoload entry."""
    return pck_has_bridge(path)


def pck_bridge_current(path, script_bytes=None):
    """True when the pack's live_sync_bridge.gd matches the bundled script."""
    try:
        target = script_bytes
        if target is None:
            target = open(_script_source(), "rb").read()
        md5 = hashlib.md5(target).digest()
        info = read_pck(path)
        for entry in info["entries"]:
            if entry["path"] == NEW_SCRIPT:
                return bytes(entry["md5"]) == md5
    except BaseException:
        return False
    return False


# --------------------------------------------------- exe content-check bypass

ERROR_TEXT = b"Mini Legends content does not match the installed build."
EXE_NAME = "MiniLegendsIdle.exe"


def _sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(4 * 1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _pe_sections(exe):
    """Return (image_base, {name: (va, raw_offset, raw_size)}) for a PE image."""
    try:
        pe_off = struct.unpack_from("<I", exe, 0x3C)[0]
        if exe[pe_off:pe_off + 4] != b"PE\0\0":
            raise ValueError("bad PE signature")
        nsec = struct.unpack_from("<H", exe, pe_off + 6)[0]
        opt_size = struct.unpack_from("<H", exe, pe_off + 20)[0]
        opt = pe_off + 24
        magic = struct.unpack_from("<H", exe, opt)[0]
        if magic == 0x20B:
            image_base = struct.unpack_from("<Q", exe, opt + 24)[0]
        elif magic == 0x10B:
            image_base = struct.unpack_from("<I", exe, opt + 28)[0]
        else:
            raise ValueError("unknown optional header magic")
        sec_off = opt + opt_size
        sections = {}
        for i in range(nsec):
            s = sec_off + i * 40
            name = exe[s:s + 8].rstrip(b"\0").decode("ascii", "replace")
            _, vaddr, rsize, roff = struct.unpack_from("<IIII", exe, s + 8)
            sections[name] = (image_base + vaddr, roff, rsize)
        return image_base, sections
    except (struct.error, ValueError) as exc:
        raise SystemExit("cannot parse game exe: %s" % exc)


def _find_exe_check(exe):
    """Locate the `je error` branch that rejects an unexpected pck hash.

    Returns {"offset", "orig", "va", "target"} or None when the branch is
    already NOPed / not present in this build.
    """
    try:
        _, secs = _pe_sections(exe)
    except SystemExit:
        return None
    if ".text" not in secs:
        return None
    text_va, text_raw, text_size = secs[".text"]
    if text_raw + text_size > len(exe):
        text_size = max(0, len(exe) - text_raw)
    text = exe[text_raw:text_raw + text_size]

    str_off = exe.find(ERROR_TEXT)
    if str_off < 0:
        return None
    str_va = None
    for va, roff, rsize in secs.values():
        if roff <= str_off < roff + rsize:
            str_va = va + (str_off - roff)
            break
    if str_va is None:
        return None

    # xref: lea r9, [rip+disp] -> ERROR_TEXT (regex scan at C speed)
    xrefs = []
    for match in re.finditer(rb"[\x40-\x4f]\x8d[\x05\x0d\x15\x1d\x25\x2d\x35\x3d]", text):
        i = match.start()
        if i + 7 > len(text):
            break
        disp = struct.unpack_from("<i", text, i + 3)[0]
        va = text_va + i
        tgt = va + 7 + disp
        if str_va <= tgt < str_va + len(ERROR_TEXT):
            xrefs.append(va)

    for x in xrefs:
        # `call validator; test al,al; je error_block`
        for match in re.finditer(rb"\x0f[\x80-\x8f]", text):
            i = match.start()
            if i < 7 or i + 6 > len(text):
                continue
            rel = struct.unpack_from("<i", text, i + 2)[0]
            va = text_va + i
            tgt = va + 6 + rel
            if not (x - 0x40 <= tgt <= x):
                continue
            if text[i - 2:i] != b"\x84\xC0" or text[i - 7] != 0xE8:
                continue
            o = tgt - text_va
            if o < 0 or o + 16 > len(text):
                continue
            if (text[o:o + 3] == b"\xC7\x44\x24" and
                    text[o + 4:o + 8] == b"\0\0\0\0" and
                    (text[o + 8] & 0xF0) == 0x40 and text[o + 9] == 0x8D):
                raw = text_raw + i
                return {"offset": raw, "orig": bytes(text[i:i + 6]),
                        "va": va, "target": tgt}
    return None


def exe_patched(exe_path):
    """True when the exe has no content check (old build) or is NOP-patched."""
    try:
        exe = open(exe_path, "rb").read()
    except OSError:
        return False
    if ERROR_TEXT not in exe:
        return True  # older builds never had this check
    if _find_exe_check(exe) is not None:
        return False
    bak = exe_path + ".bak"
    try:
        bexe = open(bak, "rb").read()
    except OSError:
        return False
    if len(bexe) != len(exe):
        return False
    chk = _find_exe_check(bexe)
    if chk is None:
        return False
    o = chk["offset"]
    return (exe[o:o + 6] == b"\x90" * 6 and
            exe[:o] == bexe[:o] and exe[o + 6:] == bexe[o + 6:])


def ensure_exe_patch():
    """Backup the clean game exe and NOP the pck-hash reject branch."""
    game_dir, _, _, _ = _paths()
    exe_path = os.path.join(game_dir, EXE_NAME)
    exe_bak = exe_path + ".bak"
    if not os.path.exists(exe_path):
        print("[ERROR] game exe not found: %s" % exe_path)
        return False
    try:
        exe = open(exe_path, "rb").read()
    except OSError as exc:
        print("[ERROR] cannot read game exe: %s" % exc)
        return False
    if ERROR_TEXT not in exe:
        print("game exe has no content check (older build) -> nothing to patch")
        return True
    chk = _find_exe_check(exe)
    if chk is None:
        if exe_patched(exe_path):
            print("exe content check already bypassed")
            return True
        print("[ERROR] cannot locate the content integrity check in the game exe "
              "(unknown game build?)")
        return False
    # live exe is a clean official build -> keep it as the pristine backup
    try:
        need_backup = True
        if os.path.exists(exe_bak):
            need_backup = open(exe_bak, "rb").read() != exe
        if need_backup:
            shutil.copy2(exe_path, exe_bak)
            print("exe backup refreshed")
    except OSError as exc:
        print("[ERROR] cannot back up game exe: %s" % exc)
        return False
    patched = bytearray(exe)
    o = chk["offset"]
    patched[o:o + 6] = b"\x90" * 6
    try:
        os.chmod(exe_path, 0o666)
    except OSError:
        pass
    try:
        with open(exe_path, "wb") as f:
            f.write(patched)
    except OSError as exc:
        print("[ERROR] cannot patch game exe: %s" % exc)
        return False
    print("exe content check bypassed (6-byte NOP at 0x%x)" % o)
    return True


def refresh_backup() -> None:
    """Keep the pristine backup in sync with the shipped game.

    Steam updates replace the pack with a newer official build.  If we kept
    patching from the old backup we would silently downgrade the game, so
    whenever the live pack is *not* our own build we treat it as the new
    official one and refresh the backup from it.
    """
    _, PCK, BAK, TMP = _paths()
    if not os.path.exists(PCK):
        return
    if is_injected(PCK):
        print("live pack already carries the inject -> patching from backup")
        return
    if os.path.exists(BAK) and not is_injected(BAK):
        if (os.path.getsize(BAK) == os.path.getsize(PCK) and
                _sha256_file(BAK) == _sha256_file(PCK)):
            print("live pack matches the backup -> nothing to refresh")
            return
    print("live pack differs from the backup (game updated?) -> refreshing backup")
    shutil.copy2(PCK, BAK)


def _game_running():
    import subprocess
    listing = subprocess.run(["tasklist", "/FI", "IMAGENAME eq MiniLegendsIdle.exe"],
                             capture_output=True, text=True).stdout
    return "MiniLegendsIdle.exe" in listing


def restore():
    """Copy the pristine backups back over the patched pack and exe."""
    game_dir, PCK, BAK, _ = _paths()
    exe_path = os.path.join(game_dir, EXE_NAME)
    exe_bak = exe_path + ".bak"
    if not os.path.exists(BAK) and not os.path.exists(exe_bak):
        print("[ERROR] backup not found: %s" % BAK)
        return 1
    if _game_running():
        print("[ERROR] the game is still running - close it first.")
        return 1
    if os.path.exists(BAK):
        shutil.copy2(BAK, PCK)
        print("[OK] original pack restored: %s" % PCK)
    if os.path.exists(exe_bak):
        try:
            os.chmod(exe_path, 0o666)
        except OSError:
            pass
        shutil.copy2(exe_bak, exe_path)
        print("[OK] original exe restored: %s" % exe_path)
    return 0


def main():
    game_dir, PCK, BAK, TMP = _paths()
    if "--restore" in sys.argv[1:]:
        return restore()
    if _game_running():
        print("[ERROR] the game is still running - close it first.")
        return 1
    refresh_backup()
    if not os.path.exists(BAK):
        if os.path.exists(PCK) and not is_injected(PCK):
            print("creating backup ...")
            shutil.copy2(PCK, BAK)
        else:
            print("[ERROR] backup not found and live pack is not an official build: %s"
                  % BAK)
            return 1
    if not ensure_exe_patch():
        return 1
    script_src = _script_source()
    script_bytes = open(script_src, "rb").read()
    if is_injected(PCK) and pck_bridge_current(PCK, script_bytes):
        print("pck already injected and bridge up to date -> DONE")
        return 0
    if is_injected(PCK):
        print("bridge script changed -> rebuilding pack from backup")
    src = BAK
    exe_path = os.path.join(game_dir, "MiniLegendsIdle.exe")
    print(f"source: {src} ({os.path.getsize(src)} bytes)")

    info = read_pck(src, exe_path)
    entries, key = info["entries"], info["key"]
    file_base, pack_flags, pack_ver, reserved = (info["file_base"], info["flags"],
                                                 info["pack_ver"], info["reserved"])
    enc_dir = bool(pack_flags & PACK_DIR_ENCRYPTED)
    print(f"entries={len(entries)} file_base={file_base} pack_ver={pack_ver} "
          f"flags={pack_flags} encrypted_dir={enc_dir} key={'yes' if key else 'no'}")
    print(f"script: {len(script_src)} ({len(script_bytes)} bytes)")

    with open(src, "rb") as f:
        # 1. patch project.binary (decrypt first when the pack is encrypted)
        pb_entry = None
        for e in entries:
            if e["path"] == "project.binary":
                pb_entry = e
                break
        if pb_entry is None:
            raise SystemExit("project.binary not found")
        pb_enc = bool(int(pb_entry["flags"]) & PACK_FILE_ENCRYPTED)
        f.seek(file_base + pb_entry["off"])
        if pb_enc:
            disk = _entry_disk_size(pb_entry)
            blob = f.read(disk)
            pb = _decrypt_blob(blob, key, pb_entry["md5"])
        else:
            pb = f.read(int(pb_entry["size"]))
        new_pb = patch_project_binary(pb)
        new_pb_md5 = hashlib.md5(new_pb).digest()
        if enc_dir and pb_enc:
            new_pb_content = _encrypt_blob(new_pb, key)
        else:
            new_pb_content = new_pb

        # 2. prepare new entries (bridge script + remap)
        def make_new_entry(path_str, plain):
            raw = path_str.encode("utf-8")
            raw += b"\x00" * ((-len(raw)) % 4)
            m5 = hashlib.md5(plain).digest()
            if enc_dir:
                content = _encrypt_blob(plain, key)
                eflags = PACK_FILE_ENCRYPTED
            else:
                content = plain
                eflags = 0
            return {"path": path_str, "raw": raw, "off": 0, "size": len(plain),
                    "md5": m5, "flags": eflags, "content": content,
                    "disk_size": len(content)}

        new_entries = [make_new_entry(NEW_SCRIPT, script_bytes),
                       make_new_entry(NEW_REMAP, REMAP_CONTENT)]

        # 3. Layout: original files keep their relative offsets; modified/added
        #    files are appended after the last original byte.
        max_end = 0
        for e in entries:
            max_end = max(max_end, int(e["off"]) + _entry_disk_size(e))
        cursor = _align(max_end, 16)

        pb_entry["new_off"] = cursor
        pb_entry["new_size"] = len(new_pb)
        pb_entry["new_md5"] = new_pb_md5
        pb_entry["new_flags"] = int(pb_entry["flags"])
        pb_entry["content"] = new_pb_content
        pb_entry["disk_size"] = len(new_pb_content)
        pb_entry["moved"] = True
        cursor += len(new_pb_content)

        for e in new_entries:
            cursor = _align(cursor, 16)
            e["new_off"] = cursor
            e["new_size"] = e["size"]
            e["new_md5"] = e["md5"]
            e["new_flags"] = e["flags"]
            cursor += e["disk_size"]

        for e in entries:
            if e is pb_entry:
                continue
            e["new_off"] = e["off"]
            e["new_size"] = e["size"]
            e["new_md5"] = e["md5"]
            e["new_flags"] = int(e["flags"])
            e["moved"] = False

        all_entries = entries + new_entries

        # 4. serialize directory (encrypt when needed)
        dir_buf = bytearray()
        for e in all_entries:
            raw = e["raw"]
            dir_buf += struct.pack("<I", len(raw)) + raw
            dir_buf += struct.pack("<QQ16sI", e["new_off"], e["new_size"],
                                   e["new_md5"], e["new_flags"])
        dir_plain = bytes(dir_buf)
        if enc_dir:
            iv = os.urandom(16)
            padded = dir_plain + b"\x00" * ((-len(dir_plain)) % 16)
            ct = AES.new(key, AES.MODE_CFB, iv=iv, segment_size=128).encrypt(padded)
            dir_block = (hashlib.md5(dir_plain).digest() + struct.pack("<Q", len(dir_plain))
                         + iv + ct)
        else:
            dir_block = dir_plain

        need = 100 + len(dir_block)
        new_file_base = max(file_base, _align(need, 32))
        if new_file_base != file_base:
            print(f"file_base {file_base} -> {new_file_base}")

        # 5. write new pack
        print("writing new pack ...")
        with open(TMP, "wb") as out:
            out.write(b"GDPC")
            out.write(struct.pack("<I", pack_ver))
            out.write(struct.pack("<III", *info["ver"]))
            out.write(struct.pack("<I", pack_flags))
            out.write(struct.pack("<Q", new_file_base))
            out.write(reserved)
            out.write(struct.pack("<I", len(all_entries)))
            out.write(dir_block)
            pad = new_file_base - out.tell()
            if pad < 0:
                raise SystemExit("table overflows file_base")
            out.write(b"\x00" * pad)

            items = []
            for e in entries:
                if e is pb_entry:
                    items.append((e["new_off"], "new", pb_entry["content"]))
                else:
                    items.append((e["new_off"], "copy", e))
            for e in new_entries:
                items.append((e["new_off"], "new", e["content"]))
            items.sort(key=lambda t: t[0])

            pos = 0
            for off, kind, payload in items:
                if off > pos:
                    f.seek(file_base + pos)
                    left = off - pos
                    while left > 0:
                        chunk = f.read(min(8 * 1024 * 1024, left))
                        if not chunk:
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
                    left = e["size"] if not (int(e["flags"]) & PACK_FILE_ENCRYPTED) \
                        else _entry_disk_size(e)
                    while left > 0:
                        chunk = f.read(min(8 * 1024 * 1024, left))
                        if not chunk:
                            raise SystemExit("short read on " + e["path"])
                        out.write(chunk)
                        left -= len(chunk)
                    pos += e["size"] if not (int(e["flags"]) & PACK_FILE_ENCRYPTED) \
                        else _entry_disk_size(e)

    print(f"new pack: {os.path.getsize(TMP)} bytes")
    # quick verification of the new pack directory
    check = read_pck(TMP, exe_path)
    names = {e["path"] for e in check["entries"]}
    if NEW_SCRIPT not in names or NEW_REMAP not in names:
        raise SystemExit("verification failed: bridge entries missing in new pack")
    print("verified: bridge entries present in new pack")
    print("swapping into place ...")
    os.replace(TMP, PCK)
    print("DONE")


if __name__ == "__main__":
    main()
