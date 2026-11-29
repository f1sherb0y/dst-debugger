# 多客户端与其他服务器模组

[English](en/multiplayer.md)

## 多客户端

最多可有九个真实游戏客户端连接同一个服务器：

```sh
dst-debugger clients 3            # 再启动两个，加入并选择角色
dst-debugger up --clients 3       # 同上，但从零开始
dst-debugger c2 'ThePlayer.prefab'
dst-debugger shot -c 3
dst-debugger logs -r c2
dst-debugger net c2 poor
dst-debugger layout [monitor]     # 等大的窗口并排摆放
dst-debugger client stop -c 3     # `clients 1` 会停掉所有额外客户端
```

`hot`、`reload` 和 `debug` 作用于所有运行被测模组的客户端。

在场景中，文件开头的 `CLIENTS = 2` 会让指定数量的客户端进入世界，`t.player(2)` 即客户端 2 及其角色（`.arena()`、`.give()`、`.spawn_row()`、`.client()`、`.mod()`、`.server()`、`.teleport_to()`）。服务器端助手函数中的“玩家”指第一个客户端的角色。

工作方式：

- 第一个客户端是常规客户端，通过 Steam 启动。其余客户端是同一游戏的另一个进程，使用各自独立的设置文件夹。
- 服务器会拒绝同一用户 id 的第二个连接。因此额外客户端运行在游戏的影子副本（`run/emu/c<n>/`）中，使用 Goldberg Steam Emulator 和独立的 Steam id。**这绕开了 Steam 每个许可证只能有一个会话的限制，不符合 Steam 的条款，仅限本地离线测试。** 它之所以可行，只因为测试台的服务器是离线局域网集群；额外客户端没有 Klei 账号（没有皮肤，也不能联网）。
- 额外客户端要求第一个客户端通过 Proton 运行。

## 服务器上的其他模组

针对另一个模组测试：

```sh
dst-debugger server mods on workshop-1234567890
dst-debugger server mods on workshop-1234567890 some_option=5
dst-debugger server mods off workshop-1234567890
dst-debugger server mods            # 当前启用的模组
dst-debugger server restart         # 模组在服务器启动时加载
```

创意工坊模组从 Steam 库的创意工坊文件夹复制：请先在 Steam 中订阅。测试台会写入服务器的 `modoverrides.lua`，并给每个需要该模组的客户端复制一份。

如果模组不在本地，或者它的代码只在服务器上运行、而 `modinfo.lua` 却要求所有客户端都安装，就在 `debugger.toml` 中描述它：

```toml
[server_mod_install."workshop-1234567890"]
source = "~/dst-servermods/workshop-1234567890"
server_only = true
```

（`steamcmd +login anonymous +workshop_download_item 322330 <id> +quit` 可以不订阅直接下载模组。）

在场景中：

| | |
|---|---|
| 文件中的 `SERVER_MODS = {"workshop-<id>": {}}` | 场景恰好使用这些模组运行（选项写法同 `modoverrides.lua`） |
| `SERVER_MODS_NOT = ("workshop-<id>",)` | 场景使用其他场景所用的模组，但去掉这些 |
| `run --mods workshop-<id>,..` 或 `--mods none` | 用于没有指定模组的场景 |

轮到某个场景时，如果服务器正运行着其他模组，运行器会重启服务器，并把要求相同模组的场景放在一起运行。
