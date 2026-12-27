# 功能说明（FEATURES）

本文档逐项说明 **Mini Legends Idle 挂机助手** 的全部功能、触发条件、行为边界与相关配置。
更简短的介绍见根目录 [`README.md`](../README.md)，实现原理见 [`ARCHITECTURE.md`](ARCHITECTURE.md)，
排障方法见 [`TROUBLESHOOTING.md`](TROUBLESHOOTING.md)。

> 风险提示：本项目通过修改游戏资源包（`MiniLegendsIdle.pck`）注入一个只读转发的 Godot autoload，
> 仅调用游戏自身方法，**不模拟鼠标键盘、不改数值/内存/存档**。修改游戏资源包可能违反游戏 EULA，
> 也可能在游戏更新后失效或导致游戏崩溃。仅供学习 Godot 结构与单机自用，风险自负。

---

## 1. 设计与安全原则

- **注入式，不碰鼠标**：所有操作都通过游戏内 `live_sync_bridge.gd`（autoload）直接调用游戏自己的
  `HeroState` / `adventure_flow` / `forge_service` / 商店 HUD 等方法完成；不抢鼠标、不模拟按键
  （游戏内 F6/F7 仍可人工接管）。
- **不改数值**：不写内存、不改金币/属性/掉落、不改存档；所有买卖/分解/换装/推图都走游戏原本的
  服务端流程，结果以服务器确认为准。
- **不碰受保护物品**：传奇（`Legendary`）及以上永不分解；可交易/市场物品不自动穿戴也不拆；
  锁定、未鉴定/封印、强化/精炼过的装备不清理；博物馆需要保留的物品不卖不拆。
- **单实例运行**：同一时间只允许一个助手驱动游戏（命名互斥体），避免多实例互相抢关卡导致角色反复重开。
- **本地闭环**：助手只连本机 `127.0.0.1:8766`（游戏内 bridge）与 `127.0.0.1:8767`（面板），
  不向任何远端上报数据；规则、日志、诊断副本都在本机 `%LOCALAPPDATA%\MiniLegendsIdleAssistant\`。

---

## 2. 启动、注入与运行方式

### 2.1 打包版（推荐）

- 发布包只从 [GitHub Releases](https://github.com/Analysis-of-wet/minilegends-idle-assistant/releases)
  下载；每个版本带 `MLIAssistant-<版本>.zip`、`.zip.sha256` 与 `SHA256SUMS.txt`，解压前先比对
  SHA-256（PowerShell `Get-FileHash` 或 `certutil -hashfile`），详见 README「下载与完整性校验」。
- 解压后双击 `MLIAssistant.exe`：无控制台窗口，直接打开原生桌面窗口「Mini Legends Idle 挂机助手」。
- 首次运行会自动查找游戏目录、备份并注入 bridge、通过 Steam 启动游戏、进入世界并打开面板；
  重复双击会把已有窗口提到前台，不再弹浏览器。
- 关掉面板窗口等于退出助手（游戏本身继续运行）。
- 运行日志：`%LOCALAPPDATA%\MiniLegendsIdleAssistant\data\runtime\assistant.log`。

### 2.2 源码运行

- 需要 Python 3.10+；运行本身只用标准库；内嵌原生窗口需要 `pywebview`。
- `python mli_assistant.py doctor` 自检；`python mli_assistant.py run` 启动挂机 + 面板；
  `python mli_assistant.py install` 注入 bridge（需先退出游戏）；`uninstall` 还原官方 pck。

### 2.3 注入与自动重注入

- 往 `project.binary` 的属性表插入 `autoload/LiveSyncBridge`，追加 `live_sync_bridge.gd` 与其
  `.remap`；其余游戏文件逐字节保持原样，重建后校验 md5。
- 官方原版备份为 `MiniLegendsIdle.pck.bak`。**Steam 更新覆盖 pck 后**：助手会在启动游戏前以及
  运行中发现 bridge 连不上时检查 pck 是否仍是注入版；如果发现变回原版，会自动结束游戏、刷新官方
  备份并重新注入 bridge 再启动游戏，不需要人工处理。
- 支持 `--game-dir` 或环境变量 `MLI_GAME_DIR` 手动指定游戏目录。

### 2.4 游戏内接管

- **F7**：暂停 / 继续自动化（暂停期间助手会停止开新关卡并回城待命；面板也会保持实时刷新，只是不再操作游戏）。
- **F6**：停止助手并让角色回城、关闭自动重复。
- 面板顶部按钮：暂停自动化 / 继续、进入世界、退出助手。

---

## 3. 实时面板

面板为本地 HTTP 页面（`http://127.0.0.1:8767/`），打包版默认用 pywebview 原生窗口显示；
每秒刷新一次。支持 URL 锚点直达页签，例如 `#gear` 打开「背包与仓库」。

