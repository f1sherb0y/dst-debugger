# 安装与配置

[English](en/setup.md)

## 环境要求

- **系统**：Linux（Wayland 或 X11；游戏在 XWayland 下以 X 窗口运行）。
- **游戏**：Steam 版《饥荒联机版》及专用服务器（客户端可用 Proton，服务器用原生版）。
- **Python**：3.11+，核心工具仅用标准库（可选的 `python3 -m dbg.obs_overlay` 需要 `websockets`，推荐 `websockets >= 14`）。
- **系统工具**：`tmux`、`ip`/`tc`（iproute2，需 `sudo`）、`luac`（Lua 5.1），且 `steam` 在 `PATH` 中。
- **可选工具**：截图需 `xwd` + ImageMagick（`magick`）；窗口排布需 `wmctrl` + `xrandr`；服务器日志窗口默认用 `xterm`。

## 首次启动

```sh
git clone <this repository> && cd dst-debugger
cp debugger.example.toml debugger.toml   # 按本机环境修改
./dstd up                                # 首次启动约 80 秒
```

`dstd up` 会自动完成引导注入（`customcommands.lua`，可用 `dstd uninstall` 移除）、创建测试集群 `DSTDebugger` 与独立网络命名空间、启动服务器与客户端、进服并选好角色。

`dstd` 是 `dst-debugger` 的简称。

## 游戏更新之后

游戏客户端在下一次启动时由 Steam 更新（`dstd client restart` 就是一次启动）；专用服务器是另一个 Steam 应用，按 Steam 自己的节奏更新。两者版本不一致时客户端进不了服：`dstd status` 和 `dstd up` 会提示 `build mismatch`。立即更新服务器：

```sh
HOME=/tmp/steamcmd-home steamcmd +force_install_dir "<库>/steamapps/common/Don't Starve Together Dedicated Server" \
         +login anonymous +app_update 343050 +quit
```

（也可用 Steam 客户端界面更新；若直接以默认 `HOME` 运行 `steamcmd`，Linux 版 `steamcmd` 会覆写 `~/.local/share/Steam/config/libraryfolders.vdf`，导致桌面 Steam 丢失附加库目录，需在设置→存储中重新添加。）

集群、模组和引导脚本都不在该目录下，更新不影响它们。想知道一次更新改了哪些游戏规则，对比两个版本的 `data/databundles/scripts.zip` 即可。

## `debugger.toml`（本机配置）

不纳入 git。支持覆盖 `dbg/config.py` 中 `DEFAULTS` 的任意键；路径支持 `~` 或相对仓库根目录。

| 键 | 说明 | 默认值 |
|---|---|---|
| `steam_library` | 游戏所在的 Steam 库路径 | 自动从 Steam 库列表查找；环境变量 `STEAM_LIBRARY` 优先 |
| `admins` | 测试服管理员 Klei ID 列表（`KU_...`） | 无 |
| `character` | 自动选择的角色 | `wilson` |
| `default_profile` | 首次启动的默认网络档位 | `good` |
| `host_ip`, `ns_ip` | 独立网络命名空间子网 | `10.99.0.1`, `10.99.0.2` |
| `server_window` | 启动服务器时自动打开日志窗口 | `false` |
| `host_world` | [主机模式](host.md)测试世界的名称（按名称查找存档位） | `dst-debugger host` |
| `[mods.<name>] repo` | 被测模组仓库路径 | 无 |
| `default_mod` | 未指定 `--mod` 时的默认模组 | 仅配置一个模组时自动选中 |
| `[server_mod_install."workshop-<id>"]` | 非创意工坊目录服务器模组的 `source` 路径与 `server_only` 标记 | 无 |
| `[obs]` | 直播状态字幕的 OBS 文本源配置 | 见 `dbg/config.py` |

- 找不到游戏时 `up` 会提示设置 `steam_library`。
- 若本机 VPN 占用了 `10.0.0.0/8` 导致客户端无法连入，更换 `host_ip`/`ns_ip` 后依次执行：
  `sudo ip netns del dstq && ./dstd daemon restart && ./dstd server restart && ./dstd up`。

## `dst-debugger.toml`（模组配置）

放在模组仓库根目录，随模组仓库维护。`debugger.toml` 只需登记仓库路径：

```toml
[mods.mymod]
repo = "../MyMod"
```

模组清单示例：

```toml
# MyMod/dst-debugger.toml
modname   = "workshop-1234567890"
release   = ["modinfo.lua", "modmain.lua", "scripts"]
hot       = ["scripts/mymod/"]
reload    = "return MyMod.Reload()"
busy      = "return MyMod.working"
stop      = "MyMod.Stop(reason)"
scenarios = "test/rig/scenarios"
helpers   = "test/rig/helpers.py"
```

路径均相对于模组仓库根目录；Lua 片段在客户端的该模组环境中执行（可访问模组全局变量及 `GLOBAL`）。

| 键 | 说明 |
|---|---|
| `modname` | 游戏加载该模组的目录名（`workshop-<id>` 或 `mods/` 下目录名）。**必填** |
| `release` | 组成发布版的文件和目录 |
| `dist` | `sync` 的输出目录（默认 `dist/<仓库名>`） |
| `deploy` | 部署到游戏的路径（`workshop-<id>` 默认指向创意工坊目录，否则为 `mods/<modname>`；支持 `{steam_library}` 占位符） |
| `hot` | 允许热重载的路径；其余改动需 `reload` |
| `reload` | 热重载后重建状态的 Lua 代码；返回 `true`，或 `false, err` |
| `dev_init`, `dev_reset` | 进入世界时执行的初始化 Lua（如开启调试日志）及其撤销 |
| `ready` | 模组就绪时返回 `true` 的 Lua |
| `busy` | 模组运行中返回 `true` 的 Lua |
| `stop` | 中止模组当前任务的 Lua；可读取局部变量 `reason` |
| `net_changed` | 场景切换网络档位时执行的 Lua |
| `scenarios` | 模组测试场景目录 |
| `helpers` | 模组自定义场景助手（Python 文件） |

在 `debugger.toml` 的 `[mods.<name>]` 中配置同名键可覆盖清单设置（例如本机使用不同的 `deploy` 路径）。
