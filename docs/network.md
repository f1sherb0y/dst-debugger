# 网络

[English](en/network.md)

每个客户端到服务器都有自己的链路，所以每个玩家可以处在不同的网络环境。

```sh
dst-debugger net                               # 每个客户端的档位、地址和实测 ping
dst-debugger net poor                          # 所有客户端
dst-debugger net 120 30 1                      # 所有客户端：延迟 ms、抖动 ms、丢包 %
dst-debugger net c2 poor                       # 只设客户端 2
dst-debugger net c good c2 150 40 1 c3 awful   # 三个玩家，三种网络
dst-debugger run rivals --net good:poor        # 场景：每个客户端一个档位
```

| 网络档位 | 延迟 | 抖动 | 丢包 | 游戏内 ping |
|---|---|---|---|---|
| `off` | 0 | 0 | 0 | ~0 |
| `good` | 20 ms | 5 ms | 0% | ~40 ms |
| `medium` | 80 ms | 20 ms | 0.5% | ~160 ms |
| `poor` | 200 ms | 60 ms | 2% | ~400 ms |
| `awful` | 400 ms | 150 ms | 5% | ~800 ms |

数值均为单向。客户端连接中也可以切换链路。档位会被记住，供下次 `up` 使用。

`dst-debugger predict on|off` 为本次会话开关游戏的延迟补偿；不会改动游戏自己的设置。

## 实现方式

链路的延迟、抖动和丢包在独立的网络命名空间（`dstq`）中进行；`lo` 和其他所有网卡都不受影响。命名空间中的中继为每个客户端分配一个地址，每个地址对应一个 netem 队列，只对该客户端的数据包加延迟，双向都生效。`debugger.toml` 中的 `netem_extra` 会追加到每条规则后（`"rate 1gbit"` 可保持数据包顺序；不加的话抖动会让包乱序，比大多数真实链路更苛刻）。

在客户端执行 `dbg.probe("x")`，会在该客户端记录 `probe send x`，在服务器记录 `probe recv x`：两者的时间差就是该客户端的延迟。`latency` 场景就用这种方式检查每个客户端的链路。

## 在丢包链路上测量

- 丢一个包会让游戏的传输层停顿约一秒。在 `poor` 和 `awful` 上，单次结果会有一两秒的波动：请重复多次，比较中位数。
- 切换到更快的档位后，停顿还会持续最多一分钟。请按从快到慢的顺序运行（`--net good,poor,awful` 就是这样）。
- 场景的链路设置在第一次点击前 3 秒生效：游戏自己的 ping 数值要这么久才跟上变化。

## 客户端看到的画面有多旧

时间线把服务器上的每个动作结果（`flag ok`）与客户端看到它的时刻（`flag seen`）配对。保留下来的报告会写成

```
view client: results seen 0.30 s after the server (median of 19), worst 0.9 s at 17:57:02.435, 0 over 2 s
```

晚于 2 秒的结果会打印在场景那一行下方，格式为 `link: the client's picture of the world was up to N s old`（客户端看到的画面落后 N 秒）。这样的运行无法用来评判任何客户端侧的自动化。

已知原因：

- 服务器要发送一片新区域（远距离传送、快速的船），而慢速链路上数据流积压。场景用 `t.travel()` 在 good 链路上进行远途移动。
- 机器内存或 I/O 不足，中继停住了。中继会记录这一点（`run/relay.log`），运行结果中会带有 `rig: the relay stood still N time(s) ..`。

出现 `link:` 行时，请运行 `linkage` 场景：如果它也延迟，原因就在链路或机器上。