### 3.1 顶部状态栏

- 状态胶囊：游戏运行中 / 未运行、bridge 已连接 / 未连接、自动化运行中 / 已暂停 / 已暂停（用户手动暂停）、
  当前关卡 / 已通关卡数、占用率（超过阈值变红）、金币。
- 按钮：暂停自动化 / 继续自动化（立即生效，且会中止正在进行的经验/金币关重测子进程）、进入世界、退出助手。

### 3.2 概览页

- 指标卡片：角色等级、总战力、金币、背包占用/容量、仓库占用/容量、占用率（及阈值）、当前关卡与最高已通、
  运行时长。
- 「占用与材料」卡片：占用进度条 + 背包/仓库占用数；**锻造石统计**按背包+仓库真实堆叠求和，
  包含 Steam 来源堆叠与全部 5 档（普通/罕见/稀有/史诗/传奇），与游戏内实际数量一致；
  「物品总数」= 背包 + 仓库 + 已装备，排除游戏 `item_instances` 中已分解/已消耗的残留记录。
- 快捷策略按钮：自动狩猎、刷金币优先（开关 + 自动实测最优金币关）、自动博物馆、锁定当前关卡 / 清理锁定；
  支持输入关卡号直接切换。
- 「装备与战力」表：各部位当前装备、战力、是否有更优候选及预计提升。
- 右上快捷按钮：立即换装、立即分解、启动游戏、保存规则。

### 3.3 自动化设置页

- **功能开关卡片**（点击即保存生效）：
  自动推图 / 回退、自动换装（背包）、自动换装（仓库）、智能换装、自动飞升、自动狩猎、自动切换难度、
  自动经验关重测、自动出售装备、**自动清理仓库旧装备**、出售多余锻造石、公会契约自动领取、
  公会任务自动前往、公会能力自动升级、邮箱定时领取、成就称号自动领取、自动博物馆点亮、博物馆自动强化、
  遵守游戏筛选、自动进入世界、自动启动游戏。
- 「关卡与推图」：锁定关卡、经验挂机关（0=最高已通）、金币挂机关、连续阵亡回退次数、推图冷却分钟、
  战力提升提前重试百分比、卡关判定分钟、每次经验/金币实测秒数；切关卡 / 锁定 / 解锁按钮。
- 「分解与出售」：自动分解上限（稀有度）、保留档（该档及以上不拆）、触发方式（占用率阈值/背包满/始终）、
  占用率阈值、每批分解件数、自动出售到哪一档、出售检查间隔；保留普通/罕见/稀有锻造石数量、
  换装最小战力提升、智能换装容差。
- 「定时与其它」：公会升级间隔、邮箱间隔、成就检查间隔、博物馆预留展品数等。

### 3.4 背包与仓库页

- 实时背包列表（50 件）与仓库列表（120 件），按当前顺序展示全部物品卡片。
- 物品卡片使用**游戏内真实贴图**：装备来自游戏 `assets/ui/backpack_gear/page_0..4.webp` 图集 + `tiles.json`
  映射；材料/宝石来自游戏内 `item_thumbnail` 导出合成了 `material_sheet.webp` + `material_tiles.json`；
  未收录材料回退到游戏稀有度方块图 `material_rarity.webp`。小号正方形图标（34px）+ 名称/部位/稀有度/等级。
- 支持悬浮查看物品 id/名称；不显示装备战力表（战力对比留在概览页）。

### 3.5 博物馆 · 狩猎页

- 博物馆：展品总数、已点亮（含百分比）、当前可点亮数、卡强化等级数、可点亮展品中文名预览。
- 自动狩猎：当前目标物种（游戏图鉴英文物种名 + 中文显示）、离升阶还差几只、目标关卡、自动狩猎开关状态。

### 3.6 成就页

- 概览指标：已领取称号 / 总数、当前可领取数、称号加成总计、Steam 成就完成数。
- 可领取称号：列出当前已达成但未领取的称号（中文名、分组、达成要求、加成），显示领取中状态。
- 进行中：进度最接近达成的成就（名称、分组、达成要求、当前/目标与进度条）。
- 称号分组与 Steam 成就列表：英雄 / 战役 / 地狱深坑 / 收藏 四组领取进度；33 个 Steam 成就完成状态与描述。
- 顶部「立即检查并领取」按钮：无视自动检查间隔立刻同步并领取当前可领称号。

