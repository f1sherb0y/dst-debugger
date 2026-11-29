# 场景

[English](en/scenarios.md)

场景是带有 `run(t)` 的 Python 文件。服务器搭建出一种局面，客户端通过模组执行被测的操作，场景在时限内检查服务器随后的状态。它针对运行中的测试台执行，每种延迟补偿与链路的组合各跑一次。

模组自己的场景放在模组的仓库里（在其 `dst-debugger.toml` 的 `scenarios` 中指定）。本仓库 `scenarios/` 下的四个场景用于测试测试台本身，不需要模组：`smoke`、`crash`、`latency`、`linkage`。

```python
"""砍三棵树。"""                          # 第一行：`run --list` 会显示它

def run(t):
    t.arena()                                  # 回到固定场地：全新角色、清空地面、早晨
    t.give("axe")
    trees = t.spawn_row("evergreen", 3, spacing=3, dx=3, dz=2, stage=1)
    ids = [e["id"] for e in trees]             # 网络 id：两端相同
    t.wait_replicated(ids)                     # 客户端也已有这些实体
    t.mod(f"return MyMod.Chop({ids})")         # 在模组环境中运行 Lua
    seconds = t.wait_work("...all stumps...", 60, "all trees to be chopped")
    t.metrics["chop"] = f"{seconds:.1f}s"      # 显示在结果行中
    t.wait_idle(15)
```

```sh
dst-debugger run chop --predict on,off --net good,poor
```

```
PASS  chop           predict=on  net=good     11.5s  chop=6.8s
FAIL  chop           predict=off net=poor     62.1s  timed out after 60.0s waiting for all trees to be chopped
```

失败时，会打印常见嫌疑项（被丢弃的点击、被丢弃的动作、失败的 perform、错误）中重复最多的几行，并留下 `run/reports/<stamp>-<name>/`：本次运行的时间线、这些症状、游戏截图、屏幕上的文字，以及各端的运行节奏。`--keep` 会让通过的运行也保留报告。

## 模块设置

| 文件开头 | 含义 |
|---|---|
| `CLIENTS = 2` | 场景需要这么多客户端 |
| `SERVER_MODS = {...}`、`SERVER_MODS_NOT = (...)` | 服务器模组（[多客户端](multiplayer.md)） |
| `EXPECT_CRASHES = True` | 运行期间的 Lua 错误是预期之内的 |

## 助手函数

与游戏交互：

| 助手 | 作用 |
|---|---|
| `t.server(lua)`、`t.client(lua)`、`t.mod(lua)` | 分别在服务器、客户端、模组环境中运行 Lua；返回其值 |
| `t.wait_server(expr, timeout, what)`、`t.wait_client(..)` | 等到表达式为真；在游戏内每帧检查，返回所用秒数 |
| `t.wait_work(expr, timeout, what)` | 同上，用于等待模组工作应产生的结果：若模组已完成（`busy`）而结果仍未出现，则立即失败。按 tick 计时 |
| `t.wait_idle(timeout)`、`t.busy()`、`t.stop()` | 被测模组：等它完成、查询它、结束它（用其清单中的 `busy` 和 `stop`） |
| `t.check(condition, message)` | 以该消息让场景失败 |
| `t.step(text)` | 在时间线中记一条备注（用 `-v` 打印） |
| `t.metrics[name] = value` | 显示在结果行中 |
| `t.mark(name)`、`t.lines(mark, grep=, role=)` | 自某个标记以来的时间线，格式为 `(epoch ms, tag, text)` |
| `t.shot(label)` | 此刻的游戏截图，随本次运行保留；绝不会使运行失败 |
| `t.refusals(reset=False)` | 服务器拒绝的角色动作，按动作 id 统计 |

搭建环境：

| 助手 | 作用 |
|---|---|
| `t.arena(clear=16, phase="day")` | 角色回到固定场地（出生点附近），身无一物，周围地面清空，时钟已设置 |
| `t.give(prefab, count)`、`t.equip(prefab)` | 放入背包；把新物品放到手上或头上 |
| `t.hold(prefab, count, uses=)`、`t.clear_cursor()`、`t.cursor_count()` | 光标上的一叠物品 |
| `t.wear_pack(prefab)`、`t.pack(prefab, count)`、`t.packed(prefab)`、`t.fill_pockets(leave=0)` | 穿戴的背包及放进去的东西 |
| `t.spawn_row(prefab, count, spacing, dx, dz, **opts)` | 在场地旁按偏移生成一排实体；返回它们的描述 |
| `t.wait_replicated(ids)` | 等到客户端拥有服务器生成的实体 |
| `t.pieces(prefab, radius=20)` | 角色周围散落的物件，堆叠数量已累加 |
| `t.travel(x, z)` | 远距离传送，在 good 链路上进行 |
| `t.put_on_boat()`、`t.leave_boat(boat)` | 在出生点附近的开阔海面放一条船并让角色上船，以及下船返回 |
| `t.night_fire()` | 在场地放一个燃烧的火坑，供夜间工作使用 |
| `t.become(character)` | 第一个客户端改玩另一个角色；运行结束后恢复 |
| `t.straight_camera()` | 沿世界坐标轴方向看；运行结束后恢复 |
| `t.player(n)` | 客户端 n 及其角色（[多客户端](multiplayer.md)） |

`from dbg.scenario import each, existing, lua, Fail` 可得到针对 id 列表的 Lua 表达式、Python 到 Lua 的引号转义，以及失败异常。

游戏内的 `dbg.*` 提供同样的构件，还有更多（`dbg.by_id`、`dbg.near`、`dbg.count`、`dbg.inventory`、`dbg.spawn`、`dbg.teleport`、`dbg.darkness`、`dbg.refusals`、`dbg.light_watch`、`dbg.anim_watch` ..）：见 `lua/prelude_common.lua`、`prelude_server.lua`、`prelude_client.lua`。

规则：

- 不要把目标放在穿过玩家的直线上：角色正面撞上障碍物会卡住。`spawn_row` 默认 `dz=2`。
- 两个场景都要用的助手只写一次再导入，不要复制。
- 场景运行期间，客户端的输入是隔离的：键盘不会改变点击的含义。

## 模组自己的助手

同一模组的所有场景共有的操作，归模组自己负责。清单里 `helpers` 指定的文件定义一个继承自测试台 `T` 的类 `T`，每个场景拿到的都是这个类：

```python
from dbg.scenario import T as RigT, lua

class T(RigT):
    def chop(self, ids):
        self.wait_replicated(ids)
        return self.mod(f"return MyMod.Chop({lua(ids)})")

    def cleanup(self):                    # 每个场景结束后，运行器会调用它
        self.mod("MyMod.ResetOptions()")
        super().cleanup()
```

`T.Player` 是 `t.player(n)` 所用的类；同样从 `dbg.scenario.Player` 继承它。

## 长时间运行

- `--log FILE` 把所有输出写入文件；结果行仍会输出到终端。
- `--skip-passed first.log,second.log` 配合相同的参数，只运行在这些日志中未通过的场景。
- `--dry` 打印计划及其按链路预计的耗时。
- 剩余时间根据之前每次运行的耗时估算（`run/timings.json`；`dst-debugger timings`）。
- `--profile` 打印每次运行的时间花在哪里：模组工作（`busy`）、各个助手、场景自己的 sleep、运行前后的运行器。模组所占比例不到一半时，应缩短准备阶段。
- 进度每秒写入 `run/live_status.txt`。`python3 -m dbg.obs_overlay` 把该文件作为文本源显示在 OBS 中（见 `debugger.toml` 的 `[obs]`；`--remove` 可移除）。
