# 观察游戏

[English](en/observing.md)

## 看游戏画面

- `dst-debugger shot` 对游戏窗口截图。请看截图：状态和日志可能显示“已在世界中”，而屏幕上其实是一个对话框。
- `dst-debugger ui` 打印屏幕栈和可见文本。

## 时间线

`dst-debugger logs` 是各端合并后的单一日志，带毫秒时间戳（`C` 客户端、`C2` ..、`S` 服务器、`=` 测试台），同时写入 `run/timeline.log`。

```
03:48:37.607 C [t] DoAction CHOP evergreen#103486 w/axe#103470 -> ok sg=idle
03:48:37.970 C [t] rpc> LeftClick CHOP 213.43 225.66 evergreen#103486 true 10
03:48:37.993 S [t] rpc< LeftClick CHOP 213.43 225.66 evergreen#118402 true 10
03:48:37.993 S [t] DoAction CHOP evergreen#118402 w/axe#118400 -> ok sg=run
03:48:38.027 S [t] sg run -> chop_start [working]
03:48:38.527 S [t] perform CHOP evergreen#118402 w/axe#118400 -> OK
```

它包含两端打印的全部内容，以及追踪器的 `[t]` 行（`lua/trace.lua`）：

| 行 | 含义 |
|---|---|
| `rpc>` / `rpc<` | 客户端发出 / 服务器收到的 RPC（行走 RPC 仅在 `dbg.trace.walk = true` 时记录） |
| `DoAction .. -> ok \| DROPPED busy sg=.. \| DROPPED duplicate` | `PlayerController:DoAction` 在两端做出的决定 |
| `click L CHOP -> NO MATCH (server resolved lmb=..)` | 服务器丢弃了一次点击：它为这次点击得出的动作是另一个 |
| `push` / `perform .. -> OK \| FAIL reason` / `clear` | 缓冲动作的生命周期，包括静默取消 |
| `sg a -> b [tags]` | 玩家的一次状态图转换 |
| `flag ok\|failed`（服务器）、`flag seen ..`（客户端） | 一个动作结果，以及客户端何时看到它 |

有多个客户端时，服务器的行会注明属于谁（`S [t] <C2> ..`）。

时间戳来自各端自己的时钟，由守护进程映射到同一个挂钟时间；`status` 显示映射的精度（`clock=±5ms`）。客户端时钟的步长为 1 ms，Linux 服务器的为 17 ms（一个 tick 内的帧）。

## 服务器控制台

服务器运行在测试台的 tmux 会话中（`tmux attach -t dst-debugger`，窗口 `server`）。`dst-debugger server show` 会打开一个终端窗口，跟随服务器日志，支持回滚，错误以红色显示；在 `debugger.toml` 中设置 `server_window = true` 则随服务器一起打开。在那里输入的内容不会传到服务器（要用 `server send <line>`）。xterm 窗口放在游戏窗口下方，不会盖住任何一个。服务器重启时窗口保留，`down` 会把它关掉。

## 报错不会中断会话

测试台连接期间，Lua 错误不会弹出游戏的错误界面：错误会被记录、打印到时间线（`[dst-debugger] CRASH #n (recovering): ..`）、显示在玩家头顶，并计入 `status`，游戏继续运行。出现错误的场景判为失败。修好文件后用 `hot` 热重载进去即可。

- 计划任务中的错误：该任务被跳过并记入日志，本 tick 继续完成。
- 每次更新都出错：每秒记录几次；游戏仍可操控。

`dbg.autorecover = false` 可恢复原版错误界面。如果有错误漏了过去（`status` 显示 `CRASHED`），用 `client restart` 约 40 秒可重新加入。守护进程停止时，以上机制都不生效。

## 保持游戏窗口可见

在 GNOME/Wayland 下，被完全遮挡或最小化的游戏窗口每秒只运行约一帧。这时客户端的一切操作和所见都晚了几秒，看起来和糟糕的网络一模一样。场景会先检查运行节奏，不达标就拒绝运行；`shot` 也会失败。请把窗口放在没有东西遮挡的位置（`dst-debugger layout [monitor]`）。

## 测试台不能拖慢游戏

帧率低于 30 帧/秒的服务器处理点击会延迟。等待表达式在游戏内每帧都运行，所以要保持轻量：不要用 `pairs(Ents)`，也不要用 `FindEntities` 扫描几百个单位。

- 每个等待表达式都会计时；平均每帧超过 0.5 ms 的，会打印在结果下方（`SLOW WAIT ..`）。
- 每次运行都会测量各端的运行节奏，并写入报告中的 `pace.txt`。服务器低于 30 帧/秒或客户端低于 20 tick/秒持续三秒，本次运行作废：以 `rig: ..` 失败。
- 运行期间，机器上不应有任何重负载。