### 3.7 日志页与反馈页

- 日志：显示最近事件日志，支持关键词过滤；成功 / 失败 / 狩猎等类型着色。
- 反馈页：版本、规则文件与日志路径、常见问题入口等。

### 3.8 暂停时也保持实时

- 以前暂停后主循环提前返回，面板会停在暂停前的占用/金币甚至空白；现在暂停期间仍会刷新状态、
  关卡、背包/仓库列表与锻造石统计（只是不动游戏）。

---

## 4. 自动出售与仓库整理

### 4.1 自动出售装备（`auto_sell`）

- 稀有度不高于 `sell_rarity`（默认 `Common`）的装备卖给商店换金币；背包物品随时卖，仓库物品需在城镇
  取出后卖（取出间隔约 0.8s，防连续快速操作崩溃）。
- 跳过：锁定、可交易/市场物品、博物馆当前预留的物品、Steam 来源（本地商店卖不掉）、公会任务需要的装备。
- 金币由游戏自身的 gold-receipts 结算，会在下次开始/结算关卡时入账。

### 4.2 出售多余锻造石（`auto_sell_excess_materials`）

- 背包快满（使用到容量 − 2 格）时，把超出保留量的本地锻造石整组/部分卖给商店腾格子；
  保留量由 `material_keep_common` / `material_keep_uncommon` / `material_keep_rare` 控制。
- 只卖本地来源（`economy_origin != server_steam`）；Steam 绑定材料本地卖不掉，自动跳过。
- 失败按模板记入本次排除，避免同一种石头死循环。

### 4.3 自动清理仓库旧装备（`auto_clean_storage`，默认开）

- **触发**：占用率达到阈值（与分解共用 `trigger` / `occupancy_threshold`，默认 80%），且仓库里存在
  「可清理目标」：装备类、稀有度 ≤ `rarity_cap` 且低于 `keep_rarity`（默认即 `Uncommon` 及以下）、
  非锁定、非博物馆预留、非 Steam 来源、未强化/精炼、未鉴定/封印。
- **原因**：游戏仓库没有分解/出售入口，商店也只收背包物品；仓库满时只能回城把旧装备取到背包再卖给商店。
- **流程**：自动回城（`home`）→ 确认已在城镇且不在关卡场景中 → 必要时先整组卖掉本地锻造石腾出最多 8 个
  背包空位（优先普通锻造石；卖出的装备会使空位恢复，可循环使用）→ 每批取出最多 8 件卖出 → 每次回城
  最多处理 24 件 → 完成或达到上限后让角色回关卡继续挂机；占用率降到阈值以下自动暂停清理。
- **安全护栏**：
  - 刚切关/刚开局 30 秒内绝不动仓库和商店；关卡场景尚未切换完（`active_level > 0` 或城镇标记未稳定）也不动；
  - 城镇中会等待 1.2 秒二次确认场景稳定后才操作；取出仓库物品间隔放慢到 1.1 秒
    （实测在关卡切换加载期间操作仓库/商店会导致游戏主线程卡死后 0xc0000005 崩溃）；
  - 取出失败会记入本进程跳过名单；取出后不在背包立即停止避免丢物品；商店不收的会尝试存回仓库并跳过；
  - 打扫受保护装备规则见上，Epic 及以上永远不碰。

---

## 5. 自动分解（`trigger` / `rarity_cap` / `keep_rarity` / `batch_size`）

- 触发方式：`occupancy`（占用率达到 `occupancy_threshold`，默认 0.8）、`bag_full`（背包满）、`always`。
- 分解对象：背包内稀有度 ≤ `rarity_cap`（默认 `Common`）且低于 `keep_rarity`（默认 `Epic`，该档及以上永不分解）
  的未穿戴装备；`respect_loot_filter=true` 时只分解游戏战利品筛选为「分解」的物品。
- 跳过：锁定、可交易/市场物品、未鉴定/封印、强化或精炼过的、博物馆预留（已开始/可捐赠/公会捐赠任务需要）、
  公会分解任务需要的装备、Steam 来源装备（本地分解返回 `invalid`，需要游戏内走服务器流程）。
- 每次最多分解 `batch_size` 件；分解结果状态不是 `dismantled` 时不记公会进度、不刷屏，
  公会分解契约的本地预期记账只在真正成功后进行（仍会在回城同步进度时等待服务器确认）。

---

## 6. 自动换装（`auto_equip` / `auto_equip_storage` / `equip_smart`）

