# Mini Legends Idle 挂机助手

为 [Mini Legends Idle](https://store.steampowered.com/app/5449680/)（Steam AppID 5449680，
Godot 4 引擎）做的**不碰鼠标**的挂机助手：自动出售/分解/清理仓库、自动换装、自动推图与难度切换、
经验效率选关、刷金币、公会契约、博物馆、狩猎、飞升与实时面板。

它只调用游戏自己暴露的方法（Godot autoload），**不模拟鼠标键盘、不改数值、不读写内存/存档**。

```
风险自负。修改游戏资源包可能违反游戏 EULA，也可能在游戏更新后失效或导致崩溃。
本项目仅供学习 Godot 引擎结构和单机自用，不提供任何数值修改能力。
```

完整逐项说明见 [`docs/FEATURES.md`](docs/FEATURES.md)；架构与协议见 [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md)；
排障见 [`docs/TROUBLESHOOTING.md`](docs/TROUBLESHOOTING.md)。

---

## 功能总览

| 分类 | 功能 | 说明 |
| --- | --- | --- |
| 出售/清理 | 自动出售装备 | `sell_rarity`（默认 `Common`）及以下装备卖给商店；背包随时卖，仓库回城取出卖；可交易/锁定/博物馆预留跳过 |
| | 出售多余锻造石 | 背包快满时卖掉超出保留量的本地锻造石堆叠腾格子（保留普通/罕见/稀有数量可配；Steam 来源卖不掉自动跳过） |
| | 自动清理仓库旧装备 | `auto_clean_storage`（默认开）：占用率超阈值且仓库有低稀有度旧装备（≤分解上限、低于保留档）时自动回城取出卖给商店；每次最多 24 件；背包满先整组卖本地锻造石腾空位；只在城镇稳定场景操作（切关 30 秒内/加载中不动仓库），强化/锁定/博物馆预留/未鉴定/Steam 来源不碰 |
| 分解 | 自动分解 | 占用率（默认 80%）/背包满/始终触发；按稀有度上限分批分解，`Epic` 及以上永不分解；可遵守游戏战利品筛选；锁定/可交易/未鉴定/强化过/博物馆预留/Steam 来源跳过；失败不记账 |
| 换装 | 自动换装（背包 + 仓库） | 用游戏自己的 `combat_power_comparison` / `combat_power_details` 判定；仓库更好装备自动回城取出换上；支持双耳环/双戒指等新槽位 |
| | 智能换装（DPS/EHP） | 按当前角色完整总属性（`permanent_stats_for`）预测换装后的 DPS/EHP，使用游戏防御曲线、目标血量阶段倍率、二段旋风斩、星座被动与流血等公式；综合评分 ≥ +1% 且 DPS/EHP 不低于保底才换，换后不按纸面战力下降回退；后台线程扫描，支持背包与仓库 |
| 关卡 | 自动推图 / 回退 | 通关自动下一关；连续阵亡 3 次或卡关 3 分钟回退挂机并冷却 2 小时；战力涨 ≥3% 提前重试（**刷金币优先期间也会先试推一次新关卡**） |
| | 自动切换难度 | `auto_difficulty`：当前难度通关 107 且更高难度解锁可进入时自动切换；难度变化自动清理旧难度缓存并先关金币优先 |
| | 首领巡回 | 地图有可用首领巡回优先打；长时间没真打起来自动放弃回到推图 |
| 效率 | 经验效率选关 | `xp-bench` 实测各关经验/小时（跳过首领关与阵亡关），自动挑最优经验关写入 `xp_farm_stage`；`auto_xp_bench` 在等级/战力/飞升/难度变化或超 12 小时自动重测 |
| | 经验效率优先 | 平时挂机刷最优经验关，战力每涨够 3% 再试推下一关；推图受阻/阵亡退回经验关；经验关连续阵亡自动清空回最高已通关 |
| | 刷金币优先 | `gold_priority`：跳过推图，固定挂 `gold-bench` 实测出的最优金币关；新难度金币关未实测时回退正常推图 |
| | 自动狩猎 | 冷却/挂机时去能推进图鉴物种升阶的关卡刷怪（按难度统计击杀）；自动避开锁定/首领关 |
| 成就 | 成就称号自动领取 | 自动读取 75 个成就称号进度，达成条件后调用游戏自身接口领取（永久叠加属性加成）；面板「成就」页展示可领取、进行中、分组进度与 33 个 Steam 成就完成情况 |
| 公会/活动 | 公会契约 | 自动识别并完成指定关卡击杀、`map_hunt`、分解装备（按稀有度/部位精确匹配）、博物馆捐赠任务；完成后自动领取；遇 Guild Seal 验证自动解符号提交答案；遇到需要诅咒关卡（`cursed_clear`，非 VIP 无法进入）的委托时自动用每日免费更换次数换掉（免费次数用完则不花金币） |
| | 公会能力升级 | 定时用公会代币把已解锁永久能力从低到高升满；Steam 库存校验失败自动刷新重试 |
| | 博物馆 | 扫描展品与中文名、自动点亮（可关）、预留展品给公会捐赠任务、按预算自动强化展品；坏订单冷却 30 分钟 |
| | 邮箱领取 | 定时打开邮箱刷新并逐封领取未领附件 |
| | 自动飞升 | 满级且金币/飞升石够时回城调用游戏自带飞升流程；飞升石不够可用碎片在锻造炉按配方兑换 |
| PvP | 每日斗兽场自动对决 | `auto_pvp`（默认开）：定期打开游戏自带斗兽场界面，消耗可用入场券自动挑战当前列表里 PvP 战力最低的对手，跳过 90 秒回放直接领取结算，完成后关闭界面；首次发现没有进攻配装时会自动用史诗以上装备与已装备技能建立并保存一套；对决期间挂机不中断 |
| 更新 | 检查更新与一键自动更新 | 面板显示当前版本号；启动后台自动检查 GitHub Releases 最新版，也可点「🔄 检查更新」；发现新版本在面板顶部显示版本号、更新说明，可点「⬇️ 自动更新并重启」：自动并行下载 zip、校验 SHA-256、解压并在退出后替换 exe/packtool 再重启（游戏不关闭）；也保留「打开下载页」与「忽略此版本」 |
| 界面 | 原生实时面板 | 无控制台双击直接打开 pywebview 窗口「Mini Legends Idle 挂机助手」；每秒刷新；暂停时也保持实时；页签：概览 / 自动化设置 / 背包与仓库 / 博物馆·狩猎 / 成就 / 日志 / 反馈 |
| | 真实物品贴图 | 背包/仓库物品用游戏内真实图标：装备图集 `page_0..4.webp` + `tiles.json`，材料/宝石缩略图 `material_sheet.webp` + `material_tiles.json`，兜底 `material_rarity.webp` |
| | 面板显示 | 顶部状态胶囊与暂停/继续、进入世界、退出按钮；指标卡；占用与材料（按背包+仓库真实堆叠统计 5 档锻造石，含 Steam 堆叠）；物品总数；装备与战力表；30+ 开关与分组数值设置；日志过滤；URL `#页签` 直达 |
| 守护 | 自动注入/重注入 | 注入 bridge 到 pck（官方备份自动维护）；Steam 更新覆盖 pck 后自动停游戏、刷新备份、重新注入并重启 |
| | 自动启动/恢复 | 游戏没开自动通过 Steam 启动；崩溃/退出自动重启；90 秒无响应看门狗；自动进入世界、关欢迎弹窗、清崩溃诊断报告 |

它**不做**：改金币/属性/掉落、自动交易上架、模拟鼠标键盘点击、加速、多开。

---

## 快速开始

### 方式一：打包好的 exe（推荐）

1. 解压，双击 `MLIAssistant.exe`
2. 自动找游戏目录 → 备份并注入 bridge → 通过 Steam 启动游戏 → 打开原生窗口面板
3. 关掉窗口 = 退出助手（游戏继续跑）；重复双击会把已有窗口提到前台

首次注入前**请先退出游戏**。游戏目录会自动从 Steam 库识别；识别不到就指定：

```bat
MLIAssistant.exe install --game-dir "D:\Games\Steam\steamapps\common\Mini Legends Idle"
```

### 方式二：从源码运行

需要 Python 3.10+。运行本身不需要第三方库；只有内嵌 WebView 原生窗口需要 `pywebview`。

```bat
python mli_assistant.py run       :: 挂机 + 面板
python mli_assistant.py status    :: 看一眼当前状态
```

游戏内随时接管：**F7** 暂停/继续自动化，**F6** 停止助手。

> 同一时间只能有一个助手驱动游戏（命名互斥体保证），第二个挂机实例会直接退出并说明原因。

## 常用命令

```bat
MLIAssistant.exe doctor         环境自检：新机器先跑这个
MLIAssistant.exe run            挂机模式（守护游戏 + 自动化 + 面板；默认不自动弹浏览器）
MLIAssistant.exe launcher       桌面启动器：注入 + 启动游戏 + 原生窗口面板
MLIAssistant.exe status         实时状态：背包/仓库/占用率/等级/战力/材料
MLIAssistant.exe bag            背包清单（中文名 + 部位 + 稀有度）
MLIAssistant.exe gear           装备战力对比
MLIAssistant.exe trade          每件物品能否交易，以及判定依据
MLIAssistant.exe stash          把背包里的材料存进仓库（--dry-run 先看）
MLIAssistant.exe sell-common    把低稀有度装备卖成金币（背包 + 仓库，仓库需回城；--dry-run 先看）
MLIAssistant.exe storage-clean  腾仓库：取出低稀有度装备并分解/出售（需在城镇）
MLIAssistant.exe salvage        立即分解一批（--dry-run 只看不动手）
MLIAssistant.exe xp-bench       实测各关经验/小时，选出当前最划算的刷经验关（--apply 应用）
MLIAssistant.exe gold-bench     实测各关金币/小时，选出最优刷金币关
MLIAssistant.exe guild-claim    领取已完成公会契约并自动解 Guild Seal 验证（--dry-run 只看）
MLIAssistant.exe stage          关卡信息 / --set N 切关 / --lock N 锁定
MLIAssistant.exe rules          查看规则 / --set key=value 修改
MLIAssistant.exe museum         博物馆扫描与花费报告
MLIAssistant.exe enter          让游戏自己进入世界
MLIAssistant.exe clean-crash    清理待上报的诊断报告
MLIAssistant.exe startup        开机自启开关
MLIAssistant.exe install        注入 bridge（需先退出游戏）
MLIAssistant.exe uninstall      还原官方 pck 与 exe
```

## 下载与完整性校验

发布包只放在 GitHub Releases：<https://github.com/Analysis-of-wet/minilegends-idle-assistant/releases>
每个版本由 GitHub Actions 从对应 `v*` 标签自动构建，并附带三个下载文件：

| 文件 | 说明 |
| --- | --- |
| `MLIAssistant-<版本>.zip` | 完整发布包（exe、bridge 脚本、`assets/panel_icons` 真实物品贴图、文档、许可证） |
| `MLIAssistant-<版本>.zip.sha256` | 该 zip 的 SHA-256 校验值 |
| `SHA256SUMS.txt` | 同一份 `sha256 文件名` 记录 |

收到包后建议按下面任一方式核对（哈希不一致说明下载不完整或被篡改，请重新下载）：

```powershell
# PowerShell 自带
Get-FileHash .\MLIAssistant-0.4.16.zip -Algorithm SHA256
Get-Content .\MLIAssistant-0.4.16.zip.sha256

# 或 Windows 命令提示符
certutil -hashfile MLIAssistant-0.4.16.zip SHA256
```

哈希一致后再解压。解压时 zip 自带的 CRC 也会检查损坏；如果解压报错，直接重新下载。
解压后的目录里应当有：`MLIAssistant.exe`、`MLIPackTool.exe`、`live_sync_bridge.gd`、`VERSION.txt`、
`assets\panel_icons\`（图标资源）、`docs\`（FEATURES / ARCHITECTURE / TROUBLESHOOTING）、
`README.md`、`CHANGELOG.md`、`LICENSE`。缺文件或出现 0 字节文件就不要运行，重新下载。

进阶：仓库公开，可以用 GitHub CLI 验证这个 zip 确实由本仓库的 Actions 构建（防篡改溯源）：

```powershell
gh attestation verify .\MLIAssistant-0.4.16.zip -R Analysis-of-wet/minilegends-idle-assistant
```

自行构建也一样：`powershell -ExecutionPolicy Bypass -File build.ps1 -Version 0.4.16` 会做同样的完整文件
检查、隐私检查并输出 `dist\SHA256SUMS.txt`。

## 工作原理

三层（参考 [Deskrawl-Assistant](https://github.com/awesomehy/Deskrawl-Assistant) 的分层思路）：

```
mli_assistant.py（外部 Python 客户端：策略、规则、面板、HTTP）
        │  TCP 127.0.0.1:8766，一行 JSON
        ▼
live_sync_bridge.gd（游戏内 autoload：只做转发，不含策略）
        │  直接调 Node/服务方法
        ▼
游戏自己的对象：HeroState / adventure_flow / forge_service / shop_hud / adventure_map ...
```

- **注入 pck 而非外挂进程**：Godot 导出模板剥掉了引擎符号，从外部调 GDScript 成本与风险更高。
- **不模拟鼠标**：玩家本人在玩，抢鼠标会冲突；UI 坐标也容易变。
- 新版游戏（build 27679247 起）的加密 pck 与 exe 内容完整性校验也已自动适配：工具从 exe
  定位 AES 密钥读写加密 pck，并把 exe 里“pck 哈希不匹配就退出”的分支改成 NOP（不改哈希值本身，
  原始 exe 备份为 `MiniLegendsIdle.exe.bak`）
- 注入方式：往 `project.binary` 插入 `autoload/LiveSyncBridge`，追加 `live_sync_bridge.gd` 与
  `.remap`；其余文件逐字节保持原样，重建后校验 md5。官方备份在游戏更新时自动刷新，不会降级游戏。

细节见 [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md)。

## 规则

配置在 `%LOCALAPPDATA%\MiniLegendsIdleAssistant\config\rules.json`，面板上改完即生效。
完整键列表与说明见 [`docs/FEATURES.md`](docs/FEATURES.md#14-规则键完整表)，常用：

| 键 | 默认 | 说明 |
| --- | --- | --- |
| `occupancy_threshold` | 0.8 | 占用率触发阈值（分解 / 清理仓库） |
| `trigger` | occupancy | `occupancy` 占用率 / `bag_full` 背包满 / `always` |
| `rarity_cap` | Common | 分解与仓库清理的稀有度上限（含） |
| `keep_rarity` | Epic | 该档及以上永不分解、不清理 |
| `auto_sell` | true | 自动出售装备（`sell_rarity`，默认 Common） |
| `auto_clean_storage` | true | 自动清理仓库低稀有度旧装备（回城取出卖商店） |
| `auto_sell_excess_materials` | true | 背包快满时卖多余锻造石；保留量 `material_keep_*` |
| `auto_equip` / `auto_equip_storage` | true | 背包/仓库自动换装 |
| `equip_smart` | true | 智能换装（DPS/EHP 全属性评估；关闭则只看纸面战力） |
| `equip_eval_dps_weight` / `equip_eval_ehp_weight` | 0.75 / 0.25 | 综合评分权重 |
| `equip_eval_min_score_gain_pct` / `equip_eval_min_dps_ratio` / `equip_eval_min_ehp_ratio` | 1.0 / 0.98 / 0.85 | 换装门槛（综合提升%、DPS 保底、EHP 保底） |
| `equip_eval_interval_seconds` / `equip_eval_enemy_defense` | 60 / 6000 | 重新扫描间隔 / 破甲评估参考敌人防御 |
| `auto_stage` | true | 自动推图 / 阵亡回退 |
| `defeat_back_after` / `push_retry_minutes` | 3 / 120 | 连续阵亡回退 / 推图冷却分钟 |
| `push_stall_minutes` / `push_retry_power_gain` | 3 / 0.03 | 卡关判定分钟 / 战力涨多少提前重试并试推 |
| `xp_farm_stage` | 0 | 经验关（`xp-bench` 自动写入；0=最高已通关） |
| `auto_xp_bench` / `xp_bench_seconds` | false / 20 | 自动重测最优经验关 / 每关采样秒数 |
| `auto_hunt` | true | 自动狩猎图鉴物种升阶 |
| `auto_difficulty` | true | 通关 107 且更高难度解锁时自动切换 |
| `gold_priority` / `gold_farm_stage` | false / 0 | 刷金币优先及其挂机关卡 |
| `auto_guild_claim` / `auto_guild_task` | true | 公会契约自动领取 / 自动完成契约任务 |
| `auto_guild_reroll_cursed` | true | 遇到诅咒关卡类公会委托自动用免费次数更换（不花金币） |
| `auto_guild_upgrade` | true | 用公会代币自动升级永久能力 |
| `auto_museum` / `auto_museum_upgrade` | false / false | 自动点亮博物馆 / 自动强化展品 |
| `museum_reserve_orders` | 1 | 预留可捐展品数 |
| `auto_mail_claim` / `auto_ascend` | true / false | 邮箱自动领取 / 自动飞升 |
| `auto_pvp` / `pvp_interval_seconds` | true / 900 | 每日 PvP 斗兽场自动对决 / 检查间隔 |
| `auto_start_game` / `restart_game` | true | 自动启动游戏 / 崩溃自动重启 |

## 兼容性

- 已验证：**游戏 1.2.2**（build 27790286）、Godot **4.4.1**、Windows 10/11 x64
- 游戏更新会覆盖 pck：助手在启动游戏前以及运行中连不上 bridge 时会检查 pck 是否还是注入版，
  发现被覆盖就自动结束游戏、刷新官方备份并重新注入再重启（约 20~40 秒）
- UI 节点路径或内部方法改名会导致部分功能失效，看 `assistant.log` 报错，通常在 `live_sync_bridge.gd`
  里补一个入口即可

## 排障

见 [`docs/TROUBLESHOOTING.md`](docs/TROUBLESHOOTING.md)。常见三条：

1. `找不到游戏目录` → 用 `--game-dir` 或环境变量 `MLI_GAME_DIR`
2. `bridge 未连接` → 游戏没启动 / pck 没注入 / 游戏刚更新过，跑一次 `install` 或直接重开助手
3. 面板数据不动 → 先 `status` 看 bridge 通不通，再看 `assistant.log`

## 隐私

- 发布包不含开发者个人信息：源码、文档、两个 exe 里没有本机路径、Windows 用户名、SteamID、角色名
- 检查方式：`python privacy_check.py --exe MLIAssistant.exe`（构建脚本自动执行，不通过不出包）
- 规则、日志、崩溃备份都在 `%LOCALAPPDATA%\MiniLegendsIdleAssistant\` 本地，不上传
- 运行时仅通信：游戏自己的服务器，以及本机 `127.0.0.1:8766/8767` 两个本地端口

## 反馈

遇到 bug 或有建议，欢迎加 QQ 群 **1140287927**。带上助手版本、游戏版本（`doctor` 会列）、发生了什么、
`%LOCALAPPDATA%\MiniLegendsIdleAssistant\data\runtime\assistant.log` 最后 20 行即可。

## 许可

源码采用 [PolyForm Strict License 1.0.0](LICENSE)：**允许免费、非商业使用，但不允许修改、制作衍生作品或再分发**。
这是「源码可见、限制使用」的项目，不属于 OSI 定义的开源软件。

游戏本体、游戏内资源、Steam 相关内容归 Reysher Games 与 Valve 所有，本项目不包含也不分发任何游戏资源。
