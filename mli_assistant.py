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
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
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
    "auto_museum": False,    # 自动点亮（当前游戏版本服务端未落地，默认关）
    "museum_reserve_orders": 1,   # 没有博物馆捐赠契约时，至少留几个可捐展品不点亮（留给公会契约；0=不留）
    "auto_museum_upgrade": False,  # 自动强化到门槛再点亮（要花钱，默认关）
    "museum_upgrade_max_gold": 50000,   # 每轮强化预算（金币）
    "museum_upgrade_max_stones": 60,    # 每轮强化预算（石头）
    "museum_upgrade_max_items": 1,      # 每轮最多强化几个展品
    "equip_min_gain": 0.0,   # 至少提升多少战力才换
    "equip_smart": True,     # 战力不降但实际输出/被动明显更好的装备也自动换
    "equip_power_tolerance_pct": 0.0,   # 智能换装允许的战力回撤比例（默认 0，绝不接受战力下降）
    "auto_sell": True,       # 自动出售普通级装备卖钱（背包 + 仓库）
    "sell_rarity": "Common", # 出售到这一档（含）：默认只卖普通（Common）
    "sell_interval_seconds": 20,  # 背包里可卖装备的检查间隔
    "auto_sell_excess_materials": True,  # 背包紧张时卖多余锻造石腾格子
    "material_keep_common": 500,    # 背包里保留的普通锻造石数量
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
    "gold_priority": False,  # 刷金币优先：跳过推图/首领巡回，持续刷金币效率最高的关卡
    "gold_farm_stage": 0,    # 金币优先模式挂机关卡（gold-bench 实测选出）
    "gold_bench_seconds": 20,  # 自动金币关实测每关采样秒数
    "auto_start_game": True, # 游戏没开就自动启动
    "restart_game": True,    # 游戏崩了自动重启
}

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


def load_push_retry() -> float:
    """上次回退挂机排的下次推图时间；助手重启后继续生效。"""
    try:
        data = json.loads(push_retry_file().read_text(encoding="utf-8"))
        return float(data.get("next_push_at", 0.0))
    except (OSError, ValueError, TypeError):
        return 0.0


def save_push_retry(next_push_at: float) -> None:
    try:
        path = push_retry_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"next_push_at": next_push_at}), encoding="utf-8")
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