- **背包换装**：用游戏自己的 `combat_power_comparison(effective_item_view(item), combat_power_context())`
  判定是否更强；空槽用 `combat_power_details(item, slot)` 评分；只有收益 > `equip_min_gain` 才换。
- **仓库换装**：`auto_equip_storage` 开启时每 `storage_equip_interval_seconds`（默认 60s）扫描仓库中
  可提升战力的装备，需要时自动回城取出并换上（背包满时会先尝试腾格子；腾不出则暂时跳过）。
- **智能换装（DPS/EHP 全属性评估）**：`equip_smart` 开启时，以 `permanent_stats_for(effective_item_view 视图)`
  重算每件候选换装后的完整总属性，估算 DPS 与 EHP 并加权评分（默认 DPS 0.75 / EHP 0.25）。
  - 伤害：普攻（伤害×攻速×暴击期望×目标血量阶段倍率×破甲）、旋风斩二段命中
    （实测一次施放约 1.933×单段倍率）、冷却缩减、Empowerment 平均增益；
    星座被动计入战争王冠、重击律动、蓄势之力与流血持续伤害（约 0.75×有效伤害）。
  - 生存：游戏 `defense_curve` 防御曲线、减伤乘算、闪避上限 40%、护盾/回复/
    Life Bastion 与 Last Breath。
  - 门槛：综合评分至少 +`equip_eval_min_score_gain_pct`（1%），DPS 比例 ≥ `equip_eval_min_dps_ratio`
    （0.98），EHP 比例 ≥ `equip_eval_min_ehp_ratio`（0.85）；换装后不因纸面战力下降回退。
  - 后台线程扫描（每 `equip_eval_interval_seconds` 60s 或换装后重扫），面板可调权重/门槛/间隔；
    CLI `equip-eval` 可查看当前预测与全部候选（训练假人校验见 CHANGELOG v0.4.25）。
- **传统战力换装**：`equip_smart=false` 时退回 `combat_power_comparison` / `combat_power_details`
  纸面战力判定；换装后若总战力下降会换回旧装备（原防回退逻辑）；连续 2 次未生效候选暂停 30 分钟。
- 槽位支持：基础部位 + 双耳环（`earring_1/2`）+ 双戒指（`ring_1/2`）+ 翅膀等游戏出现过的槽位。
- 跳过：可交易/市场物品、未鉴定/封印装备、职业或等级不满足的装备。

---

## 7. 关卡推进、难度与挂机策略

### 7.1 基础推图（`auto_stage`）

- 当前难度已通 N 关时，目标为下一关（N+1，最高 107）；通关后自动继续。
- 连续阵亡 `defeat_back_after`（默认 3）次 → 回退到挂机关卡（最高已通关 / 经验关），
  进入 `push_retry_minutes`（默认 120 分钟）冷却后再试；期间阵亡计数清零。
- **卡关判定**：`push_stall_minutes`（默认 3 分钟）内击杀数不增长（打不动怪）→ 同样回退并进入冷却。
- **战力提升提前重试**：冷却期内如果战力比上次推图时上涨 ≥ `push_retry_power_gain`（默认 3%），
  立刻提前再试推图；**即使开着「刷金币优先」也会先试推一次新关卡**，打赢/打不动/阵亡后再按模式回到金币关。
- 支持手动 `lock_stage`（锁定关卡优先于其它目标）、公会击杀任务指定关卡（`guild_task_stage`）。
- `not run_stage` 等状态防抖：切关后 20 秒内不重复发开打请求，避免打断正在加载的关卡。
- 107 关为当前难度最后一关：通关 107 后不再尝试 108，在最高关挂机等待更高难度解锁。

### 7.2 首领巡回

- 地图上有可用首领巡回（`boss_route.available` 非空）时优先走游戏自己的「Start route」流程；
- 长时间没有真实战斗（`active_level`/`running` 不符）会自动放弃本轮并回到推图；
  剩余首领变化时允许继续打完剩余轮次；锁定关卡、公会指定关卡、金币优先模式期间不参加巡回；
- 开启自动经验关重测时，正在巡回会让路，避免打断。

### 7.3 自动切换难度（`auto_difficulty`，默认开）

- 难度解锁条件由游戏决定（`difficulty_unlocked(i)` / `can_enter_difficulty(i)` / `can_change_difficulty()`）；
  当前难度已通关 107 且更高难度已解锁可进入时，自动在城镇调用 `HeroState.select_difficulty(target)` 切换。
