# 网络模拟

[English](en/network.md)

每个客户端拥有独立链路，可同时模拟不同网络条件。

```sh
dstd net                               # 查看各客户端档位、地址与实测 ping
dstd net poor                          # 所有客户端设为 poor
dstd net 120 30 1                      # 所有客户端：单向延迟 120 ms、抖动 30 ms、丢包 1%
dstd net c2 poor                       # 仅设置客户端 2
dstd net c good c2 150 40 1 c3 awful   # 三个客户端分别配置
dstd run rivals --net good:poor        # 场景中按客户端指定档位
```

| 档位 | 单向延迟 | 抖动 | 丢包率 | 游戏内 ping |
|---|---|---|---|---|
| `off` | 0 | 0 | 0 | ~0 |
| `good` | 20 ms | 5 ms | 0% | ~40 ms |
| `medium` | 80 ms | 20 ms | 0.5% | ~160 ms |
| `poor` | 200 ms | 60 ms | 2% | ~400 ms |
| `awful` | 400 ms | 150 ms | 5% | ~800 ms |

支持在客户端在线时热切换，档位会被记录并在下次 `up` 时沿用。

`dstd predict on|off` 仅切换本次会话的延迟补偿，不改动游戏存档设置。

## 实现原理

限速与丢包隔离在独立网络命名空间 `dstq` 中，不影响 `lo` 或宿主机网卡。命名空间内的中继为每个客户端分配独立地址与 `netem` 队列，双向生效。

- `debugger.toml` 的 `netem_extra` 会附加到每条 `tc netem` 规则末尾（例如 `"rate 1gbit"` 可避免抖动引发乱序；默认不加时抖动会产生乱序，比多数真实链路更严苛）。
- 在客户端调用 `dbg.probe("x")` 会在两端分别打印 `probe send x` 与 `probe recv x`，差值即单向延迟；内置 `latency` 场景据此校验链路。

## 丢包链路测量建议

- 游戏传输层每次丢包会停顿约 1 秒。`poor`/`awful` 下单次结果波动较大，应多次重复取中位数。
- 从慢档切回快档后，传输层停顿最长会残留约 1 分钟，建议按从快到慢的顺序测试（如 `--net good,poor,awful`）。
- 场景切换链路后需等待 3 秒再执行首次操作，让游戏内部的 ping 统计完成收敛。

## 客户端画面滞后检测

时间线会自动配对服务器的动作结果（`flag ok`）与客户端看到该结果的时刻（`flag seen`）。保留的报告中会输出：

```
view client: results seen 0.30 s after the server (median of 19), worst 0.9 s at 17:57:02.435, 0 over 2 s
```

若出现超过 2 秒的滞后，结果下方会打印 `link: the client's picture of the world was up to N s old`。该次运行不能用于评判客户端侧自动化逻辑。

常见原因：
- **新区域数据流积压**：远距离传送或高速航行在慢速链路上会阻塞同步；场景中远途移动请使用 `t.travel()`（会在 `good` 链路上完成移动）。
- **宿主机资源卡顿**：内存或 I/O 吃紧导致中继停顿，日志写入 `run/relay.log`，运行结果会附带 `rig: the relay stood still N time(s) ..`。

出现 `link:` 提示时可运行 `linkage` 场景排查：若它同样滞后，则问题在链路或宿主机而非模组。
