# 排障

先跑这两条，八成能定位：

```bat
MLIAssistant.exe status
```

- 能出背包/等级 → bridge 通的，问题在策略或界面
- 报 `bridge 未连接` → 注入或游戏进程的问题，往下看

```bat
MLIAssistant.exe install
```

（记得先退出游戏）

## 找不到游戏目录

```
找不到 Mini Legends Idle 的安装目录。已尝试：...
```

用 `--game-dir` 指定，一次指定永久可用：

```bat
MLIAssistant.exe install --game-dir "D:\Games\Steam\steamapps\common\Mini Legends Idle"
```

或设环境变量：

```bat
setx MLI_GAME_DIR "D:\Games\Steam\steamapps\common\Mini Legends Idle"
```

自动探测读的是注册表 `HKCU\Software\Valve\Steam\SteamPath` 和 Steam 的
`steamapps\libraryfolders.vdf`。游戏从没通过 Steam 启动过的话，Steam 不会登记库路径。

## bridge 连不上

依次确认：

1. 游戏进程在跑吗（`tasklist | findstr MiniLegends`）
2. pck 注入过吗：`MLIAssistant.exe install`（要退出游戏）
3. 端口被占了吗：`netstat -ano | findstr 8766`
4. 看游戏目录的 `live_sync_bridge.log`——bridge 自己的日志，启动时有没有报错

游戏刚更新过的话 pck 会被覆盖，跑一次 `install` 即可（备份会自动刷新，不会降级游戏）。

## 面板能开但数字不动

- 面板每秒拉一次 `/api/state`，但 **HTML/JS 只在页面加载时取一次**，改过版本后要 F5
- 数据来自 automation 循环（默认 5 秒一轮）。`rate limit` 或游戏卡在加载界面时都会不动
- 「装备与战力」的后三列（更优装备/预计战力/提升）**没有候选时本来就该是空的**，
  显示「已是最优」就是正常状态

## 每次登录都弹崩溃报告

两类报告，都只在启动时读一次：

| 弹窗 | 文件 |
| --- | --- |
| `The game recorded a native error...` | `%APPDATA%\Reysher Games\Mini Legends Idle\logs\native\<版本>\native-*.txt` |
| `The previous session closed unexpectedly...` | 同目录 `logs\crash-*.txt` |

助手启动游戏前会自动把两类都归档到 `%LOCALAPPDATA%\MiniLegendsIdleAssistant\data\runtime\`
（`native\` 和 `crash\`），游戏侧清空后就不再弹。手动清：

```bat
MLIAssistant.exe clean-crash
```

注意：清掉的是**报告记录**，不是引擎 bug 本身。再崩还会生成新的。

## 注入后游戏起不来 / 文件损坏

还原官方 pck 与 exe：

```bat
MLIAssistant.exe uninstall
```

如果连 uninstall 都失败，手动把游戏目录里的 `MiniLegendsIdle.pck.bak` 复制成
`MiniLegendsIdle.pck`、`MiniLegendsIdle.exe.bak` 复制成 `MiniLegendsIdle.exe`。
再不行用 Steam 的「验证游戏文件完整性」——它会把 pck 和 exe 都恢复成官方版。

## 仓库搬东西会丢物品

`withdraw_item()` 只有在**城镇**里才把物品放进背包。在关卡里调用，物品会从仓库
移出但不落地，等于直接消失。所有需要搬仓库的操作，先回城（助手会自己调 `home`）。

如果拿不准，先跑 `storage-clean --dry-run` 看清单，确认无误再实际执行。

## 角色一直重开、永远打不完

先确认没有多开：

```bat
tasklist | findstr MLIAssistant
```

如果出现 4 个进程（两个实例各一对父子进程），关掉多余的。新版会直接拒绝第二次
启动；旧版没有这个保护，可能一直互相打断。日志特征是 `推图：关卡 N` 每 2~3 秒
刷一次、`关卡完成` 在几秒内被记两次。

## 换装/推图停住

看 `assistant.log` 最后几行：

- `无法开始关卡 N：adventure_map not found` → 游戏还没进世界，或 UI 结构变了
- `首领巡回没有真正开打` → 巡回状态残留，助手会在 30 秒后自动放弃，正常
- `自动装备 X 失败` → 等级不够或服务器拒绝，等下一轮

真卡死的话游戏内按 **F7** 暂停再继续，或 **F6** 停掉重开。

## 日志在哪

| 日志 | 路径 |
| --- | --- |
| 助手 | `%LOCALAPPDATA%\MiniLegendsIdleAssistant\data\runtime\assistant.log` |
| 游戏内 bridge | `%APPDATA%\Reysher Games\Mini Legends Idle\live_sync_bridge.log` |
| 游戏引擎 | `%APPDATA%\Reysher Games\Mini Legends Idle\logs\godot*.log` |

提 issue 或加 QQ 群 **1140287927** 反馈时，请附上助手版本、游戏版本、日志尾部 20 行。

实在搞不定就直接进群，带上上面三样，比来回猜快得多。