- **难度变化自动适配**：检测到难度变化（如 0→1）后自动清理旧难度缓存——清空 `xp_farm_stage` /
  `gold_farm_stage`、重置推图冷却 `push_retry`、首领/狩猎缓存、重测失败冷却；若当时开着「刷金币优先」会先
  自动关闭（新难度奖励更高，先正常推新难度，可在面板重新开启）。
- 新难度关卡逐关解锁（与初始难度一致，以地图 `nodes[].unlocked` 为准）；`can_enter_stage` 对未解锁高关
  可能误报 true，助手以最高已通关作为可进入上限，不会去试未解锁关卡。

### 7.4 经验效率优先（`auto_xp_bench` + `xp_farm_stage`）

- `xp-bench` 会实测候选关卡的每小时经验（击杀速度 × 经验，计算含升级跨度的经验），跳过首领关和采样中阵亡的关；
  结果写入 `xp_farm_stage`。
- 候选关卡：最高已通关附近（`-0/-3/-7/-11`）+ 中低段保底（一半、10、5、1 关），跳过未通关和首领关。
- `auto_xp_bench` 开启时，以下情况会自动在后台子进程重测并应用（约 3~4 分钟，暂停游戏侧自动化逐关采样）：
  首次没有记录、难度变化、飞升次数变化、等级 ≥ 上次 +2、战力 ≥ 上次 +8%、超过 12 小时；
  失败记录 1 小时冷却；公会击杀任务进行中会延后重测。
- **正常模式默认刷经验最优关**：当 `xp_farm_stage` 有效（≤ 当前难度已通关数）时，平时挂机就刷该关卡；
  战力再涨够 `push_retry_power_gain`（默认 3%）才去试下一关推图，推图受阻/阵亡后自动退回经验关。
- 如果经验关本身连续阵亡，会自动清空 `xp_farm_stage` 并改回最高已通关，避免死循环。
- 冷却期（`push_retry` 期间）仍按 `auto_hunt` 优先去狩猎选关，否则刷新经验关。

### 7.5 刷金币优先（`gold_priority` / `gold_farm_stage`）

- 面板 💰 按钮 / 规则 `gold_priority=true` 开启：跳过推图与首领巡回，固定挂机 `gold_farm_stage`。
- `gold-bench` 实测各关金币/小时（通过本局预生成的金币收据 + 采样期击杀速度）选出最优关卡写入
  `gold_farm_stage`；开启时会重新实测。
- 金币关在新难度尚未解锁/未实测时自动回退到正常推图/首领巡回，不会卡在低关；
  新难度通关 10 关前不启动金币关实测，失败冷却 30 分钟。

---

## 8. 自动狩猎（`auto_hunt`）

- 图鉴按物种累计击杀数升阶，提供伤害/生命/防御/金币/掉落/经验等永久加成；新难度按难度分开统计
  （`hunting_by_difficulty[当前难度]`），升阶门槛随难度提高。
- 冷却/挂机阶段（以及被公会任务占用之外的空闲）会自动选能推进图鉴升阶的关卡刷物种；选关时排除
  被锁关卡/首领关卡（`boss_stage_caption` 非空或 `can_enter_stage=false` 的关进黑名单），
  并结合关卡刷怪物种构成探测（bridge `spawn_profile`）选目标。
- 面板「博物馆 · 狩猎」显示当前目标物种（英文图鉴名 + 显示名）、离升阶还差只数、目标关卡。

---

## 9. 公会系统

- **自动领取（`auto_guild_claim`）**：契约完成后自动向服务器请求领取；未确认时同一契约 60 秒重试一次，
  领取记录消失后写「已领取」；遇到 Guild Seal 验证会自动解：
  - 从 `HeroState.guild_progress.verification` 取 4 帧 32×32 灰度线索图，逐像素取最大还原符号轮廓，
    与 8 个符号模板匹配；置信差 ≥ 0.025 才提交，失败不硬猜；提交后轮询确认结果。
- **自动做任务（`auto_guild_task`）**：
  - 指定关卡击杀（`species_kills` / `stage_kills` + `stage_only`）：自动前往对应普通关卡（跳过首领关）；
  - 指定关卡列表击杀（`map_hunt`）：多个任务并存时优先选共有允许关卡，一次击杀推进多个任务；
  - 分解装备（`dismantle`）：按任务要求的稀有度/部位从背包候选匹配，保留档（Epic+）保护始终生效；
    拆够件数后自动回城等待服务器同步进度再领取（1.0.4 起战斗中的分解进度要结算/回城才入账）；
    不限定稀有度任务允许从低到高补足到保留档以下；
  - 向博物馆捐赠（`museum_donate`）：优先保留足够可捐展品，需要时自动回城捐赠（战斗中会被拒绝），
    捐赠后等待服务器确认（12 秒未确认记为坏订单冷却 30 分钟）。
  - 公会任务优先级：锁定关卡 > 公会指定关卡 > 金币关 > 经验/推图。
