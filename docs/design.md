# txe2e 系统验收与旁路压测设计

编写用例时，先确定需要哪些进程、玩家要发起哪些操作，以及从哪里确认效果。系统验收使用 pytest 和普通 txbot。旁路压测单独启动 txbench。两条路径都由 txe2e 编排，玩家进程只连接目标服务。

## 制品与运行边界

```text
构建机
  txgame  cmd/package-acceptance.py → 服务归档、clusterctl、按需选取的探针
  txbot   tools/package-player.sh   → 普通玩家程序或 txbench
                 ↓ 核对平台、来源、相对路径和 SHA-256
运行机
  pytest           → program.tar.gz、clusterctl、txbot、用例所需探针
  managed          → program-bench.tar.gz、clusterctl、txbench
  external         → txbench、已有集群的一个 Login 地址
```

系统用例通过 [prepare.py](../tools/prepare.py) 调用生产方打包入口。运行时使用清单对应的制品、测试工具、拓扑和依赖环境，无需 txgame、txbot 源码或 txclient。重打包使用新目录，旧结果按原摘要解释。参见[普通制品准备](../README.md#准备与核对)、[压测制品交付](../bench/README.md#制品交付)与 [txgame 环境工具](../../txgame/cmd/README.md)。

## 人工与 pytest 共用控制入口

以 [lobby.json](../topologies/lobby.json) 为例。键是实例名，值是服务类型。`restart` 指定实例名，实际 PID、地址和业务身份取自就绪事件。

```json
{"instances":{"game":"game","gate":"gate","login":"login"}}
```

```text
人工终端或 pytest
  ├─ 环境控制 → clusterctl up → ready.nodes → restart 指定实例 → stop
  └─ 玩家操作 → txbot stdio   → Login 签票 → Gate WS → 观察响应、事件与断链
```

[人工调试](../README.md#e2-txgame-环境工具)用两个终端分别持有进程。pytest 的 [environment](../conftest.py) 在集群就绪后启动玩家驱动。退出时先释放玩家，再结束集群并收集退出结果。仅需环境控制的用例可使用 `cluster`。

`ready.nodes` 按拓扑键操作进程，`ready.members` 与 `members` 命令按服务实例提供原始登记。单启时可直接用 `nodes[name].instanceId` 核对服务归属。合进程时按 `processID` 和服务名选择对应登记，不能按启动顺序或 ID 前缀推断。

```text
ready.nodes.host.processId
  ├─ members[processID 相同，services = ["game"]] → Game id、单向端点、Unary 端点、路由
  └─ members[processID 相同，services = ["pvp"]]  → Pvp id、单向端点、Unary 端点、路由
```

就绪时每项服务有一条 `running` 登记，按 `services` 识别服务，按 `processID` 和 `id` 核对本代身份。Gate、Game、Pvp 和 Sched 还要进入 `work` 并公布业务 Unary 地址 `endpoint`。Game、Pvp 和 Sched 必须声明 `entityHost`。只有 Gate、Game 和 Pvp 公布单向入口 `oneway` 及其 `kind`、`alias`。Gate 额外公布玩家 WebSocket 地址。Login 核对本进程登记和 HTTP 监听。停服后核对旧登记消失，原址重启时进程 ID 与服务实例 ID 均须变化。

```python
@pytest.fixture
def environment(request, inputs):
    with running_cluster(inputs, request) as (ctl, ready, evidence, work):
        with players(inputs, ready, work) as driver:
            yield driver, ctl, ready, evidence
```

[Gate 重启用例](../tests/test_gate_restart.py)先确认玩家在线，再通过以下代码确认同一端点已经切换到新进程。

```python
change = ctl.request("restart", node="gate")
assert change["old"]["pid"] == ready["nodes"]["gate"]["pid"]
assert change["old"]["exitCode"] == 0
check_replacement(change["old"], change["new"])
check_split_members(ctl.request("members")["members"], dict(ready["nodes"], gate=change["new"]))
```

进程替换只证明环境动作完成。玩家侧还要看到原连接断开、原 SID 恢复被拒。新 Gate 首次核验旧实例缺失时暂拒选角，玩家没有获得 SID，原接入记录保持不变。保护期后用相同账号重新签票登录，检查票据水位推进、角色列表仍只有原角色，普通大厅场景的步骤中没有 `CreateRole`。运行命令见[单独验收 Gate 重启](../README.md#单独验收-gate-重启)。

## 单向操作如何确认

```text
发送一次 PVP_Act → 检查同代连接、上行次数加一、请求 Seq
  ├─ 预期拒绝 → 等待匹配原 Seq 的 System_Error
  └─ 预期成功 → 查询 FightRoom_Current → 核对同一房间的操作数与帧进度
                      ↑ 尚未生效且未超时 ───────────┘
```

[房间断言](../tools/lobby.py)中 `count` 是本次操作后的预期总数。只有只读查询进入循环。举例来说，开始时操作数为 2，调用 `action(p, room, 3, after_frame=frame)` 要求操作数达到 3 且帧号向前推进。

```python
def action(p, room, count, command="PVP_Act", *, after_frame=-1):
    seq = send_action(p, room, command)
    # 跨节点的单向操作可能尚未执行。仅重复查询，不重发操作。
    def applied(state):
        assert state["actions"] in (count - 1, count)
        return state["actions"] == count and state["frame"] > after_frame

    return seq, until(lambda deadline: current_state(p, room, deadline), applied, interval=.05)
```

[until](../tools/player.py) 默认给整轮等待 10 秒，向每次读取传同一个单调时钟截止点。最后一次读取若已超时，即使读到了目标值也判失败。连接换代、超时或结果未知时不重发原操作。

拒绝路径见 [Room 生命周期用例](../tests/test_room_lifecycle.py)。向错误房间发送一次操作，核对错误所属请求，再查询原房间，确认操作数仍为 1 且后续下行继续被消费。

```python
seq = send_action(p, room + 1, "PVP_Act")
deadline = time.monotonic() + 10
event = p.take("System_Error", deadline)
assert event["channel"] == "lobby" and event["requestSeq"] == seq
assert event["data"]["code"] == 500
state = current_state(p, room, deadline)
next_seq = p.obs(deadline)["ack"]
assert next_seq > event["sequence"] and state["actions"] == 1
```

双 Gate 回放也要分开验证客户端与服务端的进度。玩家调用见 [txbot 的暂停消费示例](../../txbot/docs/design.md#暂停消费期间如何取证)。

```text
held_frames → 同代已收，未消费，累计 Ack 未变
confirmed   → 恢复消费后，已消费数与客户端已发 Ack 一同推进
mailbox     → 独立读取 Gate 指标，核对稳定阶段的 SID 目录数、预算计费和主动回收
```

要求原帧相等的断言必须拿到双方原始字节。战斗凭据响应仅保留脱敏元数据，仍参与顺序和 Ack 校验。见[玩家端验收边界](../README.md#e6)。

## 旁路压测如何判定

[external](../bench/README.md#external-接入已有进程) 连接已有环境，只指定一个 Login，由它指派 Gate。编排器不重启目标，也不采集服务端证据。[managed](../bench/README.md#managed-托管集群) 负责本轮环境生命周期，并在玩家仍在线时核实每个 Gate 的邮箱。

[编排器](../bench/coordinator.py)在启动前固定完整计划。20/20 和 20/50 都是每会话每秒 20 次上行，目标下行速率由场景决定。缺少结果时保留计划量，实发量记为未知。

```python
def new_evidence(target, run_id, sessions, seconds, down_rate):
    # 即使环境或首台宿主启动失败，也能区分原定负载与未知的实发量。
    return dict(status="failed", target=target, runID=run_id, problems=[],
                plannedUp=sessions * seconds * 20, plannedDown=sessions * seconds * down_rate,
                serverEvidence=dict(status="unverified" if target == "managed" else "not-collected"))
```

[txbench 汇总](../../txbot/internal/bench/runfile/summary.go)分别计算供给率和已发请求的完成率。`ExpectedDown` 按实际发出的 ProbeID 累计。若计划 100 次只发出 90 次，90 次全成功也只有 90% 的供给率。

```go
out.SupplyRate = report.Ratio(out.NetworkStarted, out.PlannedUp)
out.LoadSatisfied = out.UnknownUp == 0 && out.NetworkStarted == out.PlannedUp
out.UpCompletion = report.Ratio(out.CompletedUp, out.NetworkStarted)
out.DownCompletion = report.Ratio(out.CompletedDown, out.ExpectedDown)
```

```text
managed 全片 Ready → 逐 Gate 取基线 → 统一放行 → 到期停止发起
  → 各片提交最终 Ack 并保持在线 → 逐 Gate 核对发布增量、实收、SID 规模与回放计费归零
  → 发关闭许可（captured）→ 核对许可时在线数、分片结果、进程退出 → 整轮判定
```

完成率和 P99 达标仍需核对完整供给。托管模式还要求已发请求严格闭合，缺失的服务端指标不能按零处理。外部模式的 `not-collected` 不提供服务端零丢失证明。阈值和适用构建见[压测取证](../bench/README.md#s3-c)，普通制品实测另见[系统验收覆盖范围](../README.md#system-coverage)。
