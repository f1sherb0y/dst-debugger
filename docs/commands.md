# 命令

[English](en/commands.md)

`dst-debugger <command> --help` 会显示全部选项。`dstd` 是同一个程序。

## 生命周期

| 命令 | 作用 |
|---|---|
| `up [profile] [--clients N] [--character X] [--no-client]` | 启动守护进程、模拟链路、服务器和游戏；加入并生成角色 |
| `down [--nosave] [--quit-client]` | 存档、停止服务器、移除命名空间、停止守护进程 |
| `status`（`st`） | 什么在运行、处于什么状态、各时钟的已知精度 |
| `server start\|stop\|restart\|kill\|log\|send <line>` | 专用服务器；`send` 输入一行控制台命令 |
| `server show\|hide` | 在终端窗口中显示或隐藏服务器控制台 |
| `server mods [on\|off <workshop-id> [option=value ..]]` | 服务器上的其他模组（之后需重启服务器） |
| `client start\|stop\|restart\|kill\|log [-c N]` | 单个游戏客户端 |
| `clients N` | 运行 N 个游戏客户端（1 到 9） |
| `layout [monitor]` | 把游戏窗口等大小并排摆放 |
| `connect`, `disconnect` | 加入测试台的服务器，或回到主菜单 |
| `daemon restart\|stop` | 后台守护进程（修改 `dbg/*.py` 之后使用） |
| `install`, `uninstall` | 在 `customcommands.lua` 中写入或移除引导代码 |

## 游戏内的 Lua

| 命令 | 作用 |
|---|---|
| `c '<lua>'`, `c2` .. `c9` | 在客户端中运行 Lua |
| `s '<lua>'` | 在服务器中运行 Lua |
| `m '<lua>'` | 在客户端上，于被测模组的环境中运行 Lua |
| `wait <role> '<expr>'` | 阻塞，直到表达式为真（游戏内每个 tick 检查一次） |

`-f file` 从文件读取代码。表达式的值会被打印；游戏内，测试台的助手函数在全局变量 `dbg` 中（`dbg.near`、`dbg.give`、`dbg.state` ..：见 `lua/prelude_*.lua`）。

## 被测模组

| 修改了 | 命令 | 耗时 |
|---|---|---|
| 清单中列为 `hot` 的路径 | `hot` | 约 0.6 秒 |
| 模组的其他任何内容 | `reload`（重载世界；回滚到上一次存档，`--save` 先存档） | 约 13 秒 |
| 同上，但不动服务器 | `rejoin`（客户端退出再回来） | 约 25 秒 |
| `lua/prelude_*.lua`, `lua/trace.lua` | `prelude` | 即时 |
| `lua/kernel.lua` | `kernel` | 即时 |
| `dbg/*.py` | `daemon restart` | 2 秒 |

`watch` 在每次保存时运行 `hot`（`--auto`：文件需要时执行重载世界）。`sync` 只做校验和复制。`save` 保存世界。`debug on|off` 切换模组自己的调试输出（`dev_init` / `dev_reset`）。

`hot` 会先做校验：对改动的文件运行 `luac -p`，并在游戏提供的近乎空白的环境中运行 `modinfo.lua`。加载失败的模块不会影响正在运行的模组。

热重载不等于游戏启动：它是在一个已经完成加载的玩家里重建模组。要把某个结果当作测量值之前，请先在 `reload` 之后运行一次。

## 观察

| 命令 | 作用 |
|---|---|
| `shot [-c N]` | 游戏窗口截图（窗口被遮挡时也可用）；打印文件路径 |
| `ui` | 屏幕栈和可见文本 |
| `logs [-n N] [-m MARK] [-g RE] [-x RE] [-r role] [-f]` | 各端合并后的时间线 |
| `mark NAME` | 在时间线中打一个命名标记 |

## 网络

| 命令 | 作用 |
|---|---|
| `net` | 每个客户端的网络档位、地址和实测 ping |
| `net <profile>` | 对所有客户端生效：`off`、`good`、`medium`、`poor`、`awful` |
| `net <delay> [jitter] [loss]` | 对所有客户端生效：毫秒、毫秒、% |
| `net c2 poor`, `net c good c2 awful` | 按客户端分别设置 |
| `predict on\|off` | 游戏的延迟补偿，仅对本次会话有效 |

## 场景

| 命令 | 作用 |
|---|---|
| `run --list` | 列出每个场景及其描述的第一行 |
| `run <name ..>\|all` | 运行场景 |
| `--predict on,off` | 每种延迟补偿模式各运行一次 |
| `--net good,poor` | 每种链路各运行一次；`good:poor` 给每个客户端各自的档位 |
| `--mods workshop-<id>,..\|none` | 为未指定服务器模组的场景使用的服务器模组 |
| `--repeat N` | 每个运行重复 N 次 |
| `--keep` | 通过的运行也保留报告 |
| `--log FILE` | 全部输出写入文件，结果行同时输出到终端 |
| `--skip-passed LOG,..` | 跳过这些日志中已通过的项（接着做被中断的矩阵） |
| `--dry` | 显示计划和预计耗时；不运行任何内容 |
| `--profile` | 每次运行的时间花在哪里 |
| `-v` | 实时显示每一步 |
| `timings [word ..]` | 之前每次运行的耗时（时间估计的来源） |
