<p align="center">
  <img src="docs/logo.png" width="140" alt="dst-debugger logo" />
</p>

<h1 align="center">dst-debugger</h1>

<p align="center">
  饥荒联机版（Don't Starve Together）模组的自动化测试与调试工具。<br/>
  <a href="README.en.md">English</a>
</p>

## 核心特性

- **Mod 热重载**：代码改动约 0.6 秒生效，Lua 报错不弹崩溃界面。
- **Lua 调试接口**：在客户端、服务器或模组环境中实时执行 Lua 并获取返回值。
- **多开客户端**：单机运行最多 9 个真实客户端连接同一专用服务器。
- **网络环境模拟**：每个客户端独立配置延迟、抖动与丢包（~40 ms 至 ~800 ms / 5% 丢包）。
- **CLI + Python 接口**：命令行控制调试流程，用 Python 编写自动化场景，按“延迟补偿开/关 × 网络档位”批量测试。

## 快速开始

> **环境要求**：Linux、Steam 版游戏本体与专用服务器、Python 3.11+（无第三方依赖）、`tmux`、`ip`/`tc`（需 `sudo`）、`luac`。详见[安装与配置](docs/setup.md)。

```sh
# 初始化并启动（首次约 80 秒，dstd 为 dst-debugger 简称）
cp debugger.example.toml debugger.toml
./dstd up
./dstd status

# 实时调试
./dstd c 'ThePlayer.prefab'       # 客户端执行 Lua
./dstd s '#AllPlayers'            # 服务器执行 Lua
./dstd shot                       # 截取游戏窗口
./dstd logs -n 20                 # 时间线末尾 20 行
./dstd hot                        # 热重载模组

# 场景测试与关闭
./dstd run smoke latency          # 运行内置场景
./dstd down                       # 存档并停止
```

## 接入你的模组

1. 在 `debugger.toml` 中指定模组仓库路径：

```toml
[mods.mymod]
repo = "../MyMod"
```

2. 在模组根目录创建 `dst-debugger.toml`：

```toml
modname   = "workshop-1234567890"         # 游戏加载目录名
release   = ["modinfo.lua", "modmain.lua", "scripts"]
hot       = ["scripts/mymod/"]            # 热重载路径
reload    = "return MyMod.Reload()"       # 热重载后的重建函数
scenarios = "test/rig/scenarios"          # 模组场景目录
```

## 编写测试场景

```python
"""砍倒三棵树。"""

def run(t):
    t.arena()                                       # 干净场地与角色
    t.give("axe")
    trees = t.spawn_row("evergreen", 3)
    ids = [e["id"] for e in trees]
    t.wait_replicated(ids)                          # 等待客户端同步实体
    t.mod(f"return MyMod.Chop({ids})")              # 触发模组逻辑
    t.wait_work("...检查树桩...", 60, "三棵树全部砍完")
```

```sh
./dstd run chop --predict on,off --net good,poor
```

## 文档

| 文档 | 内容 |
|---|---|
| [安装与配置](docs/setup.md) | 依赖、`debugger.toml`、模组清单 `dst-debugger.toml` |
| [命令速查](docs/commands.md) | 全部子命令与参数 |
| [日志与观察](docs/observing.md) | 截图、时间线、服务器控制台、报错恢复 |
| [网络模拟](docs/network.md) | 网络档位、单客户端链路、画面滞后检测 |
| [多客户端与联调](docs/multiplayer.md) | 多开测试、与其他服务器模组联调 |
| [主机模式](docs/host.md) | 不用专用服务器：客户端自己开世界，测试“自己开房” |
| [洞穴](docs/caves.md) | 第二个分片：场景在地下运行 |
| [场景编写](docs/scenarios.md) | 场景写法、助手方法、长时间运行 |
| [世界干预说明](docs/world.md) | 自动复活、清怪等少数非原版行为 |
| [工作原理](docs/internals.md) | 架构、目录结构、引擎特性 |
| [AGENTS.md](AGENTS.md) | AI 编程助手开发规范 |

## 注意事项

- **保持窗口可见**：完全被遮挡的游戏窗口帧率会降至 1 FPS，表现上等同于严重卡顿。
- **多开限制**：多开客户端通过 Steam 模拟器绕过单账号单会话限制，仅限本机离线测试。
- **卸载清理**：工具会在 `customcommands.lua` 中注入引导代码以接收 `127.0.0.1:18765` 的 Lua 指令；不用时运行 `./dstd uninstall` 移除。
