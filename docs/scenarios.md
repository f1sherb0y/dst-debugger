# 场景编写

[English](en/scenarios.md)

场景是定义 `run(t)` 的 Python 文件：在服务器搭建测试状态，由客户端触发模组逻辑，再在时限内断言服务器结果。运行器会按指定的“延迟补偿 × 网络档位”组合逐项执行。

模组场景存放在模组仓库中（通过 `dst-debugger.toml` 的 `scenarios` 指定）。本仓库 `scenarios/` 下的 4 个内置场景用于自检：`smoke`、`crash`、`latency`、`linkage`。

```python
"""砍倒三棵树。"""                          # 首行会显示在 `run --list`

def run(t):
    t.arena()                                  # 回到固定场地：清空背包与地面，设为白天
    t.give("axe")
    trees = t.spawn_row("evergreen", 3, spacing=3, dx=3, dz=2, stage=1)
    ids = [e["id"] for e in trees]             # 两端一致的网络 ID
    t.wait_replicated(ids)                     # 等待客户端同步实体
    t.mod(f"return MyMod.Chop({ids})")         # 在模组环境中执行 Lua
    seconds = t.wait_work("...检查树桩...", 60, "三棵树全部砍完")
    t.metrics["chop"] = f"{seconds:.1f}s"      # 输出到结果行
    t.wait_idle(15)
```

```sh
dstd run chop --predict on,off --net good,poor
```

```
PASS  chop           predict=on  net=good     11.5s  chop=6.8s
FAIL  chop           predict=off net=poor     62.1s  timed out after 60.0s waiting for 三棵树全部砍完
```

失败时会自动汇总高频异常（丢弃点击、丢弃动作、perform 失败、Lua 报错），并将完整现场保存到 `run/reports/<stamp>-<name>/`（时间线、异常摘要、截图、UI 文本、帧率记录）。加 `--keep` 可为通过的运行保留同样报告。

## 模块级配置

| 变量 | 说明 |
|---|---|
| `CLIENTS = 2` | 所需客户端数量 |
| `SERVER_MODS = {...}`、`SERVER_MODS_NOT = (...)` | 服务器模组配置（见[多客户端与联调](multiplayer.md)） |
| `EXPECT_CRASHES = True` | 允许本次运行出现预期内的 Lua 报错 |

## 助手方法

### 交互与断言

| 方法 | 说明 |
|---|---|
| `t.server(lua)`、`t.client(lua)`、`t.mod(lua)` | 在服务器、客户端、模组环境执行 Lua 并返回值 |
| `t.wait_server(expr, timeout, what)`、`t.wait_client(..)` | 每帧求值直到为真，返回耗时（秒） |
| `t.wait_work(expr, timeout, what)` | 等待模组产出结果；若模组已结束工作（`busy` 为假）而条件未满足则立即失败，按游戏 tick 计时 |
| `t.wait_idle(timeout)`、`t.busy()`、`t.stop()` | 控制被测模组生命周期（对应清单中的 `busy` 与 `stop`） |
| `t.check(condition, message)` | 条件不满足时以给定消息判失败 |
| `t.step(text)` | 在时间线写入步骤标记（`-v` 时实时打印） |
| `t.metrics[name] = value` | 将自定义指标附加到结果行 |
| `t.mark(name)`、`t.lines(mark, grep=, role=)` | 标记时间线并查询标记之后的日志 `(epoch_ms, tag, text)` |
| `t.shot(label)` | 立即截图并随报告保存（不会导致场景失败） |
| `t.refusals(reset=False)` | 返回服务器拒绝的动作计数（按动作 ID 分组） |

### 场景搭建

| 方法 | 说明 |
|---|---|
| `t.arena(clear=16, phase="day")` | 传送回固定场地、清空背包与周围地面、设定时段 |
| `t.give(prefab, count)`、`t.equip(prefab)` | 发放物品到背包 / 装备到手部或头部 |
| `t.hold(prefab, count, uses=)`、`t.clear_cursor()`、`t.cursor_count()` | 操控鼠标指针上的物品堆叠 |
| `t.wear_pack(prefab)`、`t.pack(prefab, count)`、`t.packed(prefab)`、`t.fill_pockets(leave=0)` | 穿戴容器并管理其中物品 |
| `t.spawn_row(prefab, count, spacing, dx, dz, **opts)` | 按偏移生成一排实体，返回实体描述列表 |
| `t.wait_replicated(ids)` | 等待客户端同步指定网络 ID |
| `t.pieces(prefab, radius=20)` | 统计角色周围散落物品总件数（累加堆叠） |
| `t.travel(x, z)` | 切回 `good` 链路完成远距离传送后再恢复原链路 |
| `t.put_on_boat()`、`t.leave_boat(boat)` | 在附近开阔海面生成船并上船 / 下船返回 |
| `t.night_fire()` | 在场地放置燃烧的火坑 |
| `t.become(character)` | 临时切换客户端 1 的角色，结束后自动还原 |
| `t.straight_camera()` | 临时对齐镜头到世界坐标轴，结束后自动还原 |
| `t.player(n)` | 获取客户端 `n` 的控制对象（见[多客户端与联调](multiplayer.md)） |

- `from dbg.scenario import each, existing, lua, Fail` 提供 ID 列表表达式构造、Python→Lua 字面量转义与失败异常。
- 游戏内 `dbg.*` 提供底层助手（`dbg.by_id`、`dbg.near`、`dbg.count`、`dbg.inventory`、`dbg.spawn`、`dbg.teleport`、`dbg.darkness`、`dbg.refusals`、`dbg.light_watch`、`dbg.anim_watch` 等），详见 `lua/prelude_*.lua`。

编写约束：
- 避免将目标生成在穿过角色的直线上，以免角色直走撞障卡死（`spawn_row` 默认 `dz=2`）。
- 场景运行期间客户端键盘输入会被隔离，不会干扰点击语义。

## 模组自定义助手

在清单 `helpers` 指定的 Python 文件中继承 `dbg.scenario.T`，所有场景会自动获得该子类实例：

```python
from dbg.scenario import T as RigT, lua

class T(RigT):
    def chop(self, ids):
        self.wait_replicated(ids)
        return self.mod(f"return MyMod.Chop({lua(ids)})")

    def cleanup(self):                    # 每个场景结束后自动调用
        self.mod("MyMod.ResetOptions()")
        super().cleanup()
```

如需扩展 `t.player(n)`，在子类中定义继承自 `dbg.scenario.Player` 的 `T.Player`。

## 批量与长时间运行

- `--log FILE`：完整输出写入文件，终端保留结果摘要。
- `--skip-passed a.log,b.log`：配合相同参数，跳过已通过的项，适合中断续跑。
- `--dry`：仅打印执行计划与分链路预计耗时（耗时数据来自 `run/timings.json`，可用 `dstd timings` 查看）。
- `--profile`：统计每项运行的时间分布（模组工作、各助手、sleep、框架开销）；若模组工作占比低于一半，说明准备阶段过重。
- 进度每秒写入 `run/live_status.txt`；运行 `python3 -m dbg.obs_overlay` 可接入 OBS 文本源（配置见 `debugger.toml` 的 `[obs]`，`--remove` 移除）。
