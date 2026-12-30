# txe2e

独立系统验收工程。pytest 通过 clusterctl 控制后端集群，通过普通 txbot 的 stdin/stdout 操作玩家。txgame 交付服务包、环境工具与服务端探针。

新增用例前先看[系统验收与旁路压测设计](docs/design.md)，了解制品交付、环境控制、玩家操作和结果判定如何配合。

GD5-A 起，当前用例按[服务实例登记](docs/design.md)核对就绪、退出与同址换代。普通包、配置、clusterctl、探针与验收脚本须按版本成套留存。复验旧制品时沿用对应版本的脚本和清单。

当前可收集 27 个系统用例。原 26 项的定向记录见[各构建的覆盖范围](#system-coverage)与[本批九项验收](#r2-system)，[跨 Game 存储交接](#st11)单列。ST11-E 新增断言已通过离线验证。

旁路压测独立于系统用例。[S3-C 编排与取证](bench/README.md#s3-c)沿用两套指标，补齐逐 Gate、逐分片和逐进程核对。仅完成离线回归，[P4](bench/README.md#p4-local)仍对应原制品。

2026-12-12，S2 通过 95 项离线测试和 19 个子测试。[入房多批追帧](tests/test_player_checks.py)、[含脱敏帧的分页观测](tests/test_player_driver.py)和[跨机汇总故障](tests/test_bench_remote.py)使用模拟结果验证。26 个系统用例仅检查收集结果，原构建的验收记录保持不变。

<a id="s3-b"></a>
## S3-B 观测基线与等待期限

2026-12-13，离线通过 109 项测试和 19 个子测试，26 个系统用例仅检查收集结果。[Room 生命周期](#room-自然终局与-role-驻留)和[合服四阶段](#合服连续性四阶段)的新断言仍待普通制品补验。R2 的清单、原始记录和通过次数保持不变。

Go 普通及 `-race` 各通过 5 项。包含 [txgame 的选角与 Gate 超时映射](../txgame/docs/acceptance/README.md#s3-b)两项，以及 txbot 的[原连接改选](../txbot/modules/session/session_test.go)、[已有票据接入](../txbot/modules/player/client_test.go)和 [stdio 账号观测](../txbot/internal/control/player_test.go)三项。使用内存和本机回环替身。

[通用轮询](tools/player.py)默认等待 10 秒。每轮使用一个单调时钟截止点，读取玩家观测时传给 stdio，查询 Gate 邮箱时取剩余时间和 2 秒中的较小值。休眠不超过剩余时间。到期后不再读取，迟到的成功结果和超期才取出的缓存结果、事件均不能通过。退房后只读查询 `FightRoom_Current` 的期限仍为 5 秒。期限约束验收取证，不代表服务端已经停止执行。

## 旁路压测

[独立编排入口与命令](bench/README.md)使用 txbench。external 仅指定一个 Login 地址，适合 IDE 已启动的进程。managed 由 txgame 环境工具装配专用诊断包，支持本机和 Linux 跨机。普通 pytest 和系统验收不启动发生器。

[P4 本机验收](bench/README.md#p4-local)已通过外部单进程接入、CPU 与堆快照导入 GoLand、托管单 Gate 和双 Gate 的最终 Ack 与邮箱裁剪检查。跨机运行尚未实测。

<a id="e6"></a>
## E6 玩家端切换与验收边界

构建和运行均无需 txclient、Node.js 或 esbuild。请从当前工作树制备普通包与支持分步账号、观测和 `player.submit` 的 txbot。合服、配置发布复用同一普通包与玩家程序。历史清单和结果只证明各自原构建。

[玩家观察器](tools/player.py)按连接代次和快照范围分页读取。`FightRoom_AccessResp` 携带战斗凭据，txbot 只输出标记为 `redacted` 的元数据。该帧参与收帧顺序与累计 Ack 校验，不补造原始字节。双 Gate 和同房双玩家的短断回放显式要求原始帧，脱敏记录不能用于字节比对。

```text
pytest ──拓扑、停启、取证──→ clusterctl → 普通 test 服务
       └─玩家操作、读取事件→ txbot → Login / Gate / Pvp
```

2026-12-12 在 darwin/amd64 离线核对[普通](manifests/e6-base-darwin-amd64.json)、[合服](manifests/e6-merge-darwin-amd64.json)、[配置发布](manifests/e6-config-darwin-amd64.json)三组制品（本机目录分别为 `artifacts/e6/{base,merge,config}`），逐项核对 7、6、5 个文件的 SHA-256。发布 A/B 使用已有配置快照的 JSON 输入。三组共用下列两个文件。普通包另通过归档资源、stdio 退出和 KCP 公钥配置检查。离线 pytest 通过 47 项和 19 个子测试，包含单向操作重复发送和请求序号错配的反例。原 25 项系统用例中，同一普通制品累计 10 项通过，其余 15 项未用 E6 制品复验。另增的[大厅主动离开补验](#大厅主动离开补验)单独记录新服务包结果。

```text
program.tar.gz  5b8470999456874fa6e3e254d7f58745ff42ea05f620ed1889f4f11878807bde
txbot           22bc0269a51cae4a58c8ab1c246085acaad68ebcfe9456cd19e71a7383518705
```

### E6 双 Gate 定向验收

2026-12-12，本机 Docker 三项通过，共 28.77 秒。每项独立启动 Login、Game 和两台 Gate。含 Gate A 单独重启，13 次节点进程退出码均为 0，12 个依赖容器均已移除。[本次记录与测试摘要](evidence/e6-gate-darwin-amd64.json)仅对应上列普通制品。

| 用例 | 客户端进度 | Gate 实测 |
| --- | --- | --- |
| 两端轮流短断 | 暂停时各收两帧但不消费。短断后原 SID 换 CID，各恢复一条未消费和两条离线通知。消费后累计 Ack 分别从 3 到 6、从 8 到 11，无业务重投 | 暂停时各积压 2 条。恢复连接后仍保留 3 条、108 B，对端 Ack 不会裁剪。消费并确认后积压条数、入箱字节和预算记账字节均归零 |
| 单 SID 容量 | 两个边界分别为 1024 × 512 B 和 64 × 16 KiB。达到边界仍连接，再发一条后旧 SID 恢复被拒，健康会话身份与顺序保持 | 分别保留 524288 B、1048576 B。超限原因均为 `backlog_overflow`，实例回收计数未增加 |
| 实例预算 | 健康玩家暂停后仅提交一次 `player.submit`。通知和响应都已收到，消费数和 Ack 仍为 6。放行后取回原请求结果，消费数和 Ack 到 8 | 8 KiB 预算、4 KiB 水位。离线积压记账 3182 B，触发回收后仅余健康会话两帧 1620 B，记账 1748 B。回收计数加一，确认后积压归零 |

复用原制品时选用新的结果目录。保留原始帧比对断言，归档只保存观测值和摘要。单 SID 超限和实例回收都可能记录 `backlog_overflow`，须结合实际配置、会话身份和回收计数区分。

```sh
python3 -m pytest -q tests/test_dual_gate.py::test_dual_gate \
  tests/test_dual_gate.py::test_sid_capacity tests/test_dual_gate.py::test_instance_budget \
  --manifest manifests/e6-base-darwin-amd64.json --bundle artifacts/e6/base \
  --run-dir runs/e6-gate-02 --junitxml=runs/e6-gate-02/junit.xml
```

### E6 账号与归属定向验收

2026-12-12，本机 Docker 三项通过，共 20.98 秒。每项独立启停，含候选 Game 重新启动在内的 16 次进程退出码均为 0，12 个依赖容器均已移除。[本次记录](evidence/e6-account-darwin-amd64.json)按用例保留节点身份、玩家观测、探针结果和测试文件摘要，不保存票据明文。

| 拓扑 | 实测结果 |
| --- | --- |
| lobby | 两个新账号的 ID 和票据摘要均互异，区服均为 1001，初始角色数均为 0。 |
| account | 第一个账号即命中跨 Game。账号归属 first-game，角色归属 second-game。建角、选角、Ready 各一次，Mongo 角色投影与 Login 列表一致，Pending 为 0。非强制借号被拒后原玩家仍可操作。强制接管后旧票与旧 SID 被拒，借号方短断换代保留 SID 25。原玩家顶回后仍用原角色，登出后恢复被拒。三段 SID 为 23 → 25 → 28。 |
| ownership | Game A 正常退出后，两个 Gate 分别对同一角色选角一次。Gate A 收到 Ready（SID 57），Gate B 收到一次 SessionEnded。Game B/C 的 Role actor 激活次数分别为 0/1。经 Gate B 独立重登后归属仍为 Game C。 |

本轮命中明确结束帧分支。准备期间只断链的判据保留在[竞争用例](tests/test_ownership.py)中，见[原构建接管记录](evidence/ownership-takeover-darwin-amd64.json)，本轮未触发。借号使用测试票据，不覆盖生产授权策略。

```sh
python3 -m pytest -q tests/test_account_creation.py::test_new_account_allocations \
  tests/test_account_creation.py::test_cross_game_creation_and_gate_takeover \
  tests/test_ownership.py::test_owner_recovery \
  --manifest manifests/e6-base-darwin-amd64.json --bundle artifacts/e6/base \
  --run-dir runs/e6-account-02 --junitxml=runs/e6-account-02/junit.xml
```

### E6 房间操作与实例替换

[单向上行检查](tools/lobby.py)在同一连接代次核对每条 `player.send` 的发送尝试只增加一次，返回的请求序号与观测一致。业务结果另从大厅事件读取。所有用例都通过 WS 接入 Gate，本批不验证 KCP。

```text
FightRoom_Act → Gate → Game 的 Role actor → Pvp 的 Room actor
PVP_Act       → Gate → Pvp 的 Room actor
  正确房间 → FightRoom_State → 核对房间号、操作数与帧推进
  错误房间 → System_Error    → 核对原请求序号与错误，再查下一次广播的操作数
```

2026-12-12，[Room 生命周期和实例替换](evidence/e6-room-darwin-amd64.json)在本机 Docker 通过，共 84.026 秒。两项分别使用独立环境。

| 场景 | 本轮观测 |
| --- | --- |
| 错房请求 | SID 16 的请求 9 收到独立 `System_Error`，错误码 500，原因为房间号与绑定的 Room actor 不符。下一条状态广播为第 39 帧，操作数仍为 1。合法请求 10 后操作数才变为 2。 |
| 同房恢复与自然结束 | 四次有效操作分别在第 19、59、79、99 帧的状态中观察到。短断保留 SID 16，重新登录换成 SID 18。地图 1001 战斗 60 秒，按 50 ms 封帧，终帧为 1200。自然终局只回收 Room actor，Game 停止后才回收 Role actor。四个进程依次显式排水完成。 |
| 双 Login 和双 Gate 替换 | Login 轮流停机时存量 SID/CID 保持 22/1、24/1，另一台 Login 签票并完成选角。客户端断开后分别替换 Gate，旧 SID 均被拒，原角色新 SID 为 59、61，各自建房并观察到操作数 0 → 1 → 2。 |

[Game/Pvp 合进程](evidence/e6-combined-darwin-amd64.json)两种启动顺序均通过，共 630.146 秒。每种顺序都核对独立 NID、端点、Mesh 和互不重叠的 Route。两个玩家分别建房，两次操作后均观察到计数 0 → 1 → 2 和帧推进。正序保留 600 秒 Fusion 延迟，轮询 608.59 秒后两角色的出生服、等级和完整背包与预期一致，停服后再次读取 Mongo 仍一致。逆序未重复写回专项。上述四项合计 22 次服务进程均以 0 退出，16 个依赖容器均已移除。

**退出后通知告警**　正序两间房各记录 59 条 `not found user's location`，首条均晚于玩家离开、登出及 Gate 断链。逆序与替换用例还记录了停服时的 `node is shutdown`。两份记录中的 `roomNotificationWarnings` 按房间和角色汇总。这些用例验证在线操作与退出结果，未验证离开后停止通知。自然终局用例中玩家保持在线直至结束，没有这类告警。

复用普通制品，选择未使用过的结果目录。

```sh
python3 -m pytest -q tests/test_room_lifecycle.py::test_room_lifecycle \
  tests/test_dual_gate.py::test_login_replacement_and_gate_restart \
  --manifest manifests/e6-base-darwin-amd64.json --bundle artifacts/e6/base \
  --run-dir runs/e6-room-02 --junitxml=runs/e6-room-02/junit.xml
python3 -m pytest -q tests/test_combined_services.py::test_combined_services \
  --manifest manifests/e6-base-darwin-amd64.json --bundle artifacts/e6/base \
  --run-dir runs/e6-combined-02 --junitxml=runs/e6-combined-02/junit.xml
```

### 大厅主动离开补验

2026-12-12，[双玩家同房用例](tests/test_room_leave.py)在本机 Docker 通过，耗时 66.272 秒。按[四进程声明](topologies/room-lifecycle.json)分别启动 Login、Gate、Game 和 Pvp，开启 Actor 日志。[补验清单](manifests/e6-room-leave-darwin-amd64.json)只替换普通 test 服务包，复用 E6 原版 clusterctl 和 txbot。[实测记录](evidence/e6-room-leave-darwin-amd64.json)包含服务二进制、测试文件、原始回放帧和 Pvp 日志的摘要。

| 阶段 | 观察结果 |
| --- | --- |
| 在线 Leave | 首次 Enter 前房主通过 Role actor 操作成功。Leave 后仍在成员表中，另一名玩家将操作数改为 2。允许离开前已捕获的旧状态。另一端收到第 39、59、79 帧，房主保持原连接，两个 Tick 内只新增 Ping 响应。 |
| 同房重进 | 第 80 帧重进，截止时间不变，操作数为 2。经 Gate 直达 Pvp 操作后，第 99 帧观察到 3。 |
| 短断回放 | 暂停消费时 Ack 为 10，第 119 帧已收未确认。断线期间另一玩家将操作数改为 4。原 SID 16 恢复，按序回放 11、12，第一条原始字节一致，第二条对应第 139 帧。未重发 Enter 或操作。消费后 Ack 为 12，Gate 积压条数、字节和计费字节均归零。 |
| Leave 后登出 | 恢复后操作数增至 5，房主再次 Leave 后登出。Gate 剩一个会话，另一名玩家继续收到 53 条状态直至第 1200 帧自然结束。Room actor 激活和卸载各一次。Pvp 日志中 `发送房间通知失败` 和 `not found user's location` 均为 0。 |

四个进程退出码均为 0，四个隔离依赖容器已移除。本次只验单 Pvp 同房路径，保留原合进程两间房各 59 条告警的记录。该制品未覆盖直接 Logout。当前边界和独立验收见 [R2](#r2)。

```sh
python3 -m pytest -q tests/test_room_leave.py::test_room_leave \
  --manifest manifests/e6-room-leave-darwin-amd64.json --bundle artifacts/e6/room-leave \
  --run-dir runs/e6-room-leave-02 --junitxml=runs/e6-room-leave-02/junit.xml
```

<a id="r1-e"></a>
## R1-E 内部 Actor 调用制品验收

2026-12-12 在 darwin/amd64 使用本机 Docker 29.6.1 定向复验。两组均从当时含未提交改动的工作区交付，以清单和 SHA-256 标识实际构建。普通包通过归档、stdio 与 KCP 公钥配置检查。两组分别核对 7、8 个制品条目，30 次服务进程退出码均为 0，28 个隔离依赖容器均已移除。

| 构建与结果 | 实测范围 |
| --- | --- |
| [普通 test 清单](manifests/r1e-base-darwin-amd64.json) · [6 项通过，222.626 秒](evidence/r1e-base-darwin-amd64.json) | 双账号初始角色列表为空，跨 Game 建角、选角各一次，Pending 为 0，跨 Gate 借号和玩家顶回通过。旧 Game 正常退出后，两端各选角一次，一端 Ready，另一端收到 `session_ended`。两个候选的 Role actor 激活次数为 1 和 0，重新登录仍落在获胜宿主。 |
| 同一普通包的房间与调度 | 同房重进后短断回放序号 11、12，消费后 Ack 从 10 前进到 12，Gate 积压清零。生命周期用例的操作数为 1 → 2 → 3 → 4，60 秒终帧 1200，Room actor 自然回收，Role actor 驻留至 Game 停机。四进程完成显式排水。有限调度两个目标分别从 0 增至 1，重复登记后 Revision、ExecutionID 和计数不变。 |
| [Sched A/B 清单](manifests/r1e-sched-darwin-amd64.json) · [1 项通过，84.100 秒](evidence/r1e-sched-darwin-amd64.json) | Sched 换代后到期任务补执行，已取消任务保持取消。Game 停机期间两类任务均处于 pending，换宿主后沿用原 ExecutionID。重放旧批次均返回 `skipped`，切换前、切换中、切换后三批合计各增加 3 次。 |

普通包使用 `tools/prepare.py`，Sched 专包另加 `--sched-release`。下例复用本轮制品，复验时使用新的运行目录。

```sh
python3 -m pytest -q tests/test_ownership.py::test_owner_recovery \
  tests/test_account_creation.py::test_new_account_allocations \
  tests/test_account_creation.py::test_cross_game_creation_and_gate_takeover \
  tests/test_room_leave.py::test_room_leave tests/test_room_lifecycle.py::test_room_lifecycle \
  tests/test_sched.py::test_finite_sched --bundle artifacts/r1e/base \
  --manifest manifests/r1e-base-darwin-amd64.json --run-dir runs/r1e-base-02
python3 -m pytest -q tests/test_sched_release.py::test_sched_release \
  --bundle artifacts/r1e/sched --manifest manifests/r1e-sched-darwin-amd64.json \
  --run-dir runs/r1e-sched-02
```

[首次绑定确定性竞争、可靠任务与关闭写回](../txgame/docs/acceptance/README.md#r1-e)由 Go 专项独立取证。R1-E 不改变原 E6 的构建覆盖数。

<a id="r2"></a>
## R2 大厅查询与 KCP 战斗独立验收

2026-12-12，本机 Docker、darwin/amd64。[普通 test 制品清单](manifests/r2-base-darwin-amd64.json)和[两轮记录](evidence/r2-base-darwin-amd64.json)分别保留制品摘要、用例版本、JUnit 和脱敏观测。前面的 E6、R1-E 结果只适用于原构建。

```text
大厅 WS    单向操作一次 → 限时查询 FightRoom_Current → 核对操作数
           短断 → 原 SID 恢复独立业务通知       直接 Logout → 新 SID 查原房间
战斗 KCP   入场 → 补齐开战以来的缺口 → 连续接收实时帧 → 终局状态
```

| 定向用例 | 实测 |
| --- | --- |
| [房间生命周期](tests/test_room_lifecycle.py) | 错房收到独立错误 500，操作数不变。大厅短断恢复、直接登出、新 SID 查询和重进后，操作数连续 1 → 4。KCP 收到终局状态 1200，Room actor 自然回收，Role actor 驻留至 Game 停止。四进程逐个显式排水。 |
| [同房双玩家](tests/test_room_leave.py) | 房主 Leave，另一名玩家查询到第 0、20、40 帧，房主只新增一次 Ping 响应。重进后恢复操作。短断回放两条独立通知，首条原始帧一致，消费后 Ack 9 → 11，Gate 积压归零。再次 Leave 并登出至终局，房间通知失败和用户位置告警均为零。 |
| [合进程逆序](tests/test_combined_services.py)与[双 Login、双 Gate 替换](tests/test_dual_gate.py) | 两个房间分别通过查询确认操作数 1 → 2。覆盖实例停启、重登和路由。 |
| [双 Gate 回放](tests/test_dual_gate.py)与[战斗重连](tests/test_battle_resume.py) | 两侧消费后 Ack 分别从 3 到 6、8 到 11，均已裁剪。原票恢复后输入序号从 2 重置为 1，指令 ID 从 2 续到 3，原大厅 SID 恢复成功。 |

首轮 6 项通过，184.591 秒。生命周期用例在开战后入场，封帧水位 4 → 20 → 40，但缺少起始帧，连续收帧号始终为 0。第二轮复用相同制品，单独加强并复验此项，71.308 秒通过。入场时补一次缺口，随后只接收实时广播。同一时间线、同一代次 1 的连续收帧号为 **5 → 20 → 40**。原用例未在短断和登出完成后分别取基线，无法排除先前在途的帧。终局检查的是 KCP 状态中的帧号，未逐帧执行整局。两轮共 35 次服务进程退出码为 0，28 个隔离依赖容器均已移除。未重跑正序合进程的 600 秒 Fusion 写回或完整验收矩阵。

复验当前用例时使用新的运行目录。已交付本轮制品时可执行以下命令。

```sh
python3 -m pytest -q tests/test_room_lifecycle.py::test_room_lifecycle \
  tests/test_room_leave.py::test_room_leave 'tests/test_combined_services.py::test_combined_services[pvp-game-order1]' \
  tests/test_dual_gate.py::test_login_replacement_and_gate_restart tests/test_dual_gate.py::test_dual_gate \
  tests/test_battle_resume.py::test_battle_resume --bundle artifacts/r2/base \
  --manifest manifests/r2-base-darwin-amd64.json --run-dir runs/r2-check --junitxml=runs/r2-check/junit.xml
```

## 准备与核对

在构建机准备 txgame、txbot 以及两者 go.mod 声明的本地依赖，使用生产工程指定的 Go 版本。以下命令从 txe2e 目录执行，Python 使用 3.12 或以上版本。

```sh
python3 tools/prepare.py --txgame ../txgame --txbot ../txbot --output artifacts/my-build
python3 tools/verify.py artifacts/my-build/manifest.json artifacts/my-build
```

prepare 通过 txgame 的公开入口 `cmd/package-acceptance.py` 按名称请求服务包、clusterctl 和所需探针。它校验生产清单的平台、制品集合、相对路径及各文件实际 SHA-256，将生产方条目原样写入最终清单，再通过 txbot 的 `tools/package-player.sh` 交付玩家程序。清单记录平台、生产仓库 HEAD、工作树是否有改动、Go 版本、本地替换依赖的版本，以及每份文件的相对路径与 SHA-256。dirty 表示该工作树有待提交内容，复用该轮构建应按摘要取原件。重打包应选新目录并生成新清单。已有归档和输出目录均保留。

只核对制品时，复制选定清单、两个制品、tools/verify.py 与相邻的 tools/fixtures 到同平台运行机。verify 仅使用 Python 标准库，校验平台与摘要，解到临时目录，检查启动脚本、server 摘要、test YAML 引用、配置组链接和发布数据；仅运行 server 帮助入口。对普通 txbot 分别在大厅配置和有效公钥配置下发送 stdio exit 并校验对应结果，另以错误公钥确认配置被拒。随工具提供的 RSA 公钥只用于解析检查，没有对应私钥；真实握手需要 E2 战斗拓扑的独立密钥。二进制缓存位于 artifacts/，选定的清单可单独归档至 manifests/。

## E2 txgame 环境工具

[本机托管](../txgame/cmd/README.md#启停用于调试或验收的本机拓扑)的服务进程不继承宿主的 `TX_CLUSTER_CONFIG`、`TX_METRICS_*`、`OTEL_*`。Gate 启动及重启时使用本轮分配的监听地址。[跨 Game 验收](#st11)通过 `--game-metrics` 额外启用 Game 指标。[邮箱取证](tools/lobby.py)直接访问对应实例的 `metricsUrl`，无需云服务。更新环境工具后按新清单交付，已打包的 clusterctl 不随源码变化。

人工和自动化共用一个入口。txgame 环境工具负责环境操作，txbot 只持有玩家连接，测试侧读取两个进程各自的 stdout。将制品、清单及 topologies/ 复制到运行机后即可执行，示例在制品目录下运行：

```text
终端 A   ./clusterctl up --archive ./program.tar.gz --topology-file ./topologies/lobby.json --run-dir ./lobby-01
         等待 stdout 返回 ready，读取 nodes.login.httpUrl
终端 B   ./txbot --run-mode stdio --login <loginUrl>
         {"id":"1","op":"player.login","player":"p1","credential":"debug:manual"}
终端 A   {"id":"2","op":"restart","node":"gate"}
         {"id":"3","op":"stop"}
```

battle 使用 `--topology-file ./topologies/battle.json` 并使用新的 run-dir，玩家追加 `--battle-config <ready.nodes.arena.battleConfig>`。公开环境契约和镜像版本见 [txgame 环境入口](../txgame/cmd/README.md#启停用于调试或验收的本机拓扑)。

双 Gate、订阅、Gate 重启与战斗恢复的 pytest 用例同时覆盖单服务进程和 Game/Pvp 合进程。组合部署依次使用 [game-pvp](topologies/game-pvp.json)、[lobby-combined](topologies/lobby-combined.json)（订阅和重启共用）和 [battle-combined](topologies/battle-combined.json)。按进程身份和服务名从 `ready.members` 区分两个服务实例。战斗用例沿用 `ready.nodes.arena.battleConfig`，需使用支持组合进程启用 KCP 的 clusterctl。

复核 E2 使用 `python3 tools/check_environment.py artifacts/my-build/manifest.json artifacts/my-build <新验收目录>`，验证机还需 lsof 以核对 Pvp node 对 UDP 监听的实际持有。脚本只使用清单、三份制品和本机工具；依次验证 lobby 单独重启 Gate、battle 由 stdin EOF 退出、battle 密钥工具失败后回收已启动的大厅节点。最后逐一核对节点 PID、退出码和四个容器 ID。每轮生成 results.json 及详细日志。[改名时制品清单](manifests/clusterctl-darwin-amd64.json) · [改名后实测](evidence/clusterctl-darwin-amd64.json) · [E2 原构建清单](manifests/e2-darwin-amd64.json) · [原构建结果](evidence/e2-darwin-amd64.json)

## E3 普通制品端到端验收

运行机使用 E2 已验证的平台、Docker 镜像和三个制品。准备 txe2e 的 pyproject.toml、conftest.py、tests/、topologies/、tools/、requirements-test.txt 及选定清单即可。生产工程和 Go 工具链只在构建机使用。

```sh
python3 -m venv /tmp/txe2e-venv
/tmp/txe2e-venv/bin/python -m pip install -r requirements-test.txt
/tmp/txe2e-venv/bin/python -m pytest -q tests/test_gate_restart.py tests/test_battle_resume.py --manifest artifacts/my-build/manifest.json \
  --bundle artifacts/my-build --run-dir runs/e3-01 --junitxml=runs/e3-01/junit.xml
```

每轮选一个新目录。pytest 启动前核对三份制品的 SHA-256，每条用例独占一个拓扑；退出时收集环境、节点和玩家日志、environment.json、observations.json 及 JUnit 结果。玩家登录票与房间票保留在客户端内。

| 用例 | 操作和断言 |
| --- | --- |
| battle-resume | 双链路断开后，保持大厅离线，以原玩家对象 Resume。一次历史读取最多返回 32 帧；首次确认前连续收到更高帧号，证明真实广播已合入。逐帧消费、确认，水位新鲜且开放输入后发出操作，只从目标帧广播核对输入序号、移动量与指令。恢复循环与操作验证共用 15 秒期限。 |
| gate-restart | 玩家保持在线，只有 clusterctl 操作 Gate。旧句柄 Ping 返回 disconnected，原 SID Restore 返回 session_ended，再发起新登录。首次重登用 txbot 普通 lobby 场景检查登录步骤中无 CreateRole；通过公开 Login 接口核对同账号始终只有原角色。随后 stdio 登录核对新 SID、同一角色、相同背包、重新订阅及 Notify→Pong 顺序。 |

本机验收记录含选定清单、用例版本与两项实际观测。[E3 实测记录](evidence/e3-darwin-amd64.json)

### 单独验收 Gate 重启

当前用例通过 txbot 的 `player.ticket` 核对角色列表。保持旧 WS 在线，仅重启 Gate，按原连接代次核对传输断开，再观察唯一一次恢复的拒绝帧。旧 Gate 停服后接入记录保持原值。新实例首次选角因原实例登记缺失被暂拒，玩家回到未接入状态，接入记录不变。等待 10 秒保护期后由普通 lobby 场景重新取票登录，核对票据水位推进，随后用 stdio 核对新 SID 与原角色。[R2 复验](#r2-system)和 E3 原构建分别记录。

在 txe2e 根目录使用上文准备的 Python 环境与普通制品，每次指定新的结果目录。

```sh
/tmp/txe2e-venv/bin/python -m pytest -q tests/test_gate_restart.py \
  --manifest artifacts/my-build/manifest.json --bundle artifacts/my-build \
  --run-dir runs/gate-01 --junitxml=runs/gate-01/junit.xml
```

### 单独验收战斗重连

```sh
/tmp/txe2e-venv/bin/python -m pytest -q tests/test_battle_resume.py \
  --manifest artifacts/my-build/manifest.json --bundle artifacts/my-build \
  --run-dir runs/battle-01 --junitxml=runs/battle-01/junit.xml
```

断线前发送两次操作并逐帧确认；双链路断开后，玩家先以原房间凭据恢复战斗。追平后，从目标帧广播核对新代次的输入序号回到 1，指令 ID 延续上一条。随后恢复原大厅 SID，退房后战斗输入被拒，大厅 Ping 可用，5 秒内只读查询当前对局直至为空。正常网络定向结果见 [E4 实测](evidence/e4-battle-resume-darwin-amd64.json)。丢帧、超时与迟到回包另由 [txbot 弱网专项](../txbot/modules/battle/weaknet_test.go) 验证。

## 双 Gate 会话验收

[玩家驱动](tools/player.py) 显式开启单玩家观测。暂停消费期间分批读取原始帧，在内存逐字节比较回放，只归档序号和摘要。实际裁剪另查 Gate 邮箱指标。[直接取证](tools/lobby.py)要求同次抓取中 `tx_msgq_mailbox_source_available` 和 `tx_msgq_replay_budget_source_available` 各有一个值且均为 1，缺失、重复或来源不可用时失败。新运行须使用开启实例预算、预算关闭会撤销来源的服务包，历史证据仍对应原制品。

稳定阶段用 SID 目录条目数核对规模，初始化期可能包括尚未激活的 SID。Gate 直接提供预算计费，不再提供积压条数或正文总量。暂停时按实收帧数、序号和载荷独立核对。每帧从 `rawBytes` 去掉 8 字节外层序号，再加 64 字节计费。离线期间先查计费非空，恢复后按实收帧交叉核对。离线后直接被回收的消息只验证已知投递内容给出的下界、水位、回收计数和旧 SID 拒绝。最终在同一会话仍存续时核对累计 Ack 与计费归零。

```sh
python3 tools/prepare.py --txgame ../txgame --txbot ../txbot --output artifacts/dual-gate
python3 -m pytest -q tests/test_dual_gate.py::test_dual_gate --manifest artifacts/dual-gate/manifest.json \
  --bundle artifacts/dual-gate --run-dir runs/dual-01
```

`clusterctl up --topology-file topologies/dual-gate.json` 提供 login、game、gate-a、gate-b 的实例身份，两端 WS 和指标地址，以及本轮隔离 Redis 的容器 ID 与 DB。pytest 在 online、双方分别 offline/restored 的五个稳定阶段读取 Locator 的单条 UID 接入记录。物理连接状态由 txbot 观察，短断保留原记录，接续仅更换 CID。会话退休清空 Gate、SID、CID，保留已接纳票据序号。pytest 验证暂停消费、最后 Ack、原始命令及 BON、连续回放、对端 Ack 隔离、恢复不重投及跨存活 Gate 新登录。阶段观察与进程日志保存在 run-dir。[原构建记录](evidence/dual-gate-darwin-amd64.json) · [适用制品](manifests/dual-gate-darwin-amd64.json)

## 双 Login 与双 Gate 实例替换

使用上节普通制品和新结果目录。定向运行：

```sh
python3 -m pytest -q tests/test_dual_gate.py::test_login_replacement_and_gate_restart \
  --manifest artifacts/dual-gate/manifest.json --bundle artifacts/dual-gate --run-dir runs/replacement-01
```

`clusterctl up --topology-file topologies/replacement.json` 启动两个 Login、两个 WebSocket Gate、一个 Game 和一个 Pvp。环境的 stdin 接受 `{"id":"1","op":"stop","node":"login-a"}` 和对应的 `start`。Login/Gate 槽位原址启动，新实例完成服务发现及端口就绪后返回。省略 node 的 stop 关闭整个环境。

```text
两端 WS 在线 → 停 Login A，由 B 签票选角 → 原址启 A、停 B，由 A 签票选原角色
            → 启 B 并检查新票目标 → 客户端关闭两端 WS → 分别替换 Gate A、B
            → 两端旧 SID 恢复被拒 → 各自首次重新选角暂拒，旧记录不变
            → 保护期后重新取票登录原角色 → 经各自 Gate 建房、开战、进入、操作两次、离开
```

pytest 通过 stdio 操作普通 txbot。两次 Login 停机期间，原角色均查询背包并保持 SID/CID；重登后检查房间 ID、操作计数与帧推进。在线 WS 被重启打断由独立的 `test_gate_restart` 验证。[原构建证据](evidence/replacement-darwin-amd64.json) · [适用清单](manifests/replacement-darwin-amd64.json)

[声明式拓扑回归记录](evidence/instance-topology-darwin-amd64.json)覆盖四份声明、独立启停、部分启动失败与环境回收。旧清单和报告对应各自构建。

## 跨 Game 建角与账号投影

使用 txe2e 的 [账号拓扑声明](topologies/account.json)。一个 Login、两台 WS Gate 和两台 Game 就绪后，pytest 从本轮登记取得两个 Game 实例 ID。普通制品包含 txbot 和服务端只读查询及测试借号票工具 `account-observe`。

```sh
python3 tools/prepare.py --txgame ../txgame --txbot ../txbot --output artifacts/account-01
python3 -m pytest -q tests/test_account_creation.py --manifest artifacts/account-01/manifest.json \
  --bundle artifacts/account-01 --run-dir runs/account-01
```

空账号登录 → CreateRole 一次且尚无角色 Ready → RoleLogin 一次且收到一次 Ready → Ping、HTTP 回查同一账号仅含该服新角色、登出 → 查询 Mongo 账号投影和 Locator。每个候选均检查账号、角色、出生服和 Pending；只有两个有效归属同宿主时才换独立账号，最多 16 个。归属缺失、观察失败或投影不符均直接失败。每轮记录候选及对应服务实例 ID。[首次建角专项原构建结果](evidence/account-creation-darwin-amd64.json)

### 跨 Gate 借号与玩家顶回

上述账号用例在同一环境继续使用已确认的原角色。原玩家由 txbot 取票。pytest 为生成测试借号票直接请求 Login，选择另一台存活 Gate，再用 `account-observe borrow-tickets` 调用现有测试 codec 准备两种借号票。票据经 stdin/stdout 交接，归档保存阶段结果、Gate 身份、三个 SID 及借号方恢复前后的连接代次。生产借号授权策略由 Login SPI 负责。

```text
非强制选角被拒 → 原玩家 Ping 成功 → 强制接管 → 原连接关闭
→ 旧 SID 恢复、旧账号票选角均被拒 → 借号方短断后原 SID 恢复并 Ping
→ 原玩家重新登录选回原角色 → 借号连接关闭 → 玩家 Ping、登出 → 恢复被拒
```

[原构建制品验收](evidence/account-takeover-darwin-amd64.json) · [适用清单](manifests/account-takeover-darwin-amd64.json)

## 单 SID 邮箱容量

使用双 Gate 声明和普通 test 服务制品。构建机用 `tools/prepare.py --txgame ../txgame --txbot ../txbot --output artifacts/capacity` 交付程序与探针；运行机执行：

```sh
python3 -m pytest -q tests/test_dual_gate.py::test_sid_capacity --bundle artifacts/capacity --manifest artifacts/capacity/manifest.json --run-dir runs/capacity-01
```

Gate A 保留 1024 条 × 512 B，Gate B 保留 64 条 × 16 KiB。两轮均在原连接暂停消费，核对逐帧序号、实际入箱字节和最后 Ack，再多发一条。txbot 用旧 SID 与最后 Ack 恢复，核对拒绝原因和同角色新 SID。健康玩家在填充前、半满、满额、淘汰后消费有序通知，全程保持 SID/CID。

`packet-config` 从各进程实际使用的 YAML 解码正文上限。邮箱容量取自对应 Gate 启动日志，淘汰原因按实例、角色、SID 和 CID 关联，实际积压取自 Gate 指标。实例总预算保持包内值。[原构建结果](evidence/sid-capacity-darwin-amd64.json) · [制品清单](manifests/sid-capacity-darwin-amd64.json)

## Gate 实例重放预算

使用同一双 Gate 拓扑和普通 test 包，向 clusterctl 传入 `--gate-budget 8192 4096`。这两个值只写入本轮各 Gate 的配置副本。pytest 核对启动日志中的实际值和单 SID 上限。健康玩家暂停消费，使用 `player.submit` 发起通知，待两帧抵达且 Gate 记账后再恢复消费并按原 id 等待结果。

```sh
python3 -m pytest -q tests/test_dual_gate.py::test_instance_budget --bundle artifacts/capacity --manifest artifacts/capacity/manifest.json --run-dir runs/budget-01
```

Gate A 两名玩家订阅 → 一人短断并积压两条通知 → 健康订阅者收到通知时暂缓消费，触发回收水位 → 旧 SID 恢复被拒 → 原角色在 Gate B 新登录，重新订阅并用背包快照接续增量。pytest 核对 Redis 中旧 SID 已清除、角色指向新 Gate，以及健康会话的 SID/CID；pytest 结合 txbot 和 Gate 指标核对健康订阅持续生效、消费序号连续及两端 Ack 后积压归零。[原构建结果](evidence/instance-budget-darwin-amd64.json) · [制品清单](manifests/instance-budget-darwin-amd64.json)

## 新账号登录分配

在隔离的 lobby 拓扑中，用两个不同的新账号凭据各请求一次 `POST /v1/sessions`。分别检查正整数账号 ID、请求的区服 1001、非空票据和空角色数组，再比较账号 ID 与票据均互异。通过 txbot 返回的票据摘要比较。

```sh
python3 -m pytest -q tests/test_account_creation.py::test_new_account_allocations --bundle artifacts/account-01 --manifest artifacts/account-01/manifest.json --run-dir runs/login-allocations-01
```

五进程装配、双玩家各自建房和受管数据现由本仓库的分进程与合进程用例覆盖。双 Gate 五阶段回放由 `test_dual_gate` 驱动。[原定向结果与适用构建](evidence/package-login-darwin-amd64.json)

<a id="st11"></a>
### ST11-B/C 跨 Game 存储连续性与 Fusion 监控

[用例](tests/test_combined_services.py)复用[账号拓扑](topologies/account.json)。只使用本轮隔离库。构建机按[准备与核对](#准备与核对)重新交付普通包、clusterctl、txbot 和 `fusion-save`。联合验收还需复制 [monitoring/docker](../txgame/monitoring/docker) 整个部署目录到运行机，预备其中指定的两个镜像。下面的命令在 txe2e 目录运行，使用新目录保留每次结果。

```sh
python3 -m pytest -q -s tests/test_combined_services.py::test_fusion_handoff \
  --bundle artifacts/my-build --manifest artifacts/my-build/manifest.json \
  --fusion-monitoring /tmp/st11/docker \
  --run-dir runs/st11-new --junitxml=runs/st11-new/junit.xml
```

```text
停 Game B → Gate A 登录建角 → 领奖、升到 1 → 首次 Dirty + Save 排期
停 Game A → Mongo 仍为空背包、等级 0 → 启 Game B
Gate B 登录原角色 → 读回同一背包 → 升到 2，修订加一，原排期不变
到期前最后 10 秒 → Mongo 仍为建角基线
到期后重新查询 → Mongo 精确读回 → 确认修订、清脏和租约结算 → 核对 TTL → 停机再读
```

- **ST11-B** [存储观察](tools/fusion.py)核对 `role:{ID}`、`:items` 和 `@v` 的内容及三者同一过期时刻。脏记录保留 720 小时，清脏后保留 24 小时。仅测试通过 `redis-cli --scan` 定位 Dirty 和 Save 的到期集合，生产按槽与桶推进。Dirty 与角色同槽，Save 的 64 桶按各自区间起点定位，检查同一任务标识、Unix 毫秒载荷和排期。
- **自然时间** 从首次变脏算 600 秒。第二台 Game 在线等候，Mongo 轮询另有 650 秒上限。交接和抓取也占用原排期。[跨 Game 用例](tests/test_combined_services.py)按原 `dueAtMs` 检查每次到期前完成的读数都与交接基线相同，至少一次查询须完整落在到期前最后 10 秒内。跨越到期点的查询不能充当任何一侧的证据。停服前核对最终角色、主键修订、Dirty 和桶内六键，停服后再核对 Mongo 与 Dirty。这里只覆盖主动交接。
- **ST11-C** Game 直接取证随用例运行。指定 `--fusion-monitoring` 后另由[监控编排](tools/fusion_monitor.py)核对工具摘要，使用环境工具渲染的同一份配置。在部署副本中换用本轮地址和 test 标签，随机主机端口、独立项目与数据卷。保持 15 秒抓取和 60 秒共享快照周期，通过 Grafana 数据源查询 Prometheus。跳过该参数时不能据此认定仪表盘和共享队列已联验。
- **结果** `observations.json` 记录两个 Game 的业务与存储证据，含 `mongoBeforeDue` 的起止时间与基线，以及到期后最终查询的 `mongoReadStartedAtMs` 和 `mongoReadAtMs`。联验的 `fusion-monitor.json` 区分发布后、换机后、结算后、依赖回收后四个阶段。Game A 停机要看到 `up=0`，队列归零要有新鲜完整快照。
- **回收后** 两台 Game 都应有新近的 `up=0`。工具继续运行，从最近 4 分钟的范围向量按真实抓取时刻恢复 `redisStopped.queueHistory`。以队列读数撤下前最后一份完整快照为准，随后至少 90 秒内采集器仍在线、三项队列值持续缺失、最后成功时间不变。90 秒覆盖一个采集周期和一次最长 30 秒的 Redis 检查。相邻抓取间隔超过 30 秒不能通过。该阶段最多等 220 秒，完成后关闭工具和本轮监控环境。

**ST11-E 离线收口（2026-12-15）。** 正常发布和消费进程的 `tx_fusion_save_publish_expired_total` 都须为零。再次联验须使用包含该指标的新普通制品。本轮[离线测试](tests/test_fusion_monitor.py)使用模拟时钟和抓取样本，14 项定向通过。全量离线通过 144 项及 19 个子测试，27 项系统用例仅检查收集。未重新运行集群，以下原制品记录不包含新增断言。

2026-12-15，[ST11 普通制品清单](manifests/st11-base-darwin-amd64.json)与[联验记录](evidence/st11-fusion-handoff-darwin-amd64.json)。首轮脚本将目标地址和实例名混作聚合键，22.249 秒失败。修正后同一批制品通过，JUnit 684.804 秒。两轮均已清理临时项目，原 ST6 证据保持不变。

| 实测阶段 | 存储与监控 |
| --- | --- |
| 首次变脏、交接 | Save 3 号桶、毫秒载荷与 Dirty 首次排期一致。Game A 停止后 `up=0`，B 在线并完成第二次升级，修订加一。队列待办 1 |
| 到期前后 | 同轮独立 Mongo 抽查在到期前 7.345 秒读到等级 0，在到期后 12.639 秒读到等级 2。主用例从交接后等待 557.22 秒，距首次变脏 613.315 秒读回最终值。停服前后均为等级 2、道具 1 共 1 件 |
| 结算 | Game B 领取、修订确认、完成各 1 次。重试与失租为 0。Dirty 和任务已清理，三键过期时刻一致。Grafana 查询待办降至 0，未捕获短暂逾期积压 |
| 正常退出 | 五实例六次启动退出码均为 0，四个依赖已移除。采集器 `up=1`，Redis 不可达后保留最后成功时间，撤下队列三项读数，再退出并清理监控容器、卷和网络 |

<a id="st6"></a>
### ST6 同步 Fusion 跨 Game 读回

以下为原构建和当时用例的验收记录。新版用例使用 [ST11 制品契约](#st11)，旧版环境工具不含 Game 指标开关。

2026-12-14，[最终制品](manifests/st6-base-darwin-amd64.json)定向验收通过。JUnit 总耗时 617.163 秒，其中等待 Mongo 601.24 秒，停机前后为等级 2、道具 1 共 1 件，Dirty 归零。五个实例、六次启动全部正常退出，四个隔离依赖已回收。[结果与各次构建摘要](evidence/st6-fusion-handoff-darwin-amd64.json)同时保留早期零值解析失败、初版包通过和最终包首次观测进程超时。初版包未包含存储探针修复。最终包复验只调整只读轮询节奏和单次期限，未放宽整轮期限。

### Game/Pvp 合进程与受管写回

拓扑中的一个键对应一个操作系统进程。[正序声明](topologies/game-pvp.json)将 `host` 设为 `["game","pvp"]`，[逆序声明](topologies/pvp-game.json)交换服务选择顺序。clusterctl 将数组按原顺序传给同一个普通服务程序的 `--services`。测试按进程 ID 选出两项服务登记，核对独立的实例 ID、单向与 Unary 端点、不相交的 Route 和角色实际所属 Game，两侧玩家各经自己的 Gate 创建并操作房间。

按双 Gate 用例的方式准备普通制品。复用同一包运行两种顺序：

```sh
python3 -m pytest -q tests/test_combined_services.py::test_combined_services --bundle artifacts/combined \
  --manifest artifacts/combined/manifest.json --run-dir runs/combined-01
```

正序用例还让两个玩家分别领奖、读包、升一级并查自己的排名。保留普通包的 600 秒 Fusion 延迟，在服务运行期间轮询本轮 Mongo；两名角色的原区服、等级和完整背包均与 WS 响应一致后，停止四个服务进程，再做一次最终读回。Rank 按客户端返回的个人名次与榜单条目验收。逆序用例只运行装配和房间断言。

原构建在无生产源码目录两种顺序通过，总耗时 632.53 秒。正序从开始轮询到两角色 Mongo 数据齐全用时 607.98 秒，两个环境各有四个服务进程正常退出，四个隔离依赖全部回收。[实测结果](evidence/combined-services-darwin-amd64.json) · [适用制品](manifests/combined-services-darwin-amd64.json)

### Room 自然终局与 Role 驻留

[带 KCP 的四进程声明](topologies/battle.json)启动 Login、一个 WS Gate、Game 和 Pvp。大厅双玩家单独使用[无 KCP 的声明](topologies/room-lifecycle.json)。复用普通 test 包和普通 txbot。测试传入 `--actor-logs` 和 `--control`，在业务 Node 的运行配置副本上打开 Debug 日志，使用清单校验过的 txctl 依次调用 `drain` 和 `wait-drained`。

开战后才接入时，[生命周期用例](tests/test_room_lifecycle.py)与宿主用例复用[逐批消费和确认](tools/player_checks.py)。入房追帧共用 15 秒期限，先读连续帧，出现 `frame_gap` 才补取。逐批核对房间、时间线、连接代次和帧序，确认执行到入房水位且已收齐当时已知的封帧。`inputReady` 只表示允许操作。

[双宿主换代](tests/test_battle_hosts.py)先确认旧 Pvp 正常退出、登记撤销且新宿主使用不同 KCP 端点。向旧端点恢复可返回 `operation_failed` 或 `deadline_exceeded`。同时要求连接代次只增加一次，房间、时间线和执行帧不变，输入关闭。这只证明原连接无法恢复。向仍在线的宿主恢复已结束的房间，仍要求 `operation_failed`。

大厅短断和直接登出各自完成后，在恢复或新登录前用原 KCP 连接观察一次。每次探测、等待状态和连续收帧共用 10 秒，全程核对原房间、时间线和连接代次，不发补帧请求。

```text
disconnect / logout 返回 → battle.probe → battle.status 记录基线
→ 取晚于基线 sealedFrame 和最近操作帧的 FightRoom_State
→ 等 receivedFrame 到达该状态帧 → 才允许恢复大厅或新登录
```

例如基线已封到 40，连续收帧到 31。迟到的第 40 帧和排队的状态 40 均不能作证。即使新状态已到 60，连续收帧仍停在 40 也失败。两次观测各保存 `baseline`、`state` 和 `progress`。入场后不再确认执行进度，观测受 [256 帧实时窗口](../txgame/server/services/pvp/modules/internal/room/frame.go)限制。超窗时不能据此判定 KCP 已断开。

```sh
python3 -m pytest -q tests/test_room_lifecycle.py::test_room_lifecycle --bundle artifacts/lifecycle \
  --manifest artifacts/lifecycle/manifest.json --run-dir runs/lifecycle-01
```

短断后恢复原 SID，直接登出后用新 SID 查询并重进同房。操作数从 1 连续到 4。终帧取普通包当前地图战斗时长（毫秒）除以 50，同时核对公开开战与截止时间。pytest 对目标业务 ID 读取两份进程日志，确认自然结束只回收 Room actor，停 Game 后才回收 Role actor，剩余节点可依次停止。[R2 两轮记录](#r2) · [原构建实测](evidence/room-lifecycle-darwin-amd64.json) · [制品清单](manifests/room-lifecycle-darwin-amd64.json)

### Game 归属恢复竞争

[六进程用例](tests/test_ownership.py)先让角色归属 Game A。停止 A 后读取其正常退出确认和仍指向 A 的 Locator 记录，再启动 Game B/C。两个 Gate 各发送一次选角，随后独立登录核对订阅、Pong、实际 Game 和两份 Role actor 激活日志。account-observe 使用同次部署的配置只读查询。

```sh
python3 -m pytest -q tests/test_ownership.py --bundle artifacts/ownership \
  --manifest artifacts/ownership/manifest.json --run-dir runs/ownership-01
```

使用普通制品。两个客户端分别记录选角发送次数、实收 Ready 或明确拒绝帧。若准备期间仅观察到传输断链，须确认该代未收到 Ready、拒绝或会话结束帧。pytest 同时在隔离 Redis 上读取本次竞争窗口内的 Lua 写入，只取本轮角色的 UID 接入记录。若两次接纳先后成功或一端只有断链证据，必须看到旧 Gate 接纳、退休时清空 Gate/SID/CID 并保留票据水位、新 Gate 以更高序号接纳，最终 SID 与新端 Ready 一致。仅一次写入时，同样核对接入记录与收到 Ready 的客户端一致。玩家验收接口未提供具体 WS 关闭码。仅归档本轮角色的身份和许可变更。

[原构建接管实测](evidence/ownership-takeover-darwin-amd64.json) · [原制品清单](manifests/ownership-takeover-darwin-amd64.json) · [原断言的两次失败和一次通过](evidence/ownership-darwin-amd64.json)

### 有限 Sched 调度

[双进程拓扑](topologies/sched.json)分别启动 Game 和 Sched。两者都应声明实体承载资格并公布业务 Unary 地址，只有 Game 公布单向通信入口。构建机执行上面的 `tools/prepare.py` 时一并交付 `sched-probe`。运行机复用普通服务包、clusterctl、制品清单和已编译的工具。

```sh
python3 -m pytest -q tests/test_sched.py --bundle artifacts/my-build \
  --manifest artifacts/my-build/manifest.json --run-dir runs/finite-sched-01
```

pytest 暂停固定巡检并等在途执行结束，记录两个目标的 Redis 计数基线。随后用工具向 GlobalSched actor 登记两份一次性任务，读取 GlobalGame actor 与 Server(1001) actor 的 Locator 归属，核对两者均为本轮 Game 实例。原样重复登记后，分别读回 Revision、ExecutionID 和计数。环境关闭时核对成员摘除、进程退出码及隔离依赖回收。[定向结果](evidence/finite-sched-darwin-amd64.json) · [适用制品](manifests/finite-sched-darwin-amd64.json)

### Game/Pvp 五进程装配

[拓扑声明](topologies/split-services.json)先启动 Game、Pvp，再启动两台 Gate 和一台 Login。用例从 clusterctl 的 `ready.members` 核对五条登记的进程与服务身份、路由及各自公布的端点，再按逆序逐个停服。每次停服须撤销该进程的全部登记，最后等待本轮成员表清空。双玩家房间操作仍见合进程与双 Gate 用例。

```sh
python3 -m pytest -q tests/test_combined_services.py::test_split_services \
  --bundle artifacts/my-build --manifest artifacts/my-build/manifest.json --run-dir runs/split-services-01
```

[R2 五进程复验](#r2-system) · [原构建实测](evidence/split-services-darwin-amd64.json) · [原制品](manifests/split-services-darwin-amd64.json)。

### 合服制品接线

构建机从已有普通制品目录和独立选定的清单复制服务包与 txbot，验证 SHA-256。公开入口同时交付构建机使用的 `merge-snapshot`，制备脚本用它从选定服务包生成快照。新目录另含 clusterctl、完整合服配置快照、目录管理命令 `server-merge` 与只读工具 `merge-observe`。清单分别标识这些制品。快照绑定源程序包摘要，应用在本轮解包副本，配置版本由生成的配置加载器核对。

```sh
python3 tools/prepare_merge.py --txgame ../txgame \
  --bundle artifacts/my-build --manifest artifacts/my-build/manifest.json --output artifacts/merge
python3 -m pytest -q tests/test_merge_wiring.py --bundle artifacts/merge \
  --manifest artifacts/merge/manifest.json --run-dir runs/merge-wiring-01
```

pytest 用 `clusterctl up --config-snapshot` 启动 Game、两台 Gate 和两台 Login。txbot 以 `player.servers` 读取两台 Login 的服务器列表；目录管理命令省略 `--file` 读取当前目录；存储工具的 `wiring` 对本轮 Mongo、角色 Redis 和 Locator 执行只读探测，并与环境就绪结果交叉核对。四阶段连续性的既有入口和适用构建见[原合服记录](../txgame/docs/acceptance/merge-continuity-20261129.md)。

原构建无源码接线实测通过，首次管理命令输出混入日志的记录与修复后结果见[定向验收](evidence/merge-wiring-darwin-amd64.json)和[制品清单](manifests/merge-wiring-darwin-amd64.json)。

### 合服连续性四阶段

[四阶段入口](tests/test_merge_continuity.py)沿用同一普通服务包、合服快照和普通 txbot。用上节的准备命令重新交付 clusterctl 与 merge-observe，前者提供运行中成员查询，后者的 `evidence --wait-mongo` 在正式 Fusion 写回期间保持旧 Game 在线。先前接线用例的归档清单对应旧版工具。

```text
before 双服建角 → 发布未来生效的 2→1 → pending 分榜、跨服选角未获 Ready
→ online 原 WS 跨过生效点、合榜 → 等待并核对 Mongo / Redis
→ 原址重启 Game → restored 原角色只读恢复 → 核对新 Game 实例 ID、终态与退出
```

两台 Login 分别以同一账号为 1 服签票。生效前只列出 1 服角色。经 Gate 选择 2 服角色须收到一次 `account_rejected`，无 Ready、无角色 SID，原连接可改选 1 服角色并获得一次 Ready。生效后列表须包含两名角色及各自出生服，第一次选 2 服角色即成功。`loginChecks` 记录实际列表、选择结果、代次和发送次数。超时、断链或换代不能代替上述结果。

客户端看到的账号错误无法区分跨组拒绝与 Gate 下游已发 RPC 超时。跨组选择返回 `ErrForbidden` 由 [Go 选角规则](../txgame/server/services/internal/rolecreation/repository_test.go)单独验证，[Gate 超时反例](../txgame/server/services/gate/handler/ticket_resolver_test.go)说明错误映射边界。系统用例只判定公开结果。

恢复阶段从 `Rank_GetServerRank.myRank` 读取等级，核对榜单中的本人记录、归属和积分。即使等级没有变化，`Role_AdvanceLevel` 也可能补写榜单。离线反例要求缺榜时验收失败，并检查该步骤只发出榜单查询。

<a id="r2-merge"></a>
**R2 合服接线**　2026-12-12，本机 Docker。首轮因断言要求服 ID 升序而失败。两个 Login 按配置返回 `[1001, 1, 2]`。保留实际顺序，逐端排序比较完整列表，仍能发现缺项、多项和重复项。复验 6.586 秒通过，核对空目录、配置快照、Mongo、Redis 和 Locator 接线。原构建记录独立保留。

**R2 四阶段实测**　沿用[接线复验的制品](manifests/r2-merge-darwin-amd64.json)，总计 658.022 秒。[运行记录](evidence/r2-merge-darwin-amd64.json)包含首轮接线失败、复验和四阶段结果。两名角色同账号，出生服分别为 1 和 2。

| 阶段 | 两名角色各自的等级 | 实际观测 |
| --- | --- | --- |
| before | 2 | 分榜，两台 Login 的票据经 Gate 跨服选角均返回账号错误，未区分服务端原因。Locator 指向原 Game |
| pending | 3 | 发布 Revision 1，2 服并入 1 服尚未生效，分榜和选角范围不变 |
| online | 4 → 5 | 两条原 WS 连接各自保持 SID 和连接代次，生效前查询 406 次。生效后两人成绩都在 1 服，持两台 Login 的票据均能选中 2 服角色 |
| restored | 5 | 原址重启 Game，实例 ID 与 NID 均变化，两条 Locator 归属指向新 Game。两台 Login、两台 Gate 身份不变，榜单仍包含两名角色 |

沿用 Fusion 600 秒配置，旧 Game 在线时等待并核对存储耗时 604.061 秒。重启前后均验证 Mongo 账号投影、合服目录和两份角色数据，Mongo 与 Redis 的等级、出生服一致。保留 Redis，未验证仅从 Mongo 冷加载或迁移历史成绩。六次服务进程退出码均为 0，最终注册成员清空，四个依赖容器均已回收。

```sh
python3 -m pytest -q tests/test_merge_continuity.py::test_merge_continuity \
  --bundle artifacts/r2/merge --manifest manifests/r2-merge-darwin-amd64.json \
  --run-dir runs/merge-check --junitxml=runs/merge-check/junit.xml
```

### 配置发布与回滚

[普通制品用例](tests/test_config_rollout.py)以同一服务包启动 Login、Gate 和两个独立 Game 进程。clusterctl 切换运行副本的配置快照，新启动的 Game 加载新版本。txe2e 控制每台 Game 的停启顺序，在替代进程启动前领奖，从而确定本次请求由哪一版 Game 处理。

| 七次领奖的时点 | 应得道具 ID |
| --- | --- |
| A 初始运行、发布 B 后两台尚未重启、停止第一台后仅存旧 A | 1、1、1 |
| 第一台已按 B 重启，停止第二台后仅存新 B | 2 |
| 发布 A 后两台尚未重启、停止第一台后仅存旧 B | 2、2 |
| 第一台已按 A 重启，停止第二台后仅存新 A | 1 |

每一步用同一账号重新登录并选择同一角色，pytest 核对领奖前背包、领奖响应的道具和数量、再次查询的完整背包。正常七阶段结束时道具 1 共四件，道具 2 共三件。随后两个坏配置各在独立候选进程上验证拒启，并在原服务上各领取道具 1 一次，最终分别为六件和三件。离线反例覆盖玩家身份变化及背包增量错误。正式选择器为 `tests/test_config_rollout.py::test_config_rollout`。见[txgame 配置发布契约](../txgame/docs/configuration.md#外部业务配置发布)。

制备时将 BASE_BUNDLE 与 BASE_MANIFEST 指向本轮普通制品目录及其清单，再传入两份 txgen 导出的 JSON 根目录。生成目录包含同一服务包、普通 txbot、更新后的 clusterctl、两份快照和本次清单。每份快照绑定同一原包 SHA-256。

```bash
python3 tools/prepare_release.py --txgame ../txgame \
  --bundle "$BASE_BUNDLE" --manifest "$BASE_MANIFEST" \
  --config-a "$CONFIG_A" --config-b "$CONFIG_B" --output artifacts/config-rollout
```

<a id="r2-config"></a>
**R2 普通包实测**　2026-12-12，本机 Docker。[验收清单](manifests/r2-config-darwin-amd64.json)复用 [R2 普通归档和 txbot](manifests/r2-base-darwin-amd64.json)，两份快照均校验来源归档。首次 8.473 秒通过，补齐每次领奖的 Game 实例和背包内道具 ID 检查后，同制品复验 8.599 秒通过。[两轮记录](evidence/r2-config-darwin-amd64.json)分别保存用例摘要与结果。[原发布制品清单](manifests/config-rollout-darwin-amd64.json)仅适用于原构建。

- 复验首个宿主为 `game-b`。发布配置 B 后尚未重启时仍发道具 1，随后依次停启 `game-b`、`game-a`。回滚配置 A 时保持相同顺序。九次登录的 SID 各不相同，账号与角色始终相同。每步只检查当时仍在运行的 Game 实例日志，只有一个实例激活了该角色。
- 七次领奖依次获得 `1 1 1 2 2 2 1`。缺失道具表与错误 schema 的候选分别退出 1，日志命中各自原因，拒启后原成员、端点不变。原服各再发一件道具 1，最终为六件和三件。每轮八次常规服务进程退出码均为 0，四个依赖容器均已回收。
- 该用例验证跨进程背包读回和程序摘要不变。最终 Mongo 写回由带独立存储探针的用例验证。

对已交付的制品复验时，指定独立清单和全新结果目录。

```sh
python3 -m pytest -q tests/test_config_rollout.py::test_config_rollout \
  --bundle artifacts/r2/config --manifest manifests/r2-config-darwin-amd64.json \
  --run-dir runs/config-check --junitxml=runs/config-check/junit.xml
```

## 系统验收与离线回归

pytest 的 `system` 标记覆盖使用制品夹具的系统用例。下面两条命令分别运行离线断言、列出全部系统用例。在 txe2e 根目录执行。

```sh
python3 -m pytest -q -m 'not system'
python3 -m pytest --collect-only -q -m system
```

| 入口 | 制品与实际观测 |
| --- | --- |
| [合服四阶段](tests/test_merge_continuity.py) | 用 prepare_merge.py 交付普通包、普通 txbot、目录工具和只读探针，核对原宿主、生效点、最终 Mongo 写回和重启后的新 Locator。 |
| [配置发布、回滚及候选拒启](tests/test_config_rollout.py) | 用 prepare_release.py 交付普通包和 A/B 快照。两种坏配置各启动独立候选 Game，核对退出原因、注册成员与原角色领奖。 |
| [Sched 发布恢复](tests/test_sched_release.py) | 用 prepare.py --sched-release 交付专用 A/B 代码制品、clusterctl 与 sched-probe。覆盖 Sched 停机到期、任务/类型暂停、Game 换宿主和同一批次去重。有限 Sched 继续使用普通制品。 |
| [Room 生命周期及显式排水](tests/test_room_lifecycle.py) | 用 prepare.py 交付普通包、txbot 和 txctl。四个实例分别执行 drain、wait-drained，再核对退出结果及 Actor 日志。 |
| [玩家场景](tests/test_player_scenarios.py)、[大厅控制](tests/test_lobby_control.py)、[双 Pvp 宿主](tests/test_battle_hosts.py) | 普通 txbot 通过公开场景命令及 stdio 验证双玩家、大厅 SID/Ack、KCP 新旧宿主和结算。弱网与发生器专项留在 txbot。 |

按行选择对应制品与用例，在独立运行目录执行 `python3 -m pytest <用例> --bundle <制品目录> --manifest <选定清单> --run-dir <新目录>`。旧清单及报告对应各自原构建。[R1-E](#r1-e) 已覆盖 Sched 发布恢复和 Room 显式排水，其余场景按各自实测记录判定。

R2 的[配置发布](#r2-config)和[合服](#r2-merge)均复用 [R2 基础清单](manifests/r2-base-darwin-amd64.json)中的 `program.tar.gz` 与 `txbot`。两个专项重新交付的 `clusterctl` 摘要相同，与基础清单中的归档摘要不同。解包比对确认三份工具的 `__main__.py`、`due_local.py` 和 `due_evidence.py` 内容逐字节一致。验收按各自的制品清单校验。

<a id="r2-system"></a>
### R2 分进程装配、大厅控制和战斗场景

2026-12-12，本机 Docker，darwin/amd64。复用 [R2 普通 test 归档、clusterctl 和 txbot](manifests/r2-base-darwin-amd64.json)，7 个文件摘要均匹配。[四组实测记录](evidence/r2-system-darwin-amd64.json)保存每组用例版本、JUnit、环境和脱敏观测摘要。9 个用例全部通过，其中 2 个加强断言后单独复验。共 43 次服务进程正常退出，44 个隔离依赖容器已移除，运行前后原有容器 ID 集合一致。

| 定向入口 | 实际结果 |
| --- | --- |
| [分进程装配](tests/test_combined_services.py)、[单 Gate 重启](tests/test_gate_restart.py)、[大厅控制](tests/test_lobby_control.py) | 首轮 3 项共 19.705 秒。五个独立进程按实例注册，Game、Pvp 各有独立 NID，Node 与 Mesh 对应，Route 无交集，双 Gate 公告不同 WS 端点，逆序退出。 |
| 单 Gate 重启和大厅控制复验 | 2 项共 17.231 秒。Gate 重启打断第 1 代在线连接，旧 SID 12 恢复 1 次，收到 1 次 SessionEnded、0 次 Ready。重登不建角，后续 stdio 登录的 SID 为 26，角色与背包一致。另一个独立用例核对同玩家订阅先于 Ping 返回，SID 14 恢复后依次回放 7、8、9，客户端累计 Ack 从 6 到 10，直至 EOF 均无错投、重投。Gate 裁剪另见[双 Gate 专项](#双-gate-会话验收)。 |
| [双 Pvp 宿主](tests/test_battle_hosts.py) | 86.597 秒。地图 1002 单人准备 2 秒后自动开战，3 秒到期。宿主 A 排水时两个房间均通过 KCP 收到终局状态。宿主 B 创建新房，60 秒自然结束。四个房间 ID 互异，两名玩家原大厅 SID 均可 Ping 和 Ack。宿主退出后的 Resume 失败仅说明无法恢复该连接。 |
| [五个普通玩家场景](tests/test_player_scenarios.py) | 共 72.993 秒。lobby 验证新建角色与原角色重登，replay 验证原 SID 回放三条离线通知，battle 验证复用凭据重连前后操作均入帧。battle-pair 分别用地图 1001 配蓝方搭档和 1002 配红方搭档，均验证超过 256 帧后原 SID 追帧、新登录从零冷恢复及房主退出后另一方继续操作。 |

复验时从新目录收集结果。此命令只选中上述九项。

```sh
python3 -m pytest -q -m system tests/test_combined_services.py::test_split_services \
  tests/test_gate_restart.py tests/test_lobby_control.py tests/test_battle_hosts.py \
  tests/test_player_scenarios.py --bundle artifacts/r2/base \
  --manifest manifests/r2-base-darwin-amd64.json --run-dir runs/r2-system-check \
  --junitxml=runs/r2-system-check/junit.xml
```

<a id="system-coverage"></a>
### 系统验收覆盖范围

2026-12-12 离线通过 49 项及 19 个子测试。按 pytest 收集到的 26 个系统用例标识逐项核对，同一标识优先记入最近一次通过的构建。各行互不重复。

| 适用构建 | 去重项数 | 取证范围 |
| --- | ---: | --- |
| R2 同一服务归档和 txbot | 18 | [大厅与 KCP](#r2) 6 项、[配置发布](#r2-config) 1 项、[合服](#r2-merge) 2 项、[本批](#r2-system) 9 项 |
| R1-E | 5 | [新账号、跨 Game 归属与接管、并发选角、有限 Sched](evidence/r1e-base-darwin-amd64.json)及[双版本 Sched 发布恢复](evidence/r1e-sched-darwin-amd64.json) |
| E6 | 3 | [Game/Pvp 正序合进程与受管写回](evidence/e6-combined-darwin-amd64.json)、[单 SID 容量及实例预算](evidence/e6-gate-darwin-amd64.json) |

迁移范围内的用例均已取得通过记录。后两行未用 R2 重跑，Sched 发布恢复还需要配套的 A/B 制品。保留 E6 原构建 10/25 和各轮失败记录。此表不代表一次全量运行。

切换前的离线制品清单覆盖[合服](manifests/merge-system-cutover-darwin-amd64.json)、[配置候选拒启](manifests/config-rollout-candidates-darwin-amd64.json)、[Sched A/B](manifests/sched-release-darwin-amd64.json)和[普通玩家与显式排水](manifests/lifecycle-drain-darwin-amd64.json)。这些清单只对应各自的原构建。

生产方入口接入后的 darwin/amd64 离线制包清单见[普通包](manifests/producer-base-darwin-amd64.json)、[合服](manifests/producer-merge-darwin-amd64.json)、[配置 A/B](manifests/producer-config-darwin-amd64.json)和 [Sched A/B](manifests/producer-sched-darwin-amd64.json)。本机构建目录为 `artifacts/producer-final/{base,merge,config,sched}`。合服与配置制备复用该普通包的归档与玩家程序。已逐文件比对四份 clusterctl 与当时的入口源码，并核对各文件摘要、三份配置快照内的来源标记、Sched 声明摘要及 A/B 服务二进制差异。该轮仅验证制备与离线入口。