- **公会能力升级（`auto_guild_upgrade`）**：定时用公会代币把已解锁的永久能力从低 rank 升到能点的最高级；
  遇到 `Unable to verify Steam inventory` 会自动刷新 Steam 库存再买。

---

## 10. 博物馆

- 扫描展品订单（`museum_scan`）：总数、已完成数、当前可点亮（含中文展品名）、被强化等级卡住的展品。
- 自动点亮（`auto_museum`）：默认关闭；开启后在城镇（或需要完成公会捐赠任务时自动回城）逐单调用游戏
  自己的捐赠流程点亮；`museum_reserve_orders` 保留最少几个可捐展品给可能的公会捐赠契约。
- 自动强化（`auto_museum_upgrade`，默认关闭）：按预算（`museum_upgrade_max_gold` / `_max_stones` /
  `_max_items`）用装备/金币/石头强化到门槛再点亮；每 10 分钟检查一次。
- 被服务器判 `item_not_owned`/未确认的坏展品冷却 30 分钟并持久化到 `museum_bad_orders.json`，
  重启不再反复尝试拖慢推进。

---

## 11. 邮箱、飞升、诊断清理

- **邮箱自动领取（`auto_mail_claim`）**：每 `mail_check_interval_seconds`（默认 180s）打开邮箱刷新列表并
  逐封领取未领附件（公会契约阶段奖励、等级奖励等），等待服务器确认，失败冷却。
- **自动飞升（`auto_ascend`，默认关）**：等级封顶且金币/飞升石够（`can_ascend()` 为真）时自动回城，
  调用游戏自带 `ascension_client` 在线流程提交飞升（不直接改数值/存档）；飞升石不够时自动用背包里的
  飞升石碎片在锻造炉按配方兑换（25 碎片 + 5 万金币 = 1 个，按缺口数量换）；失败有冷却，成功后按新等级重置。