def game_running() -> bool:
    try:
        out = subprocess.run(["tasklist", "/FI", f"IMAGENAME eq {GAME_EXE}"],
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
            subprocess.run(["cmd", "/c", "start", "", STEAM_URI], capture_output=True)
            return True
        except Exception:
            return False


def kill_game() -> None:
    try:
        subprocess.run(["taskkill", "/F", "/IM", GAME_EXE], capture_output=True)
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


def _free_bag_slot(bridge: Bridge) -> bool:
    """背包满时把一个不重要的物品存进仓库腾一格（优先材料，其次低等级装备）。"""
    try:
        bag = bridge.call("bag").get("items") or []
        mats = [x for x in bag if str(x.get("kind") or "") == "material" and not x.get("locked")]
        if mats:
            item = mats[0]
        else:
            cands = [x for x in bag
                     if str(x.get("kind") or "") not in NOT_EQUIPMENT_KINDS
                     and not x.get("locked") and not x.get("equipped")]
            if not cands:
                return False
            cands.sort(key=lambda x: (int(RARITY_ORDER.get(str(x.get("rarity") or ""), 9)),
                                      int(x.get("item_level") or 0)))
            item = cands[0]
        iid = str(item.get("id"))
        res = bridge.call("call", method="deposit_item", args=[int(item["slot"]), 0])
        if res.get("result") is not True:
            return False
        time.sleep(0.6)
        inv = (bridge.call("props").get("props") or {}).get("inventory") or []
        return iid not in inv
    except BridgeError:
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


def sell_excess_materials(bridge: Bridge, rules: dict[str, Any],
                          target_free: int = 10) -> tuple[int, int]:
    """背包快满且没有可卖/可拆装备时，把超出保留量的锻造石整组卖给商店腾格子。"""
    if not rules.get("auto_sell_excess_materials", True):
        return (0, 0)
    keep_map = {
        "Common": int(rules.get("material_keep_common", 500)),
        "Uncommon": int(rules.get("material_keep_uncommon", 300)),
        "Rare": int(rules.get("material_keep_rare", 100)),
    }
    sold_qty = 0
    sold_ops = 0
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
            if not tpl.startswith("upgrade_stone_"):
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
        if res is None or res is False:
            break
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
    """用游戏商店自己的流程把背包里指定槽位的物品卖掉。

    商店只有背包物品能卖；选品用 _select_sell（按槽位），成交要调两次
    _transact：第一次进入确认态，第二次才真正扣物品记账。金币由游戏的
    gold-receipts 结算，会在下次开始/结算关卡时入账。
    """
    if not shop_path:
        return {"ok": False, "error": "找不到商店节点 (shop_hud.gd)"}
    if not slots:
        return {"ok": True, "selected": 0}

    def node_call(method: str, args: list[Any] | None = None) -> dict[str, Any]:
        return bridge.call("callnode", path=shop_path, method=method, args=args or [])

    # 必须先让商店界面构建好：界面没建时直接调 _set_mode 会让游戏访问冲突
    # 崩溃（实测 0xc0000005）。在城镇 open() 会真正打开界面；在关卡里
    # open() 不显示界面，但会把 _ui_built 置真，之后同样可以走出售流程。
    is_open = bridge.call("node", path=shop_path, prop="is_open").get("value") is True
    ui_built = bridge.call("node", path=shop_path, prop="_ui_built").get("value") is True
    we_opened = False
    if not is_open and not ui_built:
        node_call("open")
        for _ in range(30):
            time.sleep(0.15)
            if bridge.call("node", path=shop_path, prop="is_open").get("value") is True:
                is_open = True
                ui_built = True
                we_opened = True
                break
            if bridge.call("node", path=shop_path, prop="_ui_built").get("value") is True:
                ui_built = True
                break
        if not ui_built:
            return {"ok": False, "error": "商店界面没准备好（open 失败）"}

    try:
        was_buying = bridge.call("node", path=shop_path, prop="_buying").get("value")
        node_call("_set_mode", [False])          # 切到出售页
        node_call("_clear_sell_selection")
        for slot in slots:
            node_call("_select_sell", [int(slot)])
        selection = bridge.call("node", path=shop_path, prop="_sale_selection").get("value")
        if not isinstance(selection, dict) or not selection:
            node_call("_clear_sell_selection")
            return {"ok": False, "error": "商店没有选中任何物品", "selected": 0}
        selected = len(selection)
        node_call("_transact", [False])
        time.sleep(0.35)
        node_call("_transact", [False])
        time.sleep(0.45)
        left = bridge.call("node", path=shop_path, prop="_sale_selection").get("value")
        left_count = len(left) if isinstance(left, dict) else 0
        if left_count:
            node_call("_clear_sell_selection")
        # 恢复原来的买入/出售标签，免得下次玩家打开商店停在出售页
        if was_buying is True:
            node_call("_set_mode", [True])
        if left_count:
            return {"ok": False, "error": f"还有 {left_count} 件没有卖出",
                    "selected": selected - left_count}
        return {"ok": True, "selected": selected}
    finally:
        if we_opened:
            try:
                node_call("close")
            except BridgeError:
                pass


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
        saved_next = load_push_retry()
        self.next_push_at = saved_next if saved_next > time.time() else 0.0
        self.last_power = 0.0
        self._paused_notice = False
        self._boss_done = False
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
        self.last_sell = 0.0
        self.last_material_sell = 0.0
        self.sold_total = 0
        self._shop_path = ""
        self.last_storage_equip = 0.0
        self._storage_cmp_cache: dict[str, Any] = {}
        self._storage_equip_logged = ""
        self._storage_equip_trip = False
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
        self._claim_pending: dict[str, Any] | None = None
        self._dismantle_pending: dict[str, dict[str, Any]] = {}
        self._guild_sync_hold_until = 0.0
        self._museum_pending_until = 0.0
        self._museum_reserve_note = ""
        self._museum_hold_stage = False
        self._museum_home_at = 0.0
        self._smart_guard_logged: set[str] = set()
        self._equip_revert_blocked: set[str] = set()
        self._bench_max_logged = False

    # -- game lifecycle ---------------------------------------------------
    def supervise_game(self) -> None:
        running = game_running()
        STATE["game_running"] = running
        if running:
            self.dead_since = 0.0
            return
        now = time.time()
        if self.dead_since == 0.0:
            self.dead_since = now
            log_line("游戏进程不在了")
            return
        if now - self.dead_since < 8:
            return
        if not self.rules.get("auto_start_game"):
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

            if self.tick_auto_xp_bench(bridge, rules, status):
                STATE["bag"] = bridge.call("bag").get("items", [])
                return
            if self.tick_auto_gold_bench(bridge, rules, status):
                STATE["bag"] = bridge.call("bag").get("items", [])
                return

            # 先看公会契约：后面卖装备/分解/博物馆/推图都要用它的需求
            self.tick_guild(bridge, rules)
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
            if rules.get("auto_stage") and not selling_town and not equipping_town and not museum_hold:
                self.tick_stage(bridge, rules)
            if rules.get("auto_equip"):
                self.tick_equip(bridge, rules)
            if rules.get("auto_museum_upgrade"):
                self.tick_museum_upgrade(bridge, rules)
            self.tick_salvage(bridge, rules, status)
            STATE["bag"] = bridge.call("bag").get("items", [])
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
        now = time.time()
        if now - self.last_bench_check < 60:
            return False
        self.last_bench_check = now
        if not status.get("loaded"):
            return False
        try:
            br = bridge.call("boss_route")
            if br.get("in_route") or (br.get("available") or []):
                return False
        except BridgeError:
            return False
        level = int(status.get("level") or 1)
        power = float(status.get("power") or 0.0)
        # 满级（required_experience_for_level == 0）时采样永远是 0 经验，
        # 不要再反复启动经验重测子进程打断挂机
        try:
            need_next = int(bridge.call("call", method="required_experience_for_level",
                                        args=[level, 0]).get("result") or 0)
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
                if level >= int(meta.get("level", 0) or 0) + 2:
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
            self.bench_proc = subprocess.Popen(
                cmd, stdout=self._bench_fh, stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL, creationflags=flags)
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
        now = time.time()
        if now - self.last_gold_bench_check < 60:
            return False
        self.last_gold_bench_check = now
        if not status.get("loaded"):
            return False
        level = int(status.get("level") or 1)
        power = float(status.get("power") or 0.0)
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
                if level >= int(meta.get("level", 0) or 0) + 2:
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
            self.gold_bench_proc = subprocess.Popen(
                cmd, stdout=self._gold_bench_fh, stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL, creationflags=flags)
            log_line(f"{reason}：开始实测各关金币效率（约 3~5 分钟，详见 gold_bench_auto.log）")
        except Exception as exc:
            self.gold_bench_proc = None
            log_line(f"金币关实测启动失败：{exc}")

    def _status_power(self, bridge: Bridge) -> float:
        """游戏当前显示的总战力（与游戏内面板一致）。"""
        try:
            return float(bridge.call("status").get("power") or 0.0)
        except BridgeError:
            return 0.0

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
                    bridge.call("equip", index=old_slot, kind=kind)
                    time.sleep(1.0)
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

    def tick_equip_storage(self, bridge: Bridge, rules: dict[str, Any]) -> bool:
        """仓库里有更好装备时回城取出并换上；返回 True 表示这轮先别开局。"""
        now = time.time()
        interval = float(rules.get("storage_equip_interval_seconds", 60))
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
        if not upgrades:
            self._storage_equip_logged = ""
            self._storage_equip_trip = False
            return False
        best = upgrades[0]
        try:
            town = bridge.call("call", method="constellation_in_town").get("result") is True
        except BridgeError:
            return False
        if not town:
            if not self._storage_equip_trip:
                self._storage_equip_trip = True
                self._storage_equip_logged = best["id"]
                log_line(f"仓库发现提升装备 {best['name']}（+{best['delta']:.0f} 战力），回城取出换上")
                bridge.call("home")
            return True                  # 回城路上每轮都挡住推图，直到取出来换上
        self._storage_equip_trip = False
        status = bridge.call("status")
        free = int(status.get("bag_cap", 50)) - int(status.get("bag_used", 0))
        if free <= 0:
            if not _free_bag_slot(bridge):
                log_line("背包已满且腾不出格子，暂时无法取仓库里的提升装备")
                return True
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
        res = bridge.call("equip", index=slot, kind=best["kind"])
        time.sleep(1.0)
        eq_after = bridge.call("node", path="/root/HeroState", prop="equipment").get("value") or {}
        if str(eq_after.get(best["kind"], "")) == best["id"]:
            after_power = self._status_power(bridge)
            if before_power > 0 and after_power > 0 and after_power + 0.5 < before_power:
                self._revert_equip(bridge, str(best["kind"]), str(best["id"]),
                                   str(eq_before.get(best["kind"], "") or ""),
                                   before_power, after_power, "仓库自动装备")
            else:
                log_line(f"仓库自动装备 {best['kind']}: {eq_before.get(best['kind'], '-')} → {best['id']}"
                         f"（+{best['delta']:.0f}，总战力 {before_power:.0f}→{after_power:.0f}）")
            self._storage_equip_logged = ""
            self._storage_cmp_cache.clear()
        else:
            log_line(f"仓库装备切换未生效（{res.get('error') or '服务器未确认'}）")
        return True

    def tick_guild(self, bridge: Bridge, rules: dict[str, Any]) -> None:
        """公会契约自动领取 + 指定关卡任务自动前往 + Guild Seal 验证自动解。"""
        if not rules.get("auto_guild_claim", True) and not rules.get("auto_guild_task", True):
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
            # “击败固定关卡敌人”任务：species_kills/stage_kills + stage_only + stage
            mtype = str(mission.get("type") or "")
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

    def tick_stage(self, bridge: Bridge, rules: dict[str, Any]) -> None:
        st = bridge.call("stage")
        if not st.get("ok"):
            return
        STATE["stage"] = st
        cleared = int(st.get("highest_cleared", 0))
        active = int(st.get("active_level", 0))
        run_stage = int(st.get("run_stage", 0))
        running = bool(st.get("running"))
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

        safe = max(1, cleared)            # the stage we farm
        xp_stage = int(rules.get("xp_farm_stage", 0) or 0)
        if 0 < xp_stage <= cleared:
            farm = xp_stage               # xp-bench 选出的高效率刷经验关
        else:
            farm = safe
        frontier = cleared + 1             # the stage we push to
        if now < self._guild_sync_hold_until:
            return                         # 刚回城同步公会分解进度，先别急着再开打
        lock_stage = int(rules.get("lock_stage", 0) or 0)
        guild_stage = self.guild_task_stage if not lock_stage else 0
        gold_priority = bool(rules.get("gold_priority"))
        gold_stage = int(rules.get("gold_farm_stage", 0) or 0)
        gold_fallback = gold_stage if 0 < gold_stage <= cleared else farm

        # ---- 首领巡回（有可打的巡回就打巡回），但锁定关卡、公会指定关卡
        # 或刷金币优先模式不参加巡回：金币优先要稳定刷最优金币关
        if lock_stage or guild_stage or gold_priority:
            self._boss_pending = False
            self._boss_idle_since = 0.0
        else:
            br = bridge.call("boss_route")
            if br.get("ok"):
                available = br.get("available") or []
                if not available:
                    self._boss_done = False      # 巡回没了，下次再出现还能打
                    self._boss_pending = False
                elif br.get("in_route"):
                    STATE["boss_route"] = br
                    self._boss_pending = False
                    caption = str(br.get("caption", ""))
                    if caption != self._boss_caption:
                        self._boss_caption = caption
                        log_line(f"正在打首领巡回：{caption}")
                    # in_route 只是从 caption 文本猜出来的（"首领 X / Y"），巡回状态
                    # 残留时会一直为真而人根本没在打——那样这个分支会每轮 return，
                    # 推图彻底停摆。所以用真实战斗态做二次确认。
                    if running or active > 0:
                        self._boss_idle_since = 0.0
                        return
                    if self._boss_idle_since == 0.0:
                        self._boss_idle_since = now
                        return                      # 刚进巡回，先给游戏一点时间
                    if now - self._boss_idle_since < 30:
                        return
                    log_line(f"首领巡回没有真正开打（{caption}）-> 放弃本轮，继续推图")
                    self._boss_idle_since = 0.0
                    self._boss_caption = ""
                    self._boss_done = True           # 本轮不再尝试巡回
                    self._boss_try_at = now
                elif not self._boss_done and now - self._boss_try_at > 60:
                    self._boss_try_at = now
                    self._boss_done = True
                    self._boss_pending = True
                    bridge.call("boss_start")
                    log_line(f"发现首领巡回（{available}），优先挑战")
                    return
        if self._boss_pending:
            return          # 巡回正在启动，别去打扰

        # died three times on the frontier -> go back to farming, try later
        if self.defeats >= int(rules.get("defeat_back_after", 3)):
            self.defeats = 0
            self.pushing = False
            self.last_power = power
            self.next_push_at = now + float(rules.get("push_retry_minutes", 120)) * 60.0
            save_push_retry(self.next_push_at)
            bridge.call("auto", auto_advance=False, auto_repeat=True)
            fallback = gold_fallback if gold_priority else farm
            bridge.call("start_stage", stage=fallback)
            log_line(f"连续 {rules.get('defeat_back_after', 3)} 次阵亡 -> 回退关卡 {fallback} 挂机，"
                     f"{rules.get('push_retry_minutes', 120)} 分钟后再试推图")
            return

        # Where do we want to be?  After a defeat we stay on the safe stage
        # until the retry window is over; otherwise we push the frontier.
        if lock_stage:
            target = lock_stage
        elif guild_stage:
            # 公会契约指定了固定关卡击杀任务：优先去把它做完
            target = guild_stage
        elif gold_priority:
            # 刷金币优先：固定刷实测金币/小时最高的关卡，不推图/不巡回
            target = gold_fallback
        elif now < self.next_push_at:
            # 冷却期内留在挂机关（默认最高已通关；设了 xp_farm_stage 就刷
            # 经验效率最高的关）。这里不能要求 defeats > 0：卡关（打不动但
            # 没死）时阵亡数是 0，那样刚退回去下一轮又会被推回瓶颈关。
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
                        self.next_push_at = now + float(rules.get("push_retry_minutes", 120)) * 60.0
                        save_push_retry(self.next_push_at)
                        bridge.call("auto", auto_advance=False, auto_repeat=True)
                        bridge.call("start_stage", stage=farm)
                        return

        # 已经在打目标关就别动。除了 active_level，还要看 run_stage：
        # 切关后 active_level 要几秒才更新，光看它会导致每轮都重发
        # explore(target)，把正在进行的切换打断（实测在 44 关连续刷了 85 秒）。
        # run_stage 只用在一个时间窗内 —— 它不会随切关自动更新，放久了会把
        # 别的关卡（例如首领巡回的 43）误认成「已经在打 44」。
        just_requested = (run_stage == target and now - self._stage_requested_at < 20.0)
        if running and (active == target or just_requested):
            return

        # Nothing is running any more (the stage was cleared or we died) or
        # we are on the wrong stage -> move on.
        bridge.call("auto", auto_repeat=True, auto_advance=(target == frontier))
        res = bridge.call("start_stage", stage=target)
        self.last_push = now
        self._stage_requested_at = now
        if res.get("ok"):
            if target == frontier:
                self.pushing = True
                self.last_power = power
                log_line(f"推图：关卡 {target}（战力 {power:.0f}）")
            else:
                self.pushing = False
                log_line(f"挂机关卡 {target}")
        else:
            log_line(f"无法开始关卡 {target}：{res.get('error')}")

    def tick_equip(self, bridge: Bridge, rules: dict[str, Any]) -> None:
        gear = bridge.call("gear")
        if not gear.get("ok"):
            return
        STATE["gear"] = gear.get("gear", [])
        now = time.time()
        if now - self.last_equip < 30:
            return                      # do not spam the equip flow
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
                cand_raw0 = inst.get(str(pick.get("id")))
                if isinstance(cand_raw0, dict) and (bool(cand_raw0.get("sealed"))
                                                    or not bool(cand_raw0.get("revealed", True))):
                    continue              # 未鉴定的封印装备不能直接穿
                gain = float(pick.get("gain", 0.0) or 0.0)
                base = max(1.0, float(pick.get("equipped_power", 0.0) or 0.0))
                cur_raw = inst.get(str(eq.get(pick.get("kind"), "")))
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
                res = bridge.call("equip", index=slot, kind=pick["kind"])
                if not res.get("ok"):
                    log_line(f"自动装备 {pick['kind']} 失败：{res.get('error')}")
                    continue
                time.sleep(1.0)
                eq_after = bridge.call("node", path="/root/HeroState", prop="equipment").get("value") or {}
                after_power = self._status_power(bridge)
                if str(eq_after.get(pick["kind"], "")) != str(pick.get("id")):
                    log_line(f"自动装备 {pick['kind']} 未生效（服务器未确认）")
                    continue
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
        if not rules.get("equip_smart", True):
            return
        self.last_equip = now
        try:
            smart = smart_bag_upgrades(bridge, rules)
        except BridgeError:
            return
        for cand in smart:
            key = f"{cand.get('kind')}:{cand.get('id')}"
            if key in self._equip_revert_blocked:
                continue
            try:
                bag = bridge.call("bag").get("items") or []
            except BridgeError:
                return
            slot = next((int(x["slot"]) for x in bag
                         if str(x.get("id")) == str(cand.get("id"))), None)
            if slot is None:
                continue
            before_power = self._status_power(bridge)
            res = bridge.call("equip", index=slot, kind=cand["kind"])
            if not res.get("ok"):
                log_line(f"智能换装 {cand['kind']} 失败：{res.get('error')}")
                continue
            time.sleep(1.0)
            eq_after = bridge.call("node", path="/root/HeroState", prop="equipment").get("value") or {}
            after_power = self._status_power(bridge)
            if str(eq_after.get(cand["kind"], "")) != str(cand.get("id")):
                log_line(f"智能换装 {cand['kind']} 未生效（服务器未确认）")
                continue
            if before_power > 0 and after_power > 0 and after_power + 0.5 < before_power:
                self._revert_equip(bridge, str(cand["kind"]), str(cand["id"]),
                                   str(cand.get("equipped_id") or ""),
                                   before_power, after_power, "智能换装")
                continue
            log_line(f"智能换装 {cand['kind']}: {cand['equipped_id']} -> {cand['id']}"
                     f"（{cand['name']}，战力 {cand['delta']:+.0f}，"
                     f"总战力 {before_power:.0f}→{after_power:.0f}；{cand['note']}）")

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
                log_line("博物馆当前没有可直接捐赠的展品（事件物品/强化等级不足），无法预留")
            return False
        if need > 0:
            ordered = sorted(feasible, key=lambda f: len(f.get("items") or []))
            targets = ordered[:min(need, len(ordered))]
            self._museum_reserve_note = f"guild:{need}"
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
            self._museum_reserve_note = f"light:{len(targets)}"
        else:
            self._museum_hold_stage = False
            return False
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
        for row in targets:
            oid = str(row.get("id") or "")
            if not oid:
                continue
            res = bridge.call("museum_light", order_id=oid)
            got_lit = False
            for r in res.get("lit", []):
                got_lit = True
                lit += 1
                log_line(f"博物馆点亮 {r.get('order')}，消耗 {r.get('items')}")
            errs = res.get("errors", [])
            for r in errs:
                log_line(f"博物馆点亮失败 {r.get('order')}：{r.get('error')}")
            if errs and not got_lit:
                break           # 服务器/在线动作未就绪，下一轮再试，别连续刷失败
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
        normal_slots: list[int] = []
        if occ_fire:
            remain_limit = max(0, limit - len(guild_slots))
            if remain_limit:
                data = bridge.call("candidates")
                cands = data.get("candidates", [])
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
        if not STATE.get("paused"):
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
<title>Mini Legends Idle 挂机助手</title>
<style>
:root{--bg:#0e1116;--card:#161b22;--line:#232a33;--fg:#e6edf3;--dim:#8b949e;
--ok:#3fb950;--warn:#d29922;--bad:#f85149;--accent:#58a6ff}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font:13px/1.5 "Microsoft YaHei",system-ui,sans-serif}
header{display:flex;align-items:center;gap:16px;padding:10px 16px;background:var(--card);
border-bottom:1px solid var(--line);position:sticky;top:0;z-index:5}
header h1{font-size:15px;margin:0;font-weight:600}
.badge{padding:2px 9px;border-radius:11px;font-size:12px;border:1px solid var(--line)}
.badge.on{background:rgba(63,185,80,.15);color:var(--ok);border-color:rgba(63,185,80,.4)}
.badge.off{background:rgba(248,81,73,.12);color:var(--bad);border-color:rgba(248,81,73,.35)}
.badge.wait{background:rgba(210,153,34,.12);color:var(--warn);border-color:rgba(210,153,34,.35)}
main{display:grid;grid-template-columns:1fr 340px;gap:14px;padding:14px}
.card{background:var(--card);border:1px solid var(--line);border-radius:9px;padding:12px;margin-bottom:14px}
.card h2{font-size:13px;margin:0 0 10px;color:var(--dim);font-weight:600;text-transform:none}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(84px,1fr));gap:5px}
.slot{background:#11161d;border:1px solid var(--line);border-radius:5px;padding:5px 6px;font-size:11px;
overflow:hidden;position:relative}
.slot.empty{opacity:.35}
.slot .nm{font-size:10px;color:var(--dim);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.pick{user-select:all;-webkit-user-select:all;cursor:copy}
.slot .id{font-size:9px;color:#6e7681}
.r0{border-left:3px solid #8b949e}.r1{border-left:3px solid #3fb950}
.r2{border-left:3px solid #58a6ff}.r3{border-left:3px solid #bc8cff}
.r4{border-left:3px solid #d29922}.r5{border-left:3px solid #f85149}
.bar{height:8px;background:#11161d;border-radius:4px;overflow:hidden;border:1px solid var(--line)}
.bar>i{display:block;height:100%;background:linear-gradient(90deg,#3fb950,#d29922 70%,#f85149)}
.kv{display:flex;justify-content:space-between;padding:3px 0;border-bottom:1px dashed #20262e}
.kv span:first-child{color:var(--dim)}
table{width:100%;border-collapse:collapse}
td,th{padding:4px 6px;text-align:left;border-bottom:1px solid #20262e}
th{color:var(--dim);font-weight:600}
button{background:#21262d;color:var(--fg);border:1px solid var(--line);border-radius:6px;
padding:5px 10px;cursor:pointer;font-size:12px}
button:hover{background:#2d333b;border-color:#3d444d}
button.p{background:rgba(88,166,255,.15);border-color:rgba(88,166,255,.4);color:var(--accent)}
button.ok{background:rgba(63,185,80,.18);border-color:rgba(63,185,80,.5);color:var(--ok)}
button.warn{background:rgba(210,153,34,.15);border-color:rgba(210,153,34,.45);color:var(--warn)}
.row{display:flex;gap:7px;flex-wrap:wrap;margin-bottom:9px}
label.sw{display:flex;align-items:center;gap:5px;cursor:pointer;font-size:12px}
input[type=number],select{background:#0d1117;color:var(--fg);border:1px solid var(--line);
border-radius:5px;padding:3px 5px;width:78px;font-size:12px}
select{width:auto}
.log{font-family:Consolas,monospace;font-size:11px;height:340px;overflow:auto;
background:#0d1117;border:1px solid var(--line);border-radius:6px;padding:8px;white-space:pre-wrap}
.log div{color:#9fb0c0}.log div:last-child{color:var(--fg)}
.hint{color:var(--dim);font-size:11px}
</style></head><body>
<header>
  <h1>Mini Legends Idle 挂机助手</h1>
  <span class="badge" id="b-game">游戏 -</span>
  <span class="badge" id="b-link">bridge -</span>
  <span class="badge" id="b-auto">自动化 -</span>
  <span class="badge" id="b-stage">关卡 -</span>
  <span class="badge" id="b-occ">占用 -</span>
  <span class="hint" id="clock"></span>
</header>
<main>
<div>
  <div class="card">
    <h2>背包 / 仓库占用</h2>
    <div class="bar"><i id="occbar" style="width:0%"></i></div>
    <div style="margin-top:9px" id="stats"></div>
  </div>
  <div class="card">
    <h2>装备与战力</h2>
    <table><thead><tr><th>部位</th><th>当前装备</th><th>当前战力</th><th>更优装备</th><th>预计战力</th><th>提升</th></tr></thead>
    <tbody id="gear"></tbody></table>
  </div>
  <div class="card">
    <h2>博物馆</h2>
    <div id="museum"></div>
  </div>
  <div class="card">
    <h2>背包物品 <span class="hint" id="bagcount"></span></h2>
    <div class="grid" id="bag"></div>
  </div>
</div>
<div>
  <div class="card">
    <h2>自动化</h2>
    <div class="row">
      <label class="sw"><input type="checkbox" id="auto_equip"> 自动换装</label>
      <label class="sw"><input type="checkbox" id="auto_stage"> 推图/回退</label>
      <label class="sw"><input type="checkbox" id="auto_enter"> 自动进世界</label>
      <label class="sw"><input type="checkbox" id="auto_start_game"> 自动启游戏</label>
      <label class="sw"><input type="checkbox" id="respect_loot_filter"> 遵守游戏筛选</label>
    </div>
    <div class="row">
      <button id="btn-gold" class="warn" onclick="toggleGoldMode()">💰 刷金币优先</button>
      <span class="hint" id="gold-hint"></span>
    </div>
    <div class="row">
      <label class="sw">分解上限
        <select id="rarity_cap">
          <option>Common</option><option>Uncommon</option><option>Rare</option>
          <option>Epic</option><option>Legendary</option><option>Excellent</option></select></label>
      <label class="sw">保留
        <select id="keep_rarity">
          <option>Epic</option><option>Legendary</option><option>Excellent</option></select></label>
    </div>
    <div class="row">
      <label class="sw">占用阈值 <input type="number" id="occupancy_threshold" step="0.05" min="0" max="1"></label>
      <label class="sw">每批 <input type="number" id="batch_size" min="1" max="50"></label>
      <label class="sw">阵亡 <input type="number" id="defeat_back_after" min="1" max="20"></label>
    </div>
    <div class="row">
      <label class="sw">触发
        <select id="trigger"><option value="occupancy">占用率</option>
        <option value="bag_full">背包满</option><option value="always">始终</option></select></label>
      <button class="p" onclick="act('save')">保存规则</button>
    </div>
    <div class="row">
      <button id="btn-pause" onclick="act('pause')">暂停自动化</button>
      <button onclick="act('resume')">继续</button>
      <button onclick="act('stop')">退出助手</button>
      <button class="p" onclick="act('salvage')">立即分解</button>
      <button onclick="act('enter')">进入世界</button>
      <button onclick="act('start_game')">启动游戏</button>
      <button onclick="act('equip')">立即换装</button>
    </div>
    <div class="row">
      <label class="sw">切关卡 <input type="number" id="set_stage" min="1" placeholder="关卡号"></label>
      <button onclick="act('set_stage')">切换</button>
      <button onclick="act('lock_stage')">锁定</button>
      <button onclick="act('unlock')">解锁</button>
    </div>
    <div class="hint" id="rules-hint"></div>
  </div>
  <div class="card">
    <h2>事件日志</h2>
    <div class="log" id="log"></div>
  </div>
  <div class="card">
    <h2>遇到问题？</h2>
    <div class="kv"><span>反馈 QQ 群</span><span class="pick">1140287927</span></div>
    <div class="hint">
      加群后请附上：助手版本、游戏版本（顶部状态栏）、你想做什么、实际发生了什么，
      以及 <code>%LOCALAPPDATA%\\MiniLegendsIdleAssistant\\data\\runtime\\assistant.log</code> 最后 20 行。
    </div>
  </div>
</div>
</main>
<script>
const RAR=['Common','Uncommon','Rare','Epic','Legendary','Excellent'];
const RI={Common:0,Uncommon:1,Rare:2,Epic:3,Legendary:4,Excellent:5};
let rules={}, lastLog='';
async function api(p,o){const r=await fetch(p,o);try{return await r.json()}catch(e){return{}}}
async function act(a){
  const body={action:a,rules:rules};
  if(a==='set_stage') body.stage=parseInt(document.getElementById('set_stage').value||'0');
  if(a==='lock_stage') body.stage=parseInt(document.getElementById('set_stage').value||'0');
  // reflect the click immediately, don't wait for the next poll
  if(a==='pause') setPaused(true);
  if(a==='resume') setPaused(false);
  const res=await api('/api/action',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
  if(res&&res.message) document.getElementById('rules-hint').textContent=res.message;
  refresh();
}
function setPaused(p){
  const pb=document.getElementById('btn-pause');
  if(pb){ pb.textContent = p?'▶ 继续挂机':'⏸ 暂停自动化'; pb.className = p?'ok':'p'; }
  const b=document.getElementById('b-auto');
  if(b){ b.className='badge '+(p?'wait':'on'); b.textContent = p?'已暂停':'自动化运行中'; }
}
async function toggleGoldMode(){
  const on=!(rules.gold_priority);
  const res=await api('/api/action',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action:'gold_priority',enabled:on})});
  if(res&&res.message) document.getElementById('rules-hint').textContent=res.message;
  refresh();
}
function badge(id,cls,txt){const e=document.getElementById(id);e.className='badge '+cls;e.textContent=txt;}
async function refresh(){
  const d=await api('/api/state');
  rules=d.rules||{};
  const st=d.status||{}, stage=d.stage||{};
  badge('b-game', d.game_running?'on':'off', d.game_running?'游戏运行中':'游戏未运行');
  badge('b-link', d.connected?'on':'wait', d.connected?'bridge 已连接':'bridge 未连接');
  badge('b-auto', d.paused?'wait':(d.automation?'on':'off'), d.paused?'已暂停':(d.automation?'自动化运行中':'自动化已暂停'));
  setPaused(!!d.paused);
  badge('b-stage','wait','关卡 '+ (stage.current||'-')+' / 已通 '+(stage.highest_cleared||'-'));
  const occ=(st.occupancy||0)*100;
  badge('b-occ', occ>= (rules.occupancy_threshold||0.8)*100?'bad':'on','占用 '+occ.toFixed(1)+'%');
  document.getElementById('occbar').style.width=Math.min(100,occ)+'%';
  const mat=d.materials||{};
  document.getElementById('stats').innerHTML=
    [['背包',(st.bag_used||0)+'/'+(st.bag_cap||0)],['仓库',(st.storage_used||0)+'/'+(st.storage_cap||0)],
     ['金币',st.gold||0],['实例',st.instances||0],
     ['锻造石',Object.entries(mat).map(([k,v])=>({common:'普通',uncommon:'优秀',rare:'稀有',epic:'史诗',legendary:'传说'}[k.replace('upgrade_stone_','').toLowerCase()]||k.replace('upgrade_stone_',''))+' '+v).join(' / ')||'-'],
     ['等级', (st.level||'—')],
     ['战力', st.power?Math.round(st.power):'—']]
    .map(([k,v])=>'<div class="kv"><span>'+k+'</span><span>'+v+'</span></div>').join('');
  document.getElementById('gear').innerHTML=(d.gear||[]).map(r=>{
    const c=r.candidate||{};
    const cur=r.equipped_id?((r.equipped_name||r.equipped_id)):'（空槽）';
    const cand=c.id?((c.name_cn||c.name||c.id)+' · '+(c.rarity_cn||c.rarity||'')):'已是最优';
    return '<tr><td>'+(r.kind_cn||r.kind)+'</td><td title="'+(r.equipped_id||'')+'">'+cur+'</td><td>'+Math.round(r.equipped_power||0)+'</td>'+
      '<td title="'+(c.id||'')+'">'+cand+'</td><td>'+(c.id?Math.round(c.power):'—')+'</td>'+
      '<td>'+(c.id?'+'+Math.round(r.gain):'—')+'</td></tr>'}).join('');
  const mz=d.museum||{};
  const mzTotal=mz.total||0, mzDone=mz.done||0;
  const mzPct=mzTotal?((mzDone/mzTotal)*100).toFixed(1):'0.0';
  const mzFeasible=(mz.feasible||[]);
  document.getElementById('museum').innerHTML=
    '<div class="kv"><span>展品总数</span><span>'+mzTotal+'</span></div>'+
    '<div class="kv"><span>已点亮</span><span>'+mzDone+'（'+mzPct+'%）</span></div>'+
    '<div class="kv"><span>现在能点亮</span><span>'+mzFeasible.length+'</span></div>'+
    '<div class="kv"><span>卡强化等级</span><span>'+(mz.blocked_by_upgrade||0)+'</span></div>'+
    '<div class="kv"><span>可点亮展品</span><span>'+(mzFeasible.slice(0,3).map(f=>f.name||f.id).join('、')||'—')+'</span></div>';
  const items=d.bag||[];
  document.getElementById('bagcount').textContent=items.length+' 件';
  document.getElementById('bag').innerHTML=items.map(it=>{
    const ri=RI[it.rarity]||0;
    const nm=it.name_cn||it.name||it.kind_cn||it.id;
    const sub=[it.kind_cn||'',it.rarity_cn||''].filter(Boolean).join(' · ');
    return '<div class="slot r'+ri+'" title="'+(it.id||'')+'"><div class="nm">'+nm+'</div><div class="id">'+sub+'</div></div>';
  }).join('');
  const ev=d.events||[];
  const txt=ev.join('\\n');
  if(txt!==lastLog){lastLog=txt;const l=document.getElementById('log');l.textContent=txt;l.scrollTop=l.scrollHeight;}
  for(const k of ['auto_equip','auto_stage','auto_enter','auto_start_game','respect_loot_filter']){
    const e=document.getElementById(k); if(e) e.checked=!!rules[k];
  }
  const gb=document.getElementById('btn-gold'), gh=document.getElementById('gold-hint');
  if(gb){ const on=!!rules.gold_priority; gb.textContent=on?'💰 刷金币优先：已开启':'💰 刷金币优先：关闭'; gb.className=on?'ok':'warn'; }
  if(gh){ gh.textContent=!!rules.gold_priority ? ('最优金币关：'+(rules.gold_farm_stage?rules.gold_farm_stage:'实测中…')) : ''; }
  for(const k of ['rarity_cap','keep_rarity','trigger','occupancy_threshold','batch_size','defeat_back_after']){
    const e=document.getElementById(k); if(e&&document.activeElement!==e) e.value=rules[k];
  }
  document.getElementById('clock').textContent=new Date().toLocaleTimeString();
}
setInterval(refresh,1000); refresh();
</script></body></html>
"""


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
        "rules": STATE.get("rules") or {},
        "connected": STATE.get("connected", False),
        "loaded": STATE.get("loaded", False),
        "paused": STATE.get("paused", False),
        "stop_requested": STATE.get("stop_requested", False),
        "game_running": STATE.get("game_running", False),
        "automation": STATE.get("automation", True),
        "restarts": STATE.get("restarts", 0),
        "status": status,
        "materials": status.get("materials") or {},
        "gear": STATE.get("gear") or [],
        "museum": STATE.get("museum") or {},
        "stage": STATE.get("stage") or {},
        "bag": STATE.get("bag") or [],
        "events": STATE.get("events") or [],
        "last_error": STATE.get("last_error", ""),
        "uptime": int(time.time() - STATE.get("started_at", time.time())),
    }


def panel_action(action: str, req: dict[str, Any], rules: dict[str, Any]) -> Any:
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
            log_line("刷金币优先：开启，自动实测最优刷金币关卡" if enabled else "刷金币优先：关闭，恢复正常挂机")
            return {"ok": True, "gold_priority": enabled,
                    "gold_farm_stage": int(rules.get("gold_farm_stage") or 0)}
        if action in ("pause", "resume"):
            paused = action == "pause"
            res = bridge.call("control", paused=paused)
            if paused:
                bridge.call("home")          # stop the auto combat as well
            mark_user_paused(paused)         # 防止经验重测子进程结束后擅自恢复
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
            for pick in picks:
                res = bridge.call("equip", index=pick["index"], kind=pick["kind"])
                done.append({"kind": pick["kind"], "ok": res.get("ok"), "error": res.get("error")})
                if res.get("ok"):
                    log_line(f"手动换装 {pick['kind']} -> {pick['id']} (+{pick['gain']:.0f})")
            return {"ok": True, "equipped": done}
        if action == "set_stage":
            stage = int(req.get("stage", 0))
            res = bridge.call("set_stage", stage=stage)
            if res.get("ok"):
                log_line(f"切到关卡 {stage}")
            return res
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
    """True when the shipped pck already carries our autoload entry."""
    marker = b"autoload/LiveSyncBridge"
    try:
        with open(pck_path(), "rb") as handle:
            while True:
                chunk = handle.read(8 * 1024 * 1024)
                if not chunk:
                    return False
                if marker in chunk:
                    return True
    except OSError:
        return False
    return False


def ensure_bridge() -> bool:
    """Inject the bridge if the current pack does not have it yet."""
    if bridge_installed():
        return True
    if game_running():
        log_line("游戏正在运行，无法注入 bridge")
        log_line("请完全退出游戏后重新启动助手（第一次使用才需要这一步）")
        return False
    log_line("检测到游戏资源包未注入，正在安装 bridge…")
    tool = find_pack_tool()
    if tool is not None:
        result = subprocess.run([str(tool)], capture_output=True, text=True)
    elif not getattr(sys, "frozen", False):
        result = subprocess.run([sys.executable, str(PATCH_SCRIPT)], capture_output=True, text=True)
    else:
        log_line("找不到 MLIPackTool.exe，无法自动注入")
        return False
    ok = bridge_installed()
    log_line("bridge 注入 " + ("成功" if ok else "失败"))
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

    stop = threading.Event()
    auto = Automation(rules)
    interval = float(rules.get("interval_seconds", 5))
    threading.Thread(target=automation_loop, args=(auto, stop, interval), daemon=True).start()

    opened = False
    try:
        import webview  # type: ignore
        webview.create_window("Mini Legends Idle 挂机助手", url, width=1360, height=900,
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
    try:
        webbrowser.open(url)
    except Exception:
        pass
    stop = threading.Event()
    auto = Automation(rules)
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
        result = subprocess.run([str(PACK_TOOL)], capture_output=True, text=True)
    else:
        result = subprocess.run([sys.executable, str(PATCH_SCRIPT)], capture_output=True, text=True)
    print(result.stdout[-2000:])
    if result.returncode != 0:
        print(result.stderr[-2000:])
        return result.returncode
    log_line("bridge 已注入")
    return 0


def cmd_uninstall(args: argparse.Namespace) -> int:
    pck = pck_path()
    backup = pck_backup()
    if not backup.exists():
        print(f"找不到原始备份 {backup}")
        return 1
    if getattr(sys, "frozen", False) and PACK_TOOL.exists():
        result = subprocess.run([str(PACK_TOOL), "--restore"], capture_output=True, text=True)
        print(result.stdout[-2000:])
        if result.returncode != 0:
            print(result.stderr[-2000:])
            return result.returncode
    else:
        import shutil
        if game_running():
            print("游戏还在运行，先关掉游戏再还原。")
            return 1
        shutil.copy2(backup, pck)
        print(f"已复制官方备份回 {pck}")
    try:
        same = pck.stat().st_size == backup.stat().st_size and \
            pck.read_bytes() == backup.read_bytes()
    except OSError:
        same = False
    if not same:
        print("还原未完成：当前 pck 与官方备份不一致（游戏是否还在运行？）")
        return 1
    log_line("已还原官方 pck")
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
                               args=[lvl0, 0]).get("result") or 0)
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
        status = bridge.call("status")
        level = int(status.get("level") or 1)
        lvl, exp = _bench_hero_xp(bridge)
        level = lvl
        need = int(bridge.call("call", method="required_experience_for_level",
                               args=[level, 0]).get("result") or 0) - exp

        if args.stages:
            stages: list[int] = []
            for tok in re.split(r"[\s,]+", str(args.stages).strip()):
                if tok.isdigit() and int(tok) not in stages:
                    stages.append(int(tok))
        else:
            stages = []
            for off in (0, 3, 7, 11, 15, 19, 23):
                s = highest - off
                if s >= 1 and s not in stages:
                    stages.append(s)
        seconds = max(5.0, float(args.seconds))
        print(f"角色 {level} 级，最高通关 {highest} 关；每个候选采样 {seconds:.0f} 秒。")
        if need > 0:
            print(f"升到 {level + 1} 级还差 {need} 经验。")
        bridge.call("control", paused=True)
        time.sleep(0.8)

        results: list[dict[str, Any]] = []
        for stage in stages:
            if stage > highest and highest > 0:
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
            for off in (0, 3, 7, 12, 17):
                s = highest - off
                if s >= 1 and s not in stages:
                    stages.append(s)
            xp_stage = int(rules.get("xp_farm_stage") or 0)
            if 0 < xp_stage <= highest and xp_stage not in stages:
                stages.append(xp_stage)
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
        # 已经有助手在后台跑时，双击 exe 直接把现有面板在浏览器里打开，
        # 不让用户觉得「点了没反应/没窗口」
        url = "http://127.0.0.1:8767/"
        try:
            import webbrowser
            webbrowser.open(url)
            print(f"已在浏览器打开现有面板：{url}")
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
