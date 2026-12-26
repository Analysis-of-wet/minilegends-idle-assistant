# 架构

## 三层

```
┌──────────────────────────────────────────────┐
│ mli_assistant.py                             │  策略 / 规则 / 面板 / 日志
│  · Automation.tick()  每 5 秒一轮             │  只有它知道「该不该动手」
│  · PanelHandler       HTTP + WebView2        │
└───────────────┬──────────────────────────────┘
                │ TCP 127.0.0.1:8766，一行 JSON 一个请求
┌───────────────▼──────────────────────────────┐
│ live_sync_bridge.gd（游戏内 autoload）        │  只做转发，不含策略
│  · 监听 TCP，解析 JSON，调方法，回 JSON       │
│  · 少量定时器：boss 巡回的 UI 流程、hold 键   │
└───────────────┬──────────────────────────────┘
                │ 直接调用
┌───────────────▼──────────────────────────────┐
│ 游戏自己的对象                                │
│  HeroState / adventure_flow / forge_service  │
│  adventure_map / SaveManager / DemoMarket    │
└──────────────────────────────────────────────┘
```

为什么这样分：游戏更新时坏的通常是「哪一层」。策略问题改 Python，接口变了补
GDScript 入口，两边互不影响。

## pck 注入

Godot 4 的 `.pck` 结构：

```
"GDPC" | pack_ver | engine_ver(3×u32) | flags | file_base(u64) | 保留 64B | file_count
然后每条目：path_len | path(4 字节对齐) | offset(u64) | size(u64) | md5(16) | flags
文件数据从 file_base + offset 开始
```

注入做两件事：

1. **`project.binary`** 里插入一条属性：`autoload/LiveSyncBridge = *res://live_sync_bridge.gd`，
   紧跟在已有 autoload 之后（其余字节不动）
2. **追加两个文件条目**：`live_sync_bridge.gd` 与 `live_sync_bridge.gd.remap`（内容是
   `[remap] path="res://live_sync_bridge.gd"`，让引擎把 `.gd` 当脚本加载）

关键点：

- 原有文件**保持各自偏移**，只在末尾追加，所以不用重算任何 offset
- 表变长导致 `file_base` 后移，所有数据要整体平移 `新表长 - 旧表长` 字节
- 重建后逐条校验 md5，并确认除 `project.binary` 外每个原始文件逐字节一致
- `MiniLegendsIdle.pck.bak` 是官方原版备份。**当前 pck 不是注入版**时（游戏更新过），
  先把当前 pck 刷新成备份再注入——避免拿旧备份重建把游戏降级
- **build 27679247 起**（2026-12-26）目录与每个文件都改为 AES-256-CFB 加密
  （格式：`md5(16) | plain_len(u64) | iv(16) | ciphertext`，目录同样加密）；
  密钥不写死，扫描 `MiniLegendsIdle.exe` 的 `.data` 段自动定位（可用 `MLI_PCK_KEY`
  环境变量覆盖）。修改后的 `project.binary` 与新增的 bridge 文件按同一格式加密写回
- 同一版本 exe 在 `setup` 里校验 `SHA-256(MiniLegendsIdle.pck)` 是否等于编译进去的
  构建哈希（该哈希也用于 `X-Client-Proof` 的 `content_sha256`）。工具不改哈希值，
  只把“校验失败 -> 报 content does not match 并退出”的 6 字节条件跳转替换成 NOP；
  原 exe 备份为 `MiniLegendsIdle.exe.bak`，`--restore` 同时还原 pck 与 exe

## bridge 协议

一行一个 JSON，请求带 `cmd`，响应里 `ok` 表示成功：

```json
{"cmd": "status"}
{"ok": true, "loaded": true, "bag_used": 26, "bag_cap": 50, "level": 47, "power": 10354, ...}
```

主要命令：`ping` `status` `bag` `storage` `gear` `equip` `trade` `salvage`
`stage` `start_stage` `boss_route` `boss_start` `auto` `control` `museum_scan`
`clean` 系列，以及调试用的 `props` `tree` `node` `call` `callnode` `scriptmethods`。

`props` 能读出 autoload 的全部脚本变量——排查时特别有用，因为
`get_property_list()` **不包含**普通脚本变量，但 `Object.get(name)` 是可以拿到的。

## 用到的游戏 API（0.3.23 实测）

| 用途 | 调用 |
| --- | --- |
| 战力对比 | `HeroState.combat_power_comparison(effective_item_view(item), combat_power_context())` |
| 空槽评分 | `HeroState.combat_power_details(item, slot)` |
| 换装 | `HeroState.equip(index, slot)`（**异步**，等服务器确认后 `equipment` 才会出现新槽） |
| 合法性 | `meets_equipment_level(n)` / `can_equip_accessory(item, slot)` |
| 分解 | `forge_service.dismantle_quote(...)` + `HeroState` 分解入口 |
| 关卡 | `adventure_flow.explore(id, repeat)` / `_set_auto_advance` / `return_home` |
| 首领巡回 | `adventure_map._available_boss_route()` / `flow.boss_route_caption()` |
| 博物馆 | `HeroState.museum_candidate_context()` / `museum_candidates()` |
| 本地化 | 任意 `Node.tr()`（物品名、槽位、稀有度） |
| 可交易判定 | `res://ui/inventory/trade_status.gd` 的 `caption(item)` |

## 踩过的坑

这些是花时间换来的，写下来免得重犯：

- `item_combat_power(原始实例)` 返回**假数字**（某武器显示 +23，真实 −12）。必须走
  `effective_item_view()` 让游戏自己算。
- `equipment` 字典只列**已装备**的槽。只按它遍历，新开的首饰槽永远扫不到。
- `equip()` 返回 `true` 不等于已生效，服务器确认有延迟。
- `combat_power_comparison` 对首饰会算出偏大的假值（10012 vs 真实 8003），首饰要用
  `combat_power_details(item, slot)`。
- `get_property_list()` 不含脚本变量，但 `Object.get("field")` 能拿到。
- `press_button()` 这类全局按文本点按钮很危险：曾因误触顶开背包 HUD 导致崩溃，现在只
  保留定向的弹窗关闭。
- 从 autoload 调 `forge_auto_upgrade.present()+_start()` 会**直接把游戏搞崩**。
- 游戏只有 `crash-*.txt` 和 `logs/native/native-*.txt` 两套诊断报告，清错地方等于没清。
- `boss_route_caption()` 文本里的 "首领 1 / 1" 不代表真的在打，要配合真实战斗态判断。
