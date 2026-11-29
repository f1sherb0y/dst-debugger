# 工作原理

[English](en/internals.md)

```
 game client ──UDP──▶ relay in netns dstq, netem ──▶ dedicated server
 client2, client3 .. ─▶ (own address, own netem band) ─▶
        │  customcommands.lua → lua/kernel.lua          │  same kernel
        └──────── HTTP long poll, 127.0.0.1:18765 ──────┤
                                          dst-debugger daemon (tmux: dst-debugger)
                                                        ▲
                                           dst-debugger CLI / scenarios
```

- **没有桥接模组。** 游戏每次启动 Lua 时都会运行 `customcommands.lua`，客户端和专用服务器都一样。`install` 在那里写入一个存根，由它加载 `lua/kernel.lua`：这是一个长轮询循环，执行守护进程发来的代码，并把打印输出、结果和状态送回去。守护进程不在时，内核脚本只是每两秒重试一次本地连接。
- **预置脚本。** `lua/prelude_common.lua`、`prelude_<role>.lua` 和 `trace.lua` 在每次某一端打招呼时推送，所以助手函数和追踪器无需重启即可更新。
- **期望状态。** 守护进程让客户端保持在你想要的状态：从主菜单连接、选择角色、应答挡路的对话框、服务器重启后重新加入。
- **模组自述。** 模组在自己的 `dst-debugger.toml` 中描述自己（[安装与配置](setup.md)）。
- **统一时钟。** 每一端用各自的时钟打时间戳；守护进程利用 `os.time()` 跳变的时刻，把它们映射到同一个挂钟时间。

安全提示：内核脚本会执行监听 `127.0.0.1:18765` 的任何程序发来的 Lua。在开发机上没问题；要把游戏用于别的用途之前，请先运行 `dst-debugger uninstall`。

## 目录结构

```
dst-debugger, dstd     入口
dbg/cli.py             命令                     dbg/daemon.py    队列、时间线、期望状态
dbg/rig.py             进程、命名空间           dbg/mods.py      同步 / 热重载 / 重载 / 监视
dbg/scenario.py        场景运行器、T            dbg/api.py       守护进程的 Python 客户端
dbg/config.py          设置、模组清单           dbg/timings.py   运行时间估算
dbg/udp_relay.py       中继                     dbg/live_status.py, obs_overlay.py   进度字幕
lua/kernel.lua         游戏内桥接               lua/prelude_*.lua, trace.lua   推送的助手函数
scenarios/             测试台自带的场景         run/             时间线、报告、状态（不入 git）
```

## 引擎相关事实（build 763928）

- `debug.traceback` 是引擎的错误上报函数：调用它会弹出崩溃界面，即使在 `xpcall` 里也一样。
- 计划任务中未捕获的错误会让 `Update` 在记录该 tick 已处理之前中止：同一个 tick 和同一个错误会在每一帧重复出现。
- 专用服务器上 `customcommands.lua` 内的错误会导致世界生成失败，且错误信息为空。
- `io.open` 只接受游戏数据目录树内的路径。
- `TheSim:QueryServer` 的回调通过约 200 ms 的泵到达：一次 eval 约耗时 0.2 秒。等待在游戏内每帧运行，不受此影响。
- `TheSim:GetRealTime()` 的精度是一秒。`os.clock()` 在 Windows 构建（包括 Proton）上是挂钟时间，在 Linux 上是 CPU 时间。
- 从游戏 Alt+Tab 切走后，游戏会认为 Alt 仍被按住：每次点击都被解析为“检查”，直到获得焦点的游戏看到 Alt 被按下又松开。客户端预置脚本能识别这种情况并让游戏忽略它（`status`：`stuck=FORCE_INSPECT(ignored)`）。
- 引擎通过缓存的引用调用 `WallUpdate`：替换全局变量没有效果。`HandleUserCmdQueue` 则每帧查找。
- 空的专用服务器会停止 tick；`WallUpdate` 仍在运行。
- `EntityScript:AddComponent` 把组件类缓存在文件局部的表中；热重载必须清除该条目。
- 专用服务器每帧只处理一个客户端 tick 的 RPC，并丢弃每名玩家超过 20 个的排队部分（`Rate limiting RPCs from ..`）。时间线中的 `rpc<` 是到达时刻，在该队列之前。
- `Inventory:DestroyContents()` 从每叠物品中移除一个，而不是整叠；`dbg.empty_inventory()` 能正确清空。
- 命令行中的 `-nosound` 会让客户端在加载 prefab 时崩溃。
- 游戏以 `../mods` 访问模组，不会列出其中的符号链接目录，并且会隐藏 Steam 未报告为已订阅的 `workshop-*` 文件夹。
- XWayland 的游戏窗口可用 `wmctrl -i -r <id> -e 0,x,y,w,h` 移动。

## 尚未实现

- 主机模式（客户端自己开世界）。
- 为未通过 Proton 运行的第一个客户端提供额外客户端。
- 同一链路两个方向使用不同的延迟。
- 场景中的真实鼠标拖拽。
