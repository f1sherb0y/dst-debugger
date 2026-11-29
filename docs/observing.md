# 日志与观察

[English](en/observing.md)

## 画面与 UI

- `dstd shot [-c N]`：截取游戏窗口。状态和日志可能显示“已在世界中”，但画面上可能弹着对话框，排查问题时建议看图确认。
- `dstd ui`：打印当前屏幕栈与可见文本。

## 合并时间线

`dstd logs` 将各端日志按毫秒级时间戳合并输出（同步写入 `run/timeline.log`），前缀区分来源：`C`/`C2`..（客户端）、`S`（服务器）、`=`（工具自身）。

```
03:48:37.607 C [t] DoAction CHOP evergreen#103486 w/axe#103470 -> ok sg=idle
03:48:37.970 C [t] rpc> LeftClick CHOP 213.43 225.66 evergreen#103486 true 10
03:48:37.993 S [t] rpc< LeftClick CHOP 213.43 225.66 evergreen#118402 true 10
03:48:37.993 S [t] DoAction CHOP evergreen#118402 w/axe#118400 -> ok sg=run
03:48:38.027 S [t] sg run -> chop_start [working]
03:48:38.527 S [t] perform CHOP evergreen#118402 w/axe#118400 -> OK
```

除游戏常规 `print` 输出外，追踪器（`lua/trace.lua`）还会记录 `[t]` 事件：

| 事件 | 含义 |
|---|---|
| `rpc>` / `rpc<` | 客户端发出 / 服务器收到的 RPC（行走 RPC 需设置 `dbg.trace.walk = true`） |
| `DoAction .. -> ok \| DROPPED busy sg=.. \| DROPPED duplicate` | 两端 `PlayerController:DoAction` 的判定结果 |
| `click L CHOP -> NO MATCH (server resolved lmb=..)` | 服务器丢弃点击（服务器解析出的动作与客户端不一致） |
| `push` / `perform .. -> OK \| FAIL reason` / `clear` | 缓冲动作生命周期，含静默取消 |
| `sg a -> b [tags]` | 玩家状态图（StateGraph）切换 |
| `flag ok\|failed`（服务器）、`flag seen ..`（客户端） | 动作结果及客户端收到结果的时刻 |

多客户端时，服务器日志会标注目标客户端（如 `S [t] <C2> ..`）。

时间戳由守护进程将各端本地时钟映射到统一挂钟时间，精度见 `dstd status`（如 `clock=±5ms`）。客户端时钟分辨率为 1 ms，Linux 服务器为 17 ms。

## 服务器控制台

服务器运行在 tmux 会话中（`tmux attach -t dst-debugger`，窗口 `server`）。

- `dstd server show` 打开跟随服务器日志的终端窗口（支持回滚，错误标红；设 `server_window = true` 可随服自动打开）。
- 该窗口仅用于查看，发送命令请用 `dstd server send <line>`。
- 窗口默认排布在游戏窗口下方避免遮挡；服务器重启时保留，`down` 时关闭。

## Lua 报错恢复

守护进程在线时，Lua 报错不会弹出崩溃界面，而是：

1. 写入时间线（`[dst-debugger] CRASH #n (recovering): ..`）；
2. 显示在角色头顶并计入 `dstd status`；
3. 保持游戏继续运行（但当前场景会直接判失败）。

处理策略：
- **定时任务报错**：跳过该任务并记录，当前 tick 正常结束。
- **每帧更新报错**：限频记录（每秒数次），游戏仍可交互。

设置 `dbg.autorecover = false` 可恢复原版崩溃界面。若偶发错误漏过恢复（`status` 显示 `CRASHED`），执行 `dstd client restart` 约 40 秒重连。

## 窗口可见性与性能约束

- **禁止遮挡游戏窗口**：在 GNOME/Wayland 下，完全被遮挡或最小化的窗口会降频到 ~1 FPS，导致客户端操作与画面延迟数秒。场景运行前会自动检查帧率，不达标则拒绝执行；用 `dstd layout [monitor]` 可一键平铺窗口。
- **等待表达式保持轻量**：`wait` 表达式在游戏内每帧求值，避免 `pairs(Ents)` 或大范围 `FindEntities`。
  - 单帧平均耗时超过 0.5 ms 的等待会打印 `SLOW WAIT ..`。
  - 每次运行都会记录各端帧率到报告的 `pace.txt`；若服务器低于 30 FPS 或客户端低于 20 tick/s 持续 3 秒，本次运行作废（报 `rig: ..`）。
  - 运行场景期间避免在同机执行高负载任务。
