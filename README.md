# Mini Legends Idle 挂机助手

为 [Mini Legends Idle](https://store.steampowered.com/app/5449680/)（Steam AppID 5449680，
Godot 4 引擎）做的**不碰鼠标**的挂机助手：自动出售普通装备、自动分解、自动换装、自动推图。

它只调用游戏自己暴露的方法（Godot autoload），**不模拟鼠标键盘、不改数值、不读写内存**。

```
风险自负。修改游戏资源包可能违反游戏 EULA，也可能在游戏更新后失效或导致崩溃。
本项目仅供学习 Godot 引擎结构和单机自用，不提供任何数值修改能力。
```

---

## 它做什么

| 功能 | 说明 |
| --- | --- |
| 自动出售 | 普通（`Common`）装备直接卖给商店换金币：背包里随时卖，仓库里的回城取出再卖；可交易装备与材料不卖 |
| 自动分解 | 背包+仓库占用率超过阈值（默认 80%）就按稀有度上限清理，`Epic` 及以上永不分解；已交给"自动出售"的稀有度不再分解 |
| 自动换装 | 用游戏自己的 `combat_power_comparison()` 判定，只换真的更强的那件；支持首饰等新槽位；**可交易的装备不穿也不拆**；背包满后掉进仓库的更好装备也会自动回城取出换上；战力评分略降（默认允许 2% 内）但有效伤害/技能伤害/异常减免等实战属性明显更强的装备也会智能换上 |
| 自动推图 | 通关后自动打下一关；连续阵亡 3 次回退挂机（默认最高已通关关，冷却 2 小时后再试），冷却期可用 `xp_farm_stage` 指定刷经验效率最高的关 |
| 经验效率选关 | `xp-bench` 实测各关每小时经验（击杀速度 × 单只经验，且不阵亡），自动挑出当前等级/战力下最划算的刷经验关；`auto_xp_bench` 开启后，等级 +2 或战力 +8% 会自动重测并应用 |
| 公会契约 | 自动识别“在指定关卡击败敌人 / 分解 N 件装备（按稀有度/部位匹配）/ 向博物馆捐赠 N 件”的委托并完成，完成后自动领取；遇到 Guild Seal 验证会自动识别线索符号并提交答案；没有捐赠契约时会保留 `museum_reserve_orders` 个可直接捐赠的展品备用 |
| 首领巡回 | 地图上有巡回时优先打，长时间没真打起来会自动放弃、回到推图 |
| 实时面板 | 本地网页 + 原生窗口：背包、装备、战力、关卡、博物馆、事件日志，规则可在面板上改 |
| 诊断报告清理 | 每次登录都弹的 "The game recorded a native error" 由它自动归档，不再挡登录 |

它**不做**：改金币/属性/掉落、自动交易上架、模拟点击、加速、多开。

## 快速开始

### 方式一：用打包好的 exe（推荐）

1. 解压，双击 `MLIAssistant.exe`
2. 它会自动找到游戏目录 → 备份并注入 bridge → 通过 Steam 启动游戏 → 打开面板
3. 关掉窗口 = 退出助手（游戏继续跑）

首次注入前**请先退出游戏**。游戏目录会自动从 Steam 库识别；识别不到就用参数指定：

```bat
MLIAssistant.exe install --game-dir "D:\Games\Steam\steamapps\common\Mini Legends Idle"
```

### 方式二：从源码运行

需要 Python 3.10+。运行本身不需要任何第三方库；只有「内嵌 WebView 窗口」需要 `pywebview`。

```bat
python mli_assistant.py run       :: 挂机 + 面板
python mli_assistant.py status    :: 看一眼当前状态
```

## 常用命令

```bat
MLIAssistant.exe doctor         环境自检：新机器先跑这个
MLIAssistant.exe run            挂机模式（守护游戏 + 自动化 + 面板）
MLIAssistant.exe status         实时状态：背包/仓库/占用率/等级/战力
MLIAssistant.exe bag            背包清单（中文名 + 部位 + 稀有度）
MLIAssistant.exe gear           装备战力对比
MLIAssistant.exe trade          每件物品能否交易，以及判定依据
MLIAssistant.exe stash          把背包里的材料存进仓库（--dry-run 先看）
MLIAssistant.exe sell-common    把普通装备卖成金币（背包 + 仓库，仓库需回城；--dry-run 先看）
MLIAssistant.exe xp-bench       实测各关每小时经验，选出当前最划算的刷经验关（--apply 应用）
MLIAssistant.exe guild-claim    领取已完成公会契约并自动解 Guild Seal 验证（--dry-run 只看）
MLIAssistant.exe storage-clean  腾仓库：取出低稀有度装备并分解（需在城镇）
MLIAssistant.exe salvage        立即分解一批（--dry-run 只看不动手）
MLIAssistant.exe stage          关卡信息 / --set N 切关 / --lock N 锁定
MLIAssistant.exe rules          查看规则 / --set key=value 修改
MLIAssistant.exe museum         博物馆扫描与花费报告
MLIAssistant.exe clean-crash    清理待上报的诊断报告
MLIAssistant.exe install        注入 bridge（需先退出游戏）
MLIAssistant.exe uninstall      还原官方 pck
```

游戏内随时接管：**F7** 暂停/继续自动化，**F6** 停止助手。

> **同一时间只能有一个助手在驱动游戏**。多开会让两个实例互相打断——一个开打，
> 另一个看到「没在打」又重开一次，角色会一直重开、永远打不完。程序用命名互斥体
> 保证这一点，第二个实例会直接退出并说明原因。只想看状态可以用 `status`，不受限制。

## 工作原理

三层，参考 [Deskrawl-Assistant](https://github.com/awesomehy/Deskrawl-Assistant) 的分层思路：

```
mli_assistant.py（外部 Python 客户端：策略、规则、面板、HTTP）
        │  TCP 127.0.0.1:8766，一行 JSON
        ▼
live_sync_bridge.gd（游戏内 autoload：只做转发，不含策略）
        │  直接调 Node/服务方法
        ▼
游戏自己的对象：HeroState / adventure_flow / forge_service / DemoMarket ...
```

- **为什么注入 pck 而不是外挂进程**：Godot 导出模板剥掉了引擎符号，从外部进程调
  GDScript 函数要逆向 `GDScriptLanguage`，成本和崩溃风险都远高于收益。
- **为什么不模拟鼠标**：游戏本人在玩，抢鼠标会互相打架；而且 UI 坐标一变就全废。
- 注入方式：往 `project.binary` 的属性表插入一条 `autoload/LiveSyncBridge`，再追加
  `live_sync_bridge.gd` 和它的 `.remap`。**其余文件逐字节保持原样**，重建后校验全部
  md5。备份 `MiniLegendsIdle.pck.bak` 会在游戏更新时自动刷新，不会降级游戏。

细节见 [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md)。

## 规则

配置在 `%LOCALAPPDATA%\MiniLegendsIdleAssistant\config\rules.json`，面板上改完即生效。

| 键 | 默认 | 说明 |
| --- | --- | --- |
| `occupancy_threshold` | 0.8 | 占用率触发阈值 |
| `rarity_cap` | Common | 分解上限（含） |
| `keep_rarity` | Epic | 这档及以上永不分解 |
| `respect_loot_filter` | true | 只拆游戏筛选项里标了「分解」的 |
| `auto_equip` | true | 自动换装 |
| `auto_equip_storage` | true | 自动把仓库里更好的装备取出来换上 |
| `storage_equip_interval_seconds` | 60 | 扫描仓库装备的间隔 |
| `auto_xp_bench` | false | 等级 +2 / 战力 +8% / 超 12 小时自动重测最优经验关 |
| `auto_guild_claim` | true | 自动领取已完成的公会契约并解 Guild Seal 验证 |
| `auto_guild_task` | true | 自动识别并完成公会击杀、分解装备、博物馆捐赠任务 |
| `museum_reserve_orders` | 1 | 没有博物馆捐赠契约时，至少留几个可直接捐赠的展品不点亮（0=不留） |
| `gold_priority` | false | 刷金币优先：跳过推图/首领巡回，固定挂实测金币效率最高的关卡（面板 💰 按钮） |
| `gold_farm_stage` | 0 | 金币优先模式的挂机关卡（`gold-bench` 自动实测写入） |
| `gold_bench_seconds` | 20 | 自动金币关实测时每关击杀速度采样秒数 |
| `xp_bench_seconds` | 20 | 自动重测时每关采样秒数 |
| `equip_min_gain` | 0 | 至少提升多少战力才换 |
| `equip_smart` | true | 战力不降但有效输出/被动明显更好的装备也自动换 |
| `equip_power_tolerance_pct` | 0.0 | 智能换装允许的战力回撤比例（默认 0：绝不接受总战力下降） |
| `auto_sell` | true | 自动出售普通装备换金币（背包+仓库） |
| `sell_rarity` | Common | 卖到这一稀有度（含），默认只卖普通装备 |
| `sell_interval_seconds` | 20 | 检查背包可卖装备的间隔 |
| `auto_sell_excess_materials` | true | 背包快满时卖掉多余锻造石堆叠腾格子（保留量见下三项） |
| `material_keep_common` | 500 | 背包里保留的普通锻造石数量 |
| `material_keep_uncommon` | 300 | 背包里保留的罕见锻造石数量 |
| `material_keep_rare` | 100 | 背包里保留的稀有锻造石数量 |
| `auto_stage` | true | 自动推图 / 阵亡回退 |
| `xp_farm_stage` | 0 | >0 时冷却期/挂机刷这一关（`xp-bench --apply` 设置）；0=最高已通关关 |
| `defeat_back_after` | 3 | 连续阵亡几次回退 |
| `push_retry_minutes` | 120 | 回退后多久再试推图（默认 2 小时） |
| `auto_museum` | false | 自动点亮博物馆（保留 `museum_reserve_orders` 个给公会捐赠契约；默认只扫描不捐赠） |

## 兼容性

- 已验证：**游戏 1.1.0**、Godot **4.4.1**、Windows 10/11 x64
- 游戏更新会覆盖 pck：启动器检测到非注入版会先刷新备份再重新注入
- UI 节点路径或内部方法改名会让部分功能失效（例如注入点找不到 `adventure_map`）。
  这种时候看 `assistant.log` 里的错误，通常在 `live_sync_bridge.gd` 里补一个入口即可

## 排障

见 [`docs/TROUBLESHOOTING.md`](docs/TROUBLESHOOTING.md)。常见三条：

1. `找不到游戏目录` → 用 `--game-dir` 或环境变量 `MLI_GAME_DIR`
2. `bridge 未连接` → 游戏没启动 / pck 没注入 / 游戏刚更新过，跑一次 `install`
3. 面板数据不动 → 先 `status` 看 bridge 通不通，再看 `assistant.log`

## 隐私

发布包不含任何开发者的个人信息：

- 源码、文档、两个 exe 里都没有本机路径、Windows 用户名、SteamID、角色名
- 检查方式：`python privacy_check.py --exe MLIAssistant.exe`，构建脚本会自动跑，
  不通过就不出包（连 PyInstaller 编译进 exe 的源文件路径都会检查）
- 你的规则、日志、崩溃备份都在 `%LOCALAPPDATA%\MiniLegendsIdleAssistant\` 本地，不上传

运行时唯一的网络通信：游戏自己的服务器（游戏本来就要连），以及本机
`127.0.0.1:8766/8767` 两个本地端口。助手本身不往任何地方上报数据。

## 反馈

遇到 bug 或有建议，欢迎加 QQ 群 **1140287927**。

加群时请顺手带上这几样，能省掉一半来回问的时间：

- 助手版本（面板顶部或 `MLIAssistant.exe status`）
- 游戏版本（`MLIAssistant.exe doctor` 会列出来）
- 你想做什么、实际发生了什么
- `%LOCALAPPDATA%\MiniLegendsIdleAssistant\data\runtime\assistant.log` 最后 20 行

如果是启动就报错，先跑一次 `MLIAssistant.exe doctor`，把输出一起贴上来。

## 许可

源码采用 [PolyForm Strict License 1.0.0](LICENSE)：**允许免费、非商业使用，但不允许修改、
制作衍生作品或再分发**。这是「源码可见、限制使用」的项目，不属于 OSI 定义的开源软件。

游戏本体、游戏内资源、Steam 相关内容归 Reysher Games 与 Valve 所有，
本项目不包含也不分发任何游戏资源。
