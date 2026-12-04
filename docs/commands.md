# 命令速查

[English](en/commands.md)

运行 `dstd <command> --help` 查看完整选项（`dstd` 与 `dst-debugger` 等价）。

## 生命周期

| 命令 | 说明 |
|---|---|
| `up [profile] [--clients N] [--character X] [--no-client]` | 启动守护进程、网络链路、服务器与客户端，并进服选角 |
| `up --caves` | [洞穴](caves.md)：启动第二个分片，角色被送到地下 |
| `up --host [--caves] [--character X]` | [主机模式](host.md)：不启动专用服务器，由客户端 1 自己开世界（加 `--caves`：带洞穴的世界） |
| `down [--nosave] [--quit-client]` | 存档并关闭服务器、清理命名空间、停止守护进程（主机模式：保存世界并回到主菜单） |
| `status`（`st`） | 查看各端运行状态与时钟同步精度 |
| `server start\|stop\|restart\|kill\|log\|send <line>` | 控制专用服务器；`send` 发送控制台命令 |
| `server show\|hide` | 打开或关闭服务器日志终端窗口 |
| `server mods [on\|off <workshop-id> [option=value ..]]` | 管理服务器上的其他模组（需重启服务器生效） |
| `client start\|stop\|restart\|kill\|log [-c N]` | 控制指定客户端 |
| `clients N` | 调整运行中的客户端数量（1–9） |
| `layout [monitor]` | 将游戏窗口等大并排摆放 |
| `connect`, `disconnect` | 连入测试服或退回主菜单 |
| `daemon restart\|stop` | 管理后台守护进程（修改 `dbg/*.py` 后需重启） |
| `install`, `uninstall` | 写入或移除 `customcommands.lua` 中的引导代码 |

## Lua 调试

| 命令 | 说明 |
|---|---|
| `c '<lua>'`, `c2` .. `c9` | 在指定客户端执行 Lua |
| `s '<lua>'` | 在服务器执行 Lua（带[洞穴](caves.md)时：角色所在的分片） |
| `eval master '<lua>'`、`eval caves '<lua>'` | 在地面分片 / 洞穴分片执行 Lua |
| `m '<lua>'` | 在客户端的被测模组环境中执行 Lua |
| `wait <role> '<expr>'` | 阻塞等待表达式为真（游戏内每 tick 检查一次） |

支持 `-f <file>` 从文件读入代码，并打印表达式返回值。游戏内助手挂载在全局表 `dbg` 上（如 `dbg.near`、`dbg.give`、`dbg.state`，详见 `lua/prelude_*.lua`）。

## 模组同步与重载

| 改动范围 | 命令 | 耗时 |
|---|---|---|
| 清单中 `hot` 路径下的文件 | `hot` | ~0.6 s |
| 模组的其他文件 | `reload`（回档重载世界；加 `--save` 先存档） | ~13 s |
| 同上，但不重启世界 | `rejoin`（客户端重连） | ~25 s |
| `lua/prelude_*.lua`, `lua/trace.lua` | `prelude` | 即时 |
| `lua/kernel.lua` | `kernel` | 即时 |
| `dbg/*.py` | `daemon restart` | ~2 s |

- `watch`：监听文件保存并自动 `hot`（加 `--auto` 在需要时自动 `reload`）。
- `sync`：仅校验并同步文件，不触发重载。
- `save`：保存世界。
- `debug on|off`：开关模组调试模式（执行 `dev_init` / `dev_reset`）。

`hot` 会先对改动文件做 `luac -p` 语法检查，并在受限环境中校验 `modinfo.lua`；加载失败不会破坏当前运行中的模组。

> 热重载是在已加载的玩家实例上重建状态，与冷启动不同；做正式验证前，建议 `reload` 后再测一次。

## 日志与观察

| 命令 | 说明 |
|---|---|
| `shot [-c N]` | 截取游戏窗口（被遮挡时仍可截）并输出图片路径 |
| `ui` | 打印当前屏幕栈与可见文本 |
| `logs [-n N] [-m MARK] [-g RE] [-x RE] [-r role] [-f]` | 查看多端合并时间线 |
| `mark NAME` | 在时间线中插入命名标记 |

## 网络控制

| 命令 | 说明 |
|---|---|
| `net` | 查看各客户端档位、地址与实测 ping |
| `net <profile>` | 统一设置档位：`off`、`good`、`medium`、`poor`、`awful` |
| `net <delay> [jitter] [loss]` | 统一设置自定义参数（延迟 ms、抖动 ms、丢包 %） |
| `net c2 poor`, `net c good c2 awful` | 按客户端分别设置 |
| `predict on\|off` | 切换本次会话的延迟补偿（不修改游戏存档设置） |

## 场景运行

| 命令 / 选项 | 说明 |
|---|---|
| `run --list` | 列出所有场景及其首行说明 |
| `run <name ..>\|all` | 运行指定或全部场景 |
| `--predict on,off` | 按延迟补偿开/关各跑一遍 |
| `--net good,poor` | 按网络档位各跑一遍；`good:poor` 为各客户端分别指定 |
| `--mods workshop-<id>,..\|none` | 为未显式指定服务器模组的场景注入模组 |
| `--repeat N` | 每项重复 N 次 |
| `--keep` | 通过的运行也保留报告 |
| `--log FILE` | 完整输出写入文件，结果摘要同时打印到终端 |
| `--skip-passed LOG,..` | 跳过给定日志中已通过的项（用于断点续跑） |
| `--dry` | 仅打印执行计划与预计耗时 |
| `--profile` | 统计各阶段耗时 |
| `-v` | 实时输出每一步 |
| `timings [word ..]` | 查看历史运行耗时（用于估算总时间） |
