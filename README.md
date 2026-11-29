# dst-debugger

[English](README.en.md)

饥荒联机版（Don't Starve Together）模组的测试台：在一台机器上运行真实的游戏客户端和专用服务器，两者之间是一条可调延迟、抖动和丢包的链路，用脚本化的场景自动测试你的模组。

## 能做什么

- **一条命令启动**：`dst-debugger up` 启动服务器和游戏、自动进入世界并选好角色，全程不用点鼠标。
- **在游戏里执行 Lua**：客户端、服务器、模组自己的环境都可以。
- **热重载**：改完代码约 0.6 秒后在运行中的游戏里生效。
- **一条时间线**：客户端和服务器各自做了什么，合并成一份毫秒级日志。
- **模拟网络**：每个客户端有自己的链路，从 `good`（约 40 ms）到 `awful`（约 800 ms、5% 丢包）。
- **多个客户端**：最多 9 个真实客户端连同一个服务器。
- **场景测试**：用 Python 写场景，按“延迟补偿开/关 × 链路”逐项运行，失败时留下时间线和截图。
- **报错不中断**：Lua 报错不会弹出游戏的错误界面，改好文件热重载即可。

## 快速开始

```sh
cp debugger.example.toml debugger.toml    # 本机设置，见下
./dst-debugger up                         # 启动全部，约 80 秒
./dst-debugger status                     # 现在什么在运行
./dst-debugger c 'ThePlayer.prefab'       # 在客户端执行 Lua
./dst-debugger s '#AllPlayers'            # 在服务器执行 Lua
./dst-debugger shot                       # 给游戏窗口截图
./dst-debugger logs -n 20                 # 合并时间线的最后 20 行
./dst-debugger hot                        # 把模组的改动热重载进游戏
./dst-debugger run smoke latency          # 运行场景
./dst-debugger down                       # 存档并全部停止
```

`dstd` 是 `dst-debugger` 的简写。

## 接入你的模组

测试台不认识任何具体的模组，模组自己说明自己。只需两处：

在测试台的 `debugger.toml` 里写上模组仓库的位置：

```toml
[mods.mymod]
repo = "../MyMod"
```

在模组仓库的根目录放一个 `dst-debugger.toml`：

```toml
modname = "workshop-1234567890"           # 游戏加载模组的文件夹名
release = ["modinfo.lua", "modmain.lua", "scripts"]
hot     = ["scripts/mymod/"]              # 可以热重载的路径
reload  = "return MyMod.Reload()"         # 热重载后重建模组的 Lua
scenarios = "test/rig/scenarios"          # 模组自己的场景
```

## 写一个场景

```python
"""砍三棵树。"""

def run(t):
    t.arena()                                   # 干净的场地和角色
    t.give("axe")
    trees = t.spawn_row("evergreen", 3)
    ids = [e["id"] for e in trees]
    t.wait_replicated(ids)                      # 等客户端也看到这些树
    t.mod(f"return MyMod.Chop({ids})")          # 在模组环境里执行 Lua
    t.wait_work("...全是树桩...", 60, "三棵树砍完")
```

```sh
./dst-debugger run chop --predict on,off --net good,poor
```

## 文档

| | |
|---|---|
| [安装与配置](docs/setup.md) | 环境要求、`debugger.toml`、模组清单 `dst-debugger.toml` |
| [命令](docs/commands.md) | 全部命令速查 |
| [观察](docs/observing.md) | 截图、时间线、服务器控制台、报错恢复 |
| [网络](docs/network.md) | 网络档位、每个客户端的链路、客户端画面滞后 |
| [多客户端与服务器模组](docs/multiplayer.md) | 多个玩家、和别的服务器模组一起测 |
| [场景](docs/scenarios.md) | 写场景、助手函数、长时间运行 |
| [测试台对世界做了什么](docs/world.md) | 自动复活、清怪等少数例外 |
| [工作原理](docs/internals.md) | 结构、目录、引擎的坑 |
| [AGENTS.md](AGENTS.md) | 给 AI 编程助手的开发说明 |

## 环境要求

Linux；通过 Steam 安装的游戏本体和专用服务器；Python 3.11+（无第三方依赖）；`tmux`、`ip`/`tc`（需要 `sudo`）、`luac`。详见[安装与配置](docs/setup.md)。

## 须知

- 游戏窗口必须保持可见：被完全遮住的窗口每秒只跑一帧，看起来像网络极差。
- 多开客户端借助 Steam 模拟器绕过“一个账号一个会话”的限制，不符合 Steam 的条款，只能用于本机离线测试。
- 测试台会在游戏的 `customcommands.lua` 里写入引导代码，执行本机 `127.0.0.1:18765` 发来的 Lua。不用时运行 `dst-debugger uninstall`。
