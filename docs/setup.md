# 安装与配置

[English](en/setup.md)

## 环境要求

- Linux，使用 Wayland 或 X11（游戏窗口在 XWayland 下是 X 窗口）。
- 通过 Steam 安装的《饥荒联机版》及其专用服务器。客户端可以在 Proton 下运行，服务器使用原生版本。
- Python 3.11 或更高版本。不需要任何 Python 包（只有 `python3 -m dbg.obs_overlay` 需要 `websockets`）。
- `tmux`、`ip` 和 `tc`（iproute2，需要 `sudo`）、`luac`（Lua 5.1），以及 `PATH` 中的 `steam`。
- 截图需要 `xwd` 和 ImageMagick（`magick`）；窗口布局需要 `wmctrl` 和 `xrandr`；服务器控制台窗口用 `xterm`（可选）。

## 首次启动

```sh
git clone <this repository> && cd dst-debugger
cp debugger.example.toml debugger.toml     # 然后编辑：见下文
./dst-debugger up
```

`up` 不需要任何点击。它会把引导代码写入游戏的 `customcommands.lua`（`dst-debugger install`；`uninstall` 可移除），创建测试集群（`DSTDebugger`）和用于模拟链路的网络命名空间，启动服务器，通过 Steam 启动游戏，加入并选好角色。从零开始到进入世界约需 80 秒。

`dstd` 是 `dst-debugger` 的简短别名。

## `debugger.toml`：本机配置

不纳入 git。可以设置 `dbg/config.py` 中 `DEFAULTS` 的每个键；路径可以以 `~` 开头，也可以相对于测试台所在目录。

| 键 | 含义 | 默认值 |
|---|---|---|
| `steam_library` | 存放游戏的 Steam 库 | 从 Steam 自己的库列表中查找；环境变量 `STEAM_LIBRARY` 优先 |
| `admins` | 在测试台服务器上担任管理员的 Klei 用户 ID（`KU_...`） | 无 |
| `character` | 测试台选择的角色 | `wilson` |
| `default_profile` | 全新启动时的网络档位 | `good` |
| `host_ip`, `ns_ip` | 测试台自己的子网 | `10.99.0.1`, `10.99.0.2` |
| `server_window` | 在终端窗口中打开服务器控制台 | `false` |
| `[mods.<name>] repo` | 被测模组的工作副本 | 无 |
| `default_mod` | 不带 `--mod` 时命令默认指向的模组 | 唯一的那个模组 |
| `[server_mod_install."workshop-<id>"]` | 不在创意工坊目录中的服务器模组的 `source`（文件夹）和 `server_only` | 无 |
| `[obs]` | 直播字幕所用的 OBS 文本源 | 见 `dbg/config.py` |

找不到游戏时，`up` 会提示：请设置 `steam_library`。

如果 VPN 路由了 10.0.0.0/8，客户端就连不上测试台：换一个子网，然后执行 `sudo ip netns del dstq`、`dst-debugger daemon restart`、`dst-debugger server restart`、`dst-debugger up`。

## `dst-debugger.toml`：模组配置

放在模组仓库的根目录，随模组一起走。`debugger.toml` 只需指明仓库位置：

```toml
[mods.mymod]
repo = "../MyMod"
```

```toml
# MyMod/dst-debugger.toml
modname = "workshop-1234567890"
release = ["modinfo.lua", "modmain.lua", "scripts"]
hot     = ["scripts/mymod/"]
reload  = "return MyMod.Reload()"
busy    = "return MyMod.working"
stop    = "MyMod.Stop(reason)"
scenarios = "test/rig/scenarios"
helpers   = "test/rig/helpers.py"
```

路径都相对于模组仓库。这里的“Lua”在客户端上该模组自己的环境中运行（可以访问它的全局变量和 `GLOBAL`）。

| 键 | 含义 |
|---|---|
| `modname` | 游戏加载该模组所用的文件夹（`workshop-<id>`，或 `mods/` 下的某个文件夹）。必填 |
| `release` | 组成发布版模组的文件和文件夹 |
| `dist` | `sync` 构建发布版的位置（默认 `dist/<repo name>`） |
| `deploy` | 游戏加载该模组的位置（默认：`workshop-<id>` 对应创意工坊目录，否则为游戏的 `mods/<modname>`）；`{steam_library}` 会被替换 |
| `hot` | 热重载可以接管的路径；其他路径需要 `reload` |
| `reload` | 热重载之后重建模组的 Lua；返回 `true`，或返回 `false` 和错误信息 |
| `dev_init`, `dev_reset` | 每次进入世界时运行的 Lua（比如打开调试输出），以及它的撤销 |
| `ready` | 模组可用时返回 true 的 Lua |
| `busy` | 模组正在工作时返回 true 的 Lua |
| `stop` | 结束模组当前工作的 Lua；局部变量 `reason` 说明原因 |
| `net_changed` | 某次运行切换网络档位时运行的 Lua |
| `scenarios` | 模组场景所在的文件夹 |
| `helpers` | 存放模组自己的场景助手函数的 Python 文件 |

如果 `debugger.toml` 的 `[mods.<name>]` 下也给了某个键，则以它为准（用于某台机器上不同的 `deploy`）。
