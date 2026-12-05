# 多客户端与联调

[English](en/multiplayer.md)

## 多客户端

单机最多可运行 9 个真实客户端连接同一专用服务器：

```sh
dstd clients 3            # 补足到 3 个客户端并自动进服选角
dstd up --clients 3       # 从零启动 3 个客户端
dstd c2 'ThePlayer.prefab'
dstd shot -c 3
dstd logs -r c2
dstd net c2 poor
dstd layout [monitor]     # 窗口等大并排摆放
dstd client stop -c 3     # `clients 1` 停止全部额外客户端
```

`hot`、`reload` 和 `debug` 会同步作用于所有运行该模组的客户端。

在场景中，文件顶部声明 `CLIENTS = 2` 即可拉起对应数量的客户端；`t.player(2)` 返回客户端 2 的控制对象（提供 `.arena()`、`.give()`、`.spawn_row()`、`.client()`、`.mod()`、`.server()`、`.teleport_to()`）。服务器侧助手中默认的“玩家”始终指客户端 1。

实现细节与限制：
- 客户端 1 通过 Steam 正常启动；其余客户端为独立配置目录的游戏进程。
- 服务器拒绝同账号重复登录，因此额外客户端运行在影子副本（`run/emu/c<n>/`）下，使用 Goldberg Steam Emulator 与独立 Steam ID。**此机制绕过 Steam 单账号单会话限制，仅限本机离线 LAN 集群测试**；额外客户端无 Klei 账号（无皮肤，不可联网）。
- 额外客户端要求客户端 1 在 Proton 下运行。

## 与其他服务器模组联调

```sh
dstd server mods on workshop-1234567890
dstd server mods on workshop-1234567890 some_option=5
dstd server mods off workshop-1234567890
dstd server mods            # 查看当前启用列表
dstd server restart         # 重启服务器加载模组
```

创意工坊模组默认从 Steam 库的创意工坊目录复制（需先订阅）；工具会自动写入服务器 `modoverrides.lua` 并同步到需要的客户端。

若模组不在本地创意工坊目录，或代码仅在服务器运行却在 `modinfo.lua` 中声明了 `all_clients_require_mod`，在 `debugger.toml` 中配置：

```toml
[server_mod_install."workshop-1234567890"]
source = "~/dst-servermods/workshop-1234567890"
server_only = true
```

若未订阅的创意工坊模组同时包含客户端代码（`all_clients_require_mod = true`），由于 Steam 会隐藏未订阅的 `workshop-*` 目录，可配置 `local_name`（非 `workshop-` 开头的普通目录名），工具会以本地模组名同步到服务器及全部客户端，关闭时自动清理：

```toml
[server_mod_install."workshop-1234567890"]
source = "~/dst-servermods/1234567890"
local_name = "my_test_mod"
```

也可用 `steamcmd +login anonymous +workshop_download_item 322330 <id> +quit` 免订阅下载，或直接用 `dstd server mods on <local_name> source=<dir>` 启用本地模组。

场景中的模组配置：

| 配置方式 | 说明 |
|---|---|
| `SERVER_MODS = {"workshop-<id>": {}}` | 该场景固定使用指定模组（选项写法同 `modoverrides.lua`） |
| `SERVER_MODS_NOT = ("workshop-<id>",)` | 沿用全局模组设置，但排除指定模组 |
| `dstd run --mods workshop-<id>,..\|none` | 为未显式声明模组的场景指定默认服务器模组 |

运行器会按所需服务器模组对场景分组，仅在切换组合时重启服务器。
