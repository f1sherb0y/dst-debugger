# 工作原理

[English](en/internals.md)

## 架构概览

```mermaid
flowchart LR
    c1["游戏客户端 1"]
    cn["客户端 2..9"]
    relay["UDP 中继 (netns dstq, 每客户端独立 netem)"]
    srv["专用服务器"]
    daemon["dst-debugger daemon (tmux)"]
    cli["CLI / Python 场景"]

    c1 -- UDP --> relay
    cn -- UDP --> relay
    relay -- UDP --> srv

    c1 -- "HTTP 长轮询 (127.0.0.1:18765)" --> daemon
    cn -- "HTTP 长轮询 (127.0.0.1:18765)" --> daemon
    srv -- "HTTP 长轮询 (127.0.0.1:18765)" --> daemon
    cli --> daemon
```

- **无桥接模组**：客户端与专用服务器每次初始化 Lua 都会执行 `customcommands.lua`。`dstd install` 在此写入存根以加载 `lua/kernel.lua`，通过 HTTP 长轮询执行守护进程下发的 Lua 并回传日志、返回值和状态。守护进程未运行时，内核仅每 2 秒重试一次本地连接。
- **动态推送预置脚本**：各端握手时推送 `lua/prelude_common.lua`、`prelude_<role>.lua` 与 `trace.lua`，修改助手与追踪器无需重启游戏。
- **期望状态机**：守护进程自动维持目标状态（从主菜单连服、选角、关闭挡路弹窗、服务器重启后自动重连）。
- **统一时钟**：各端使用本地时钟打点，守护进程根据 `os.time()` 跳变时刻将其映射到同一挂钟时间。

> **安全提示**：内核会执行本机 `127.0.0.1:18765` 发来的任意 Lua；不再开发调试时请运行 `dstd uninstall`。

## 目录结构

```
dst-debugger, dstd     命令行入口
dbg/cli.py             子命令与参数解析          dbg/daemon.py    队列、时间线、期望状态机
dbg/rig.py             进程与网络命名空间        dbg/mods.py      sync / hot / reload / watch
dbg/scenario.py        场景运行器、T / Player    dbg/api.py       守护进程 Python 客户端
dbg/config.py          配置与模组清单解析        dbg/timings.py   耗时记录与估算
dbg/udp_relay.py       命名空间内 UDP 中继       dbg/live_status.py, obs_overlay.py  进度与 OBS 字幕
lua/kernel.lua         游戏内长轮询内核          lua/prelude_*.lua, trace.lua  推送的助手与追踪器
scenarios/             内置自检场景              run/             时间线、报告、运行状态（不入 git）
```

## 引擎特性记录（build 763928）

- `debug.traceback` 会直接触发崩溃界面，即使在 `xpcall` 内调用也不例外。
- 定时任务中的未捕获错误会中断 `Update`，导致当前 tick 未被标记为已处理，同一错误每帧重复触发。
- 专用服务器的 `customcommands.lua` 若抛出错误，会导致世界生成失败且无错误信息。
- `io.open` 仅允许访问游戏数据目录树内的路径。
- `TheSim:QueryServer` 回调泵周期约 200 ms，单次 eval 约耗时 0.2 s；`wait` 在游戏内每帧检查，不受此延迟影响。
- `TheSim:GetRealTime()` 分辨率为 1 秒；`os.clock()` 在 Windows/Proton 下为挂钟时间，在 Linux 原生版下为 CPU 时间。
- Alt+Tab 切出窗口会导致游戏认为 Alt 一直处于按下状态（所有点击变成“检查”），直到再次聚焦并按放 Alt。客户端预置脚本会自动忽略该粘连状态（`status` 显示 `stuck=FORCE_INSPECT(ignored)`）。
- 引擎缓存了 `WallUpdate` 的函数引用，替换全局符号无效；`HandleUserCmdQueue` 则每帧查找。
- 无玩家的专用服务器会暂停 tick，但 `WallUpdate` 继续运行。
- `EntityScript:AddComponent` 在文件局部表中缓存组件类，热重载必须清理对应条目。
- 专用服务器每帧仅处理一个客户端 tick 的 RPC，单玩家排队超过 20 个会被丢弃（`Rate limiting RPCs from ..`）；时间线中的 `rpc<` 记录在入队前。
- `Inventory:DestroyContents()` 只删除每叠中的 1 个而非整叠，完整清空请用 `dbg.empty_inventory()`。
- 命令行参数 `-nosound` 会导致客户端加载 prefab 时崩溃。
- 存档索引（`ShardSaveGameIndex`）只在主菜单的 Lua 状态里有效；世界生成期间是另一个 Lua 状态，索引为空且标记为 `invalid`，此时所有存档位看起来都是空的。
- 主机上没有 RPC：角色状态图不接受的点击不会被丢弃，而是当场以失败执行（`EntityScript:PushBufferedAction`）。工具动作的前摇（`prechop`、`premine` 等标签，不带 `busy`）期间的点击即属此类。
- 仅本地的专用服务器只接受 10998 到 11018 的游戏端口：给别的端口不会报错，而是改用 10999。
- 客户端换分片时拿到的是另一个分片自己的端口，并由下一个 Lua 状态去连接（`MigrateToServer` → `StartNextInstance`）。主分片会在加入后的几帧内把客户端转到角色存档所在的分片。两者都会绕过中继，除非在这次调用里改写端口，而且改写必须在 Lua 状态一启动就到位：这由内核负责（`dbg.relay`），端口表存在游戏自己的存储里。
- 开带洞穴的世界时，客户端会在主菜单上停留半分钟（`LaunchingServerPopup`），等游戏自己的两个服务器启动（`TheSystemService:StartDedicatedServers`）；此时再开另一个世界会把它们关掉。不带洞穴的世界则立刻离开菜单。
- 游戏通过 `../mods` 访问模组：不列出符号链接目录，且隐藏 Steam 未标记为已订阅的 `workshop-*` 目录。
- 客户端回到主菜单或校验创意工坊条目时，Steam 可能将 `workshop/content/322330/<id>` 中的部分文件覆写回远端版本（造成新旧混杂）；`status` 与 `run` 会对比 `dist/` 与部署目录并在发生漂移时提前报错。
- XWayland 下的游戏窗口可用 `wmctrl -i -r <id> -e 0,x,y,w,h` 移动和缩放。

## 尚未支持

- 主机世界上的服务器模组与多客户端（主机模式本身见[主机模式](host.md)）。
- 客户端 1 为 Linux 原生版（非 Proton）时的多开。
- 同一链路上下行不对称延迟。
- 场景中的真实鼠标拖拽（单次点击可用虚拟鼠标 `t.point` / `t.press`，见[场景编写](scenarios.md)）。