- **诊断报告清理**：游戏每次非正常退出会在 `logs/crash-*.txt` / `logs/native/*` 留下待上报报告并在下次启动弹窗，
  助手自动归档到 `%LOCALAPPDATA%\MiniLegendsIdleAssistant\data\runtime\crash\` 并清除游戏侧副本，
  不再挡住进入世界。

---

## 12. 成就系统（`auto_claim_achievements`）

- 成就称号：游戏内共有 75 个成就称号（英雄 / 战役 / 地狱深坑 / 收藏），达成条件后需手动在
  「成就」界面点击领取；领取后属性加成永久叠加、全账号生效，无需展示称号（如先锋 +0.5% 生命）。
- **自动领取**：每 `achievement_check_interval_seconds`（默认 60s）读取 `WeeklyRanking` 的
  `achievement_progress` 与已领取列表；发现已达成未领取的称号时先自动回城、打开游戏「成就」
  界面，再调用游戏自身 `WeeklyRanking.claim_achievement(id)` 领取；逐个提交并轮询 `busy()`
  等服务端确认，成功后写日志「成就称号已领取：名称（加成）」，领完关闭界面继续挂机，失败冷却 10 分钟。
- **Steam 成就**：读取 `HeroState.achievement_progress`（33 个 ML_* 成就）在面板显示完成进度；
  自动解锁与 Steam 同步由游戏自带 `GameAchievements` 完成，助手只负责展示并在新解锁时记录日志。
- **数据来源**：称号定义/中文名/加成说明直接从游戏 pck 读取（`data/achievement-titles.json`、
  `data/achievements.json`、`localization/achievement-titles.json`、`localization/title-gallery.json`），
  游戏更新新增称号无需改助手代码。
- 手动操作：面板「成就」页或 `claim_achievements` 动作可立即检查并领取；规则开关
  `auto_claim_achievements` 默认开启。

---

## 13. 游戏守护与自动恢复

- `auto_start_game`：助手启动时游戏没开就通过 Steam 启动；`restart_game`：游戏进程消失（崩溃）后自动重启。
- **自动进入世界**：角色未加载时自动点游戏自己的「进入世界」按钮；大厅重试状态会点 Retry；
  自动关闭「欢迎回来」弹窗。
- **Watchdog**：bridge 连续 90 秒无响应（卡死/崩溃弹窗）时强制结束进程并重启游戏；
  若发现 pck 被 Steam 更新覆盖，10 秒内就会触发重新注入流程。
- **重测子进程守护**：经验/金币关实测在独立子进程中运行（`MLI_STDOUT_LOG` 保留无控制台日志）；
  用户暂停会立刻 `taskkill /T` 中止子进程并回城待命，不会偷偷继续切关。

---

## 14. 命令行工具

| 命令 | 作用 |
| --- | --- |
| `doctor` | 环境自检：游戏目录、版本、pck 注入/备份、bridge 连通、接口探测、配置可写 |
| `run` | 挂机模式：守护游戏 + 自动化 + 本地面板（默认不自动弹浏览器） |
| `launcher` | 桌面启动器：安装 bridge + 启动游戏 + 内嵌原生窗口面板（打包版默认入口） |
| `watch` | 无面板常驻自动化 |
| `status` | 实时状态：背包/仓库/占用率/等级/战力/材料 |
| `bag` | 背包清单（中文名 + 部位 + 稀有度 + 图标模板） |
| `gear` | 装备战力对比与可替换项 |
| `trade` | 每件物品能否交易及游戏判定依据 |
| `salvage --dry-run` | 立即分解一批（可先 dry-run 只看） |
| `sell-common` | 把 `sell_rarity` 及以下装备卖给商店（--dry-run 先看） |
| `stash` | 把背包材料存进仓库（--dry-run 先看） |
| `storage-clean` | 腾仓库：取出低稀有度装备并分解/出售（需在城镇） |
| `xp-bench [--stages ...] [--seconds N] [--apply]` | 实测各关经验/小时，选出最优刷经验关（--apply 写入规则） |
| `gold-bench` | 实测各关金币/小时，选出最优刷金币关（配合金币优先） |
| `guild-claim` | 领取已完成公会契约并自动解 Guild Seal 验证（--dry-run 只看） |
| `stage [--set N] [--lock N]` | 查看/设置当前关卡与锁定 |
| `rules [--set key=value]` | 查看/修改规则 |
| `museum` | 博物馆扫描与花费报告 |
| `clean-crash` | 清理待上报的崩溃诊断报告 |
| `enter` | 让游戏自己进入世界（无需鼠标） |
| `startup` | 开机自启开关 |
| `install` / `uninstall` | 注入 / 还原游戏 pck |

---

## 15. 规则键完整表

配置位置：`%LOCALAPPDATA%\MiniLegendsIdleAssistant\config\rules.json`（面板保存即写回，未知键忽略，缺省用默认值）。

| 键 | 默认 | 说明 |
| --- | --- | --- |
| `host` / `port` | 127.0.0.1 / 8766 | 游戏内 bridge 地址 |
| `trigger` | occupancy | 分解/清理触发：`occupancy` 占用率阈值 / `bag_full` 背包满 / `always` |
| `occupancy_threshold` | 0.8 | 占用率阈值（背包+仓库） |
| `rarity_cap` | Common | 分解 / 仓库清理的稀有度上限（含） |
| `keep_rarity` | Epic | 该档及以上永不分解/不清理 |
| `respect_loot_filter` | true | 只分解游戏战利品筛选中标为「分解」的物品 |
| `interval_seconds` | 5 | 自动化主循环间隔 |
| `batch_size` | 10 | 每批分解件数上限 |
| `auto` | true | 自动化总开关 |
| `auto_enter` | true | 角色未加载时自动点「进入世界」 |
| `auto_equip` | true | 自动换装（背包） |
| `auto_equip_storage` | true | 自动换装（仓库） |
| `storage_equip_interval_seconds` | 60 | 仓库换装扫描间隔 |
| `equip_min_gain` | 0.0 | 换装最小战力提升 |
| `equip_smart` | true | 智能换装（按总属性 DPS/EHP 评估；关闭退回纸面战力） |
| `equip_power_tolerance_pct` | 0.0 | 旧版智能换装容差（仅兼容保留） |
| `equip_eval_dps_weight` | 0.75 | DPS/EHP 综合评分 DPS 权重 |
| `equip_eval_ehp_weight` | 0.25 | DPS/EHP 综合评分 EHP 权重 |
| `equip_eval_min_score_gain_pct` | 1.0 | 综合评分最低提升 % |
| `equip_eval_min_dps_ratio` | 0.98 | 换装后 DPS 保底比例 |
| `equip_eval_min_ehp_ratio` | 0.85 | 换装后 EHP 保底比例 |
| `equip_eval_interval_seconds` | 60 | 重新扫描评估间隔 |
| `equip_eval_enemy_defense` | 6000.0 | 破甲评估参考敌人防御 |
| `auto_sell` | true | 自动出售装备换金币 |
| `auto_clean_storage` | true | 占用高时自动清理仓库低稀有度旧装备（取出卖给商店） |
| `sell_rarity` | Common | 出售到这一稀有度（含） |
| `sell_interval_seconds` | 20 | 可卖装备检查间隔 |
| `auto_sell_excess_materials` | true | 背包快满时卖掉超出保留量的锻造石 |
| `material_keep_common` / `_uncommon` / `_rare` | 1000 / 300 / 100 | 背包保留锻造石数量 |
| `auto_stage` | true | 自动推图 / 阵亡回退 |
| `defeat_back_after` | 3 | 连续阵亡几次回退 |
| `push_stall_minutes` | 3 | 几分钟打不动怪判定卡关 |
| `push_retry_minutes` | 120 | 回退后推图冷却分钟 |
| `push_retry_power_gain` | 0.03 | 战力涨多少提前重试推图（也用于经验关刷到何时再试推） |
| `lock_stage` | 0 | >0 锁定刷该关 |
| `xp_farm_stage` | 0 | 经验关（`xp-bench` 自动实测写入；0=最高已通关） |
| `auto_xp_bench` | false | 等级/战力/飞升/难度变化后自动重测经验关 |
| `xp_bench_seconds` | 20 | 经验关每关采样秒数 |
| `auto_hunt` | true | 冷却/挂机时自动狩猎图鉴物种升阶 |
| `auto_difficulty` | true | 通关 107 且更高难度解锁时自动切换难度 |
| `gold_priority` | false | 刷金币优先模式 |
| `gold_farm_stage` | 0 | 金币优先挂机关卡（`gold-bench` 写入） |
| `gold_bench_seconds` | 20 | 金币关每关采样秒数 |
| `auto_ascend` | false | 满级且材料够时自动飞升 |
| `auto_guild_claim` | true | 自动领取公会契约 + 解 Guild Seal 验证 |
| `auto_guild_task` | true | 自动完成公会击杀/分解/博物馆捐赠任务 |
| `auto_guild_upgrade` | true | 自动用公会代币升级永久能力 |
| `guild_upgrade_interval_seconds` | 60 | 公会能力检查间隔 |
| `auto_museum` | false | 自动点亮博物馆 |
| `museum_reserve_orders` | 1 | 没有捐赠契约时至少预留几个可捐展品 |
| `auto_museum_upgrade` | false | 自动强化展品到门槛再点亮 |
| `museum_upgrade_max_gold` / `_max_stones` / `_max_items` | 50000 / 60 / 1 | 每轮强化预算 |
| `auto_mail_claim` | true | 邮箱定时刷新并领取 |
| `mail_check_interval_seconds` | 180 | 邮箱检查间隔 |
| `auto_claim_achievements` | true | 自动领取已达成条件的成就称号（永久叠加属性加成） |
| `achievement_check_interval_seconds` | 60 | 成就进度与可领取检查间隔 |
| `auto_start_game` | true | 启动助手时游戏没开就启动 |
| `restart_game` | true | 游戏崩溃/退出后自动重启 |
| `auto_open_panel` | false | `run` 模式是否自动弹浏览器（原生窗口不受影响） |

---

## 16. 已知限制与注意事项

- **只在城镇操作仓库**：取出仓库物品/商店出售需要城镇场景；自动清理、仓库换装会自动回城，期间会暂时
  中断关卡（见 7.4 / 4.3 的安全护栏）。
- **Steam 来源物品本地受限**：Steam 绑定材料/装备本地商店卖不掉、本地分解返回 `invalid`，助手会自动跳过
  它们（需要在游戏内走服务器流程处理）。
- **游戏更新**：游戏更新后 pck 会被覆盖，助手会自动重注入；若内部方法/节点改名导致某功能失效，看
  `assistant.log` 报错，通常在 `live_sync_bridge.gd` 补一个入口即可。
- **单实例**：不要同时开两个挂机进程；`status` / 查看面板不冲突。
- **性能**：bridge 与面板都是本机回环连接，状态每秒刷新；经验/金币实测子进程会暂停游戏侧自动化 3~4 分钟。
- **许可**：PolyForm Strict License 1.0.0（源码可见、非商业使用、禁止修改/衍生/再分发）。游戏本体与
  资源归 Reysher Games / Valve 所有，本项目不包含也不分发游戏资源。
