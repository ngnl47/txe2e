# txe2e

独立系统验收工程。E1 交付并核对普通 test 服务包与普通玩家二进制。E2 交付 txgame 环境工具（`clusterctl`）并验证两种拓扑的启停。E3 的两个 pytest 系统用例使用同一份 E2 清单。

## 准备与核对

在构建机准备 txgame、txbot 以及两者 go.mod 声明的本地依赖，使用生产工程指定的 Go 版本。以下命令从 txe2e 目录执行，Python 使用 3.12 或以上版本。

```sh
python3 tools/prepare.py --txgame ../txgame --txbot ../txbot --output artifacts/my-build
python3 tools/verify.py artifacts/my-build/manifest.json artifacts/my-build
```

prepare 通过 txgame 的公开入口 `cmd/package-acceptance.py` 按名称请求服务包、clusterctl 和所需探针。它校验生产清单的平台、制品集合、相对路径及各文件实际 SHA-256，将生产方条目原样写入最终清单，再通过 txbot 的 `tools/package-player.sh` 交付玩家程序。清单记录平台、生产仓库 HEAD、工作树是否有改动、Go 版本、本地替换依赖的版本，以及每份文件的相对路径与 SHA-256。dirty 表示该工作树有待提交内容，复用该轮构建应按摘要取原件。重打包应选新目录并生成新清单。已有归档和输出目录均保留。

只核对制品时，复制选定清单、两个制品、tools/verify.py 与相邻的 tools/fixtures 到同平台运行机。verify 仅使用 Python 标准库，校验平台与摘要，解到临时目录，检查启动脚本、server 摘要、test YAML 引用、配置组链接和发布数据；仅运行 server 帮助入口。对普通 txbot 分别在大厅配置和有效公钥配置下发送 stdio exit 并校验对应结果，另以错误公钥确认配置被拒。随工具提供的 RSA 公钥只用于解析检查，没有对应私钥；真实握手需要 E2 战斗拓扑的独立密钥。二进制缓存位于 artifacts/，选定的清单可单独归档至 manifests/。

## E2 txgame 环境工具

人工和自动化共用一个入口。txgame 环境工具负责环境操作，txbot 只持有玩家连接，测试侧读取两个进程各自的 stdout。将制品、清单及 topologies/ 复制到运行机后即可执行，示例在制品目录下运行：

```text
终端 A   ./clusterctl up --archive ./program.tar.gz --topology-file ./topologies/lobby.json --run-dir ./lobby-01
         等待 stdout 返回 ready，读取 nodes.login.httpUrl
终端 B   ./txbot --run-mode stdio --login <loginUrl>
         {"id":"1","op":"player.login","player":"p1","credential":"debug:manual"}
终端 A   {"id":"2","op":"restart","node":"gate"}
         {"id":"3","op":"stop"}
```

battle 使用 `--topology-file ./topologies/battle.json` 并使用新的 run-dir；玩家追加 `--battle-config <ready.nodes.arena.battleConfig>`。公开环境契约和镜像版本见 [txgame 环境入口](../txgame/cmd/README.md#启停用于调试或验收的本机拓扑)。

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

构建机的 txclient 使用锁定依赖（`npm ci`）。运行机需 Node.js（本轮 v26）、Python/pytest 及本地 Docker 镜像。额外交付的 `dual-gate.mjs` 打包现有 WS 观察器与 BON 协议，以控制消费并读取线上帧。运行目录只需清单、普通制品、观察器和 txe2e 的测试文件。

```sh
python3 tools/prepare.py --txgame ../txgame --txbot ../txbot --txclient ../txclient --output artifacts/dual-gate
python3 -m pytest -q tests/test_dual_gate.py::test_dual_gate --manifest artifacts/dual-gate/manifest.json \
  --bundle artifacts/dual-gate --run-dir runs/dual-01
```

`clusterctl up --topology-file topologies/dual-gate.json` 提供 login、game、gate-a、gate-b 的实例身份，两端 WS 和指标地址，以及本轮隔离 Redis 的容器 ID 与 DB。pytest 在 online、双方分别 offline/restored 的五个稳定阶段读取绑定。观察器验证暂停消费、最后 Ack、原始命令及 BON、连续回放、对端 Ack 隔离、恢复不重投及跨存活 Gate 新登录。阶段观察与进程日志保存在 run-dir。[实测记录](evidence/dual-gate-darwin-amd64.json) · [适用制品](manifests/dual-gate-darwin-amd64.json)

## 双 Login 与双 Gate 实例替换

使用上节带 WS 观察器的制品和新结果目录。定向运行：

```sh
python3 -m pytest -q tests/test_dual_gate.py::test_login_replacement_and_gate_restart \
  --manifest artifacts/dual-gate/manifest.json --bundle artifacts/dual-gate --run-dir runs/replacement-01
```

`clusterctl up --topology-file topologies/replacement.json` 启动两个 Login、两个 WebSocket Gate、一个 Game 和一个 Pvp。环境的 stdin 接受 `{"id":"1","op":"stop","node":"login-a"}` 和对应的 `start`。Login/Gate 槽位原址启动，新实例完成服务发现及端口就绪后返回。省略 node 的 stop 关闭整个环境。

```text
两端 WS 在线 → 停 Login A，由 B 签票选角 → 原址启 A、停 B，由 A 签票选原角色
            → 启 B 并检查新票目标 → 客户端关闭两端 WS → 分别替换 Gate A、B
            → 两端旧 SID 恢复被拒 → 原角色新登录 → 经各自 Gate 建房、开战、进入、操作两次、离开
```

pytest 通过 stdio 与普通 WS 观察器同步。两次 Login 停机期间，原角色均查询背包并保持 SID/CID；重登后检查房间 ID、操作计数与帧推进。在线 WS 被重启打断由独立的 `test_gate_restart` 验证。[本轮证据](evidence/replacement-darwin-amd64.json) · [适用清单](manifests/replacement-darwin-amd64.json)

[声明式拓扑回归记录](evidence/instance-topology-darwin-amd64.json)覆盖四份声明、独立启停、部分启动失败与环境回收。旧清单和报告对应各自构建。

## 跨 Game 建角与账号投影

使用 txe2e 的 [账号拓扑声明](topologies/account.json)。一个 Login、两台 WS Gate 和两台 Game 就绪后，pytest 从本轮注册结果取得两个业务 NID。构建阶段通过 `--txclient` 同时交付真实 WS 客户端观察器和 Go 观察工具；运行机使用制品、Python、Node.js 与本地 Docker。

```sh
python3 tools/prepare.py --txgame ../txgame --txbot ../txbot --txclient ../txclient --output artifacts/account-01
python3 -m pytest -q tests/test_account_creation.py --manifest artifacts/account-01/manifest.json \
  --bundle artifacts/account-01 --run-dir runs/account-01
```

空账号登录 → CreateRole 一次且尚无角色 Ready → RoleLogin 一次且收到一次 Ready → Ping、HTTP 角色列表回查、登出 → 查询 Mongo 账号投影和 Due Locator。每个候选均检查账号、角色、出生服和 Pending；只有两个有效归属同宿主时才换独立账号，最多 16 个。归属缺失、观察失败或投影不符均直接失败。每轮记录候选及对应 NID。[首次建角专项原构建结果](evidence/account-creation-darwin-amd64.json)

### 跨 Gate 借号与玩家顶回

上述账号用例在同一环境继续使用已确认的原角色。pytest 经 Login 为原玩家与借号账号取得指向不同存活 Gate 的票，再用 `account-observe borrow-tickets` 调用现有测试 codec 准备两种借号票。票据经 stdin/stdout 交接，归档保存阶段结果、Gate 身份和三个 SID。生产借号授权策略由 Login SPI 负责。

```text
非强制选角被拒 → 原玩家 Ping 成功 → 强制接管 → 原连接关闭
→ 旧 SID 恢复、旧账号票选角均被拒 → 借号方短断后原 SID 恢复并 Ping
→ 原玩家重新登录选回原角色 → 借号连接关闭 → 玩家 Ping、登出 → 恢复被拒
```

[本轮制品验收](evidence/account-takeover-darwin-amd64.json) · [适用清单](manifests/account-takeover-darwin-amd64.json)

## 单 SID 邮箱容量

使用双 Gate 声明和普通 test 服务制品。构建机用 `tools/prepare.py --txgame ../txgame --txbot ../txbot --txclient ../txclient --output artifacts/capacity` 交付观察器；运行机执行：

```sh
python3 -m pytest -q tests/test_dual_gate.py::test_sid_capacity --bundle artifacts/capacity --manifest artifacts/capacity/manifest.json --run-dir runs/capacity-01
```

Gate A 保留 1024 条 × 512 B，Gate B 保留 64 条 × 16 KiB。两轮均在原连接暂停消费，核对逐帧序号、实际入箱字节和最后 Ack，再多发一条。观察器用旧 SID 与最后 Ack 恢复，核对拒绝原因和同角色新 SID。健康玩家在填充前、半满、满额、淘汰后消费有序通知，全程保持 SID/CID。

`packet-config` 从各进程实际使用的 YAML 解码正文上限。邮箱容量取自对应 Gate 启动日志，淘汰原因按实例、角色、SID 和 CID 关联，实际积压取自 Gate 指标。实例总预算保持包内值。[定向结果](evidence/sid-capacity-darwin-amd64.json) · [制品清单](manifests/sid-capacity-darwin-amd64.json)

## Gate 实例重放预算

使用同一双 Gate 拓扑和普通 test 包，向 clusterctl 传入 `--gate-budget 8192 4096`。这两个值只写入本轮各 Gate 的配置副本。pytest 核对启动日志中的实际值和单 SID 上限，玩家端复用 `account-access.mjs`。按上文带 `--txclient` 的方式准备制品后，执行：

```sh
python3 -m pytest -q tests/test_dual_gate.py::test_instance_budget --bundle artifacts/capacity --manifest artifacts/capacity/manifest.json --run-dir runs/budget-01
```

Gate A 两名玩家订阅 → 一人短断并积压两条通知 → 健康订阅者收到通知时暂缓消费，触发回收水位 → 旧 SID 恢复被拒 → 原角色在 Gate B 新登录，重新订阅并用背包快照接续增量。pytest 核对 Redis 中旧 SID 已清除、角色指向新 Gate，以及健康会话的 SID/CID；WS 观察器核对健康订阅持续生效、消费序号连续及两端 Ack 后积压归零。[定向结果](evidence/instance-budget-darwin-amd64.json) · [制品清单](manifests/instance-budget-darwin-amd64.json)

## 新账号登录分配

在隔离的 lobby 拓扑中，用两个不同的新账号凭据各请求一次 `POST /v1/sessions`。分别检查正整数账号 ID、请求的区服 1001、非空票据和空角色数组，再比较账号 ID 与票据均互异。票据仅在内存中比较。

```sh
python3 -m pytest -q tests/test_account_creation.py::test_new_account_allocations --bundle artifacts/account-01 --manifest artifacts/account-01/manifest.json --run-dir runs/login-allocations-01
```

五进程装配、双玩家各自建房和受管数据现由本仓库的分进程与合进程用例覆盖。双 Gate 五阶段回放由 `test_dual_gate` 驱动。[本轮定向结果与适用构建](evidence/package-login-darwin-amd64.json)

### Game/Pvp 合进程与受管写回

拓扑中的一个键对应一个操作系统进程。[正序声明](topologies/game-pvp.json)将 `host` 设为 `["game","pvp"]`，[逆序声明](topologies/pvp-game.json)交换服务选择顺序。clusterctl 将数组按原顺序传给同一个普通服务程序的 `--services`。测试从进程成员与 Due 注册表核对两项服务、各自的 NID、监听端点及不相交的 Route，两侧玩家各经自己的 Gate 创建并操作房间。

按双 Gate 用例的方式用 `--txclient` 准备 WS 观察器。复用同一包运行两种顺序：

```sh
python3 -m pytest -q tests/test_combined_services.py --bundle artifacts/combined \
  --manifest artifacts/combined/manifest.json --run-dir runs/combined-01
```

正序用例还让两个玩家分别领奖、读包、升一级并查自己的排名。保留普通包的 600 秒 Fusion 延迟，在服务运行期间轮询本轮 Mongo；两名角色的原区服、等级和完整背包均与 WS 响应一致后，停止四个服务进程，再做一次最终读回。Rank 按客户端返回的个人名次与榜单条目验收。逆序用例只运行装配和房间断言。

本机无生产源码目录两种顺序通过，总耗时 632.53 秒。正序从开始轮询到两角色 Mongo 数据齐全用时 607.98 秒，两个环境各有四个服务进程正常退出，四个隔离依赖全部回收。[实测结果](evidence/combined-services-darwin-amd64.json) · [适用制品](manifests/combined-services-darwin-amd64.json)

### Room 自然终局与 Role 驻留

[四进程声明](topologies/room-lifecycle.json)启动 Login、一个 WS Gate、Game 和 Pvp。复用普通 test 包和带 `--txclient` 交付的 WS 观察器。测试传入 `--actor-logs`，只在业务 Node 的运行配置副本上打开 Debug 日志。

```sh
python3 -m pytest -q tests/test_room_lifecycle.py --bundle artifacts/lifecycle \
  --manifest artifacts/lifecycle/manifest.json --run-dir runs/lifecycle-01
```

玩家从原 SID 短断恢复，再主动登出并用新 SID 重进同房。操作数从 1 连续到 4。终帧取普通包当前地图战斗时长（毫秒）除以 50，同时核对公开开战与截止时间。pytest 对目标业务 ID 读取两份进程日志，确认自然结束只回收 Room actor，停 Game 后才回收 Role actor，剩余节点可依次停止。[普通包实测](evidence/room-lifecycle-darwin-amd64.json) · [制品清单](manifests/room-lifecycle-darwin-amd64.json)

### Game 归属恢复竞争

[六进程用例](tests/test_ownership.py)先让角色归属 Game A。停止 A 后读取其正常退出确认和仍指向 A 的 Locator 记录，再启动 Game B/C。两个 Gate 各发送一次选角，随后独立登录核对订阅、Pong、实际 Game 和两份 Role actor 激活日志。观察器使用同次部署的配置只读查询。

```sh
python3 -m pytest -q tests/test_ownership.py --bundle artifacts/ownership \
  --manifest artifacts/ownership/manifest.json --run-dir runs/ownership-01
```

准备制品时带上 `--txclient`。两个客户端分别记录选角发送次数、实收 Ready 或明确拒绝帧。若准备期间只观察到 WS 1006，pytest 在隔离 Redis 上读取本次竞争窗口内的 Lua 写入，核对旧 Gate 的角色/SID/CID 从接纳到解除、旧 SID 清零及新 Gate 接纳的 SID 与新端 Ready 一致。缺少任一步都判失败。监听随用例退出，只归档本轮角色的身份和许可变更。

[普通包接管实测](evidence/ownership-takeover-darwin-amd64.json) · [最终制品清单](manifests/ownership-takeover-darwin-amd64.json) · [原断言的两次失败和一次通过](evidence/ownership-darwin-amd64.json)

### 有限 Sched 调度

[双节点拓扑](topologies/sched.json)分别启动 Game node 和 Sched node。构建机执行上面的 `tools/prepare.py` 时一并交付 `sched-probe`，无需指定 `--txclient`。运行机复用普通服务包、clusterctl、制品清单和已编译的工具。

```sh
python3 -m pytest -q tests/test_sched.py --bundle artifacts/my-build \
  --manifest artifacts/my-build/manifest.json --run-dir runs/finite-sched-01
```

pytest 暂停固定巡检并等在途执行结束，记录两个目标的 Redis 计数基线。随后用工具向 GlobalSched actor 登记两份一次性任务，读取 GlobalGame actor 与 Server(1001) actor 的 Due 定位，核对两者均在本轮 Game node。原样重复登记后，分别读回 Revision、ExecutionID 和计数。环境关闭时核对成员摘除、进程退出码及隔离依赖回收。[定向结果](evidence/finite-sched-darwin-amd64.json) · [适用制品](manifests/finite-sched-darwin-amd64.json)

### Game/Pvp 五进程装配

[拓扑声明](topologies/split-services.json)先启动 Game、Pvp，再启动两台 Gate 和一台 Login。用例从 clusterctl 的 ready.members 读取真实进程注册表，用 ready.dueMembers 核对业务 Node、Mesh、Route 和公告端点，再按逆序逐个停服。最后一个实例停止时 clusterctl 等待两张注册表清空。双玩家房间操作仍见合进程与双 Gate 用例。

```sh
python3 -m pytest -q tests/test_combined_services.py::test_split_services \
  --bundle artifacts/my-build --manifest artifacts/my-build/manifest.json --run-dir runs/split-services-01
```

[五进程定向实测](evidence/split-services-darwin-amd64.json) · [适用制品](manifests/split-services-darwin-amd64.json)。

### 合服制品接线

构建机从已有普通制品目录和独立选定的清单复制服务包与 txbot，验证 SHA-256。公开入口同时交付构建机使用的 `merge-snapshot`，制备脚本用它从选定服务包生成快照。新目录另含 clusterctl、完整合服配置快照、目录管理命令 `server-merge`、`merge-player.mjs` 与只读工具 `merge-observe`。清单分别标识这些制品。快照绑定源程序包摘要，应用在本轮解包副本，配置版本由生成的配置加载器核对。

```sh
python3 tools/prepare_merge.py --txgame ../txgame --txclient ../txclient \
  --bundle artifacts/base --manifest manifests/split-services-darwin-amd64.json --output artifacts/merge
python3 -m pytest -q tests/test_merge_wiring.py --bundle artifacts/merge \
  --manifest artifacts/merge/manifest.json --run-dir runs/merge-wiring-01
```

pytest 用 `clusterctl up --config-snapshot` 启动 Game、两台 Gate 和两台 Login。玩家观察器以 `servers` 读取两台 Login 的服务器列表；目录管理命令省略 `--file` 读取当前目录；存储工具的 `wiring` 对本轮 Mongo、角色 Redis 和 Due Locator 执行只读探测，并与环境就绪结果交叉核对。四阶段连续性的既有入口和适用构建见[原合服记录](../txgame/docs/acceptance/merge-continuity-20261129.md)。

本批无源码接线实测通过，首次管理命令输出混入日志的记录与修复后结果见[定向验收](evidence/merge-wiring-darwin-amd64.json)和[制品清单](manifests/merge-wiring-darwin-amd64.json)。

### 合服连续性四阶段

[四阶段入口](tests/test_merge_continuity.py)沿用同一普通服务包、合服快照和玩家观察器。用上节的准备命令重新交付 clusterctl 与 merge-observe，前者提供运行中成员查询，后者的 `evidence --wait-mongo` 在正式 Fusion 写回期间保持旧 Game 在线。先前接线用例的归档清单对应旧版工具。

```text
before 双服建角 → 发布未来生效的 2→1 → pending 分榜、跨服拒绝
→ online 原 WS 跨过生效点、合榜 → 等待并核对 Mongo / Redis
→ 原址重启 Game → restored 原角色只读恢复 → 核对新 NID、终态与退出
```

本轮仅完成代码迁移、离线反例验证与制品构建。正式运行的 pytest 选择器是 `tests/test_merge_continuity.py::test_merge_continuity`，参数沿用 `--bundle`、`--manifest`、`--run-dir`。该选择器是当前唯一四阶段入口，迁移后的完整运行待实测。原四阶段报告和上节的制品接线结果各自保留原构建边界。

### 配置发布与回滚

[普通制品用例](tests/test_config_rollout.py)以同一服务包启动 Login、Gate 和两个独立 Game 进程。clusterctl 切换运行副本的配置快照，新启动的 Game 加载新版本。txe2e 控制每台 Game 的停启顺序，在替代进程启动前领奖，从而确定本次请求由哪一版 Game 处理。

| 七次领奖的时点 | 应得道具 ID |
| --- | --- |
| A 初始运行、发布 B 后两台尚未重启、停止第一台后仅存旧 A | 1、1、1 |
| 第一台已按 B 重启，停止第二台后仅存新 B | 2 |
| 发布 A 后两台尚未重启、停止第一台后仅存旧 B | 2、2 |
| 第一台已按 A 重启，停止第二台后仅存新 A | 1 |

每一步用同一账号重新登录并选择同一角色，观察器核对领奖前背包、领奖响应的道具和数量、再次查询的完整背包。正常七阶段结束时道具 1 共四件，道具 2 共三件。随后两个坏配置各在独立候选进程上验证拒启，并在原服务上各领取道具 1 一次，最终分别为六件和三件。离线反例覆盖玩家身份变化及背包增量错误。正式选择器为 `tests/test_config_rollout.py::test_config_rollout`。正常发布及候选拒启的集群运行待实测。见[txgame 配置发布契约](../txgame/docs/configuration.md#外部业务配置发布)。

制备时传入独立选定的原包清单，以及 txgen 从两份策划副本导出的 JSON 根目录。生成目录包含原服务包、原 txbot、更新后的 clusterctl、两份快照、`bag-player.mjs` 和本次清单。每份快照绑定同一原包 SHA-256。运行观察器需要 Node，运行目录无需 txclient 源码或客户端配置目录。

```bash
python3 tools/prepare_release.py --txgame ../txgame --txclient ../txclient \
  --bundle "$BASE_BUNDLE" --manifest "$BASE_MANIFEST" \
  --config-a "$CONFIG_A" --config-b "$CONFIG_B" --output artifacts/config-rollout
```

本次 darwin/amd64 交付见[制品清单](manifests/config-rollout-darwin-amd64.json)。六项领奖反例和四项快照测试通过，正式用例完成 pytest 收集。另在空目录启动打包后的观察器，确认到达模拟 Login。七次真实领奖和跨进程写回仍待集群验收。

## 系统验收与离线回归

pytest 的 `system` 标记覆盖使用制品夹具的系统用例。下面两条命令分别运行离线断言、列出待实测系统用例。在 txe2e 根目录执行。

```sh
python3 -m pytest -q -m 'not system'
python3 -m pytest --collect-only -q -m system
```

| 入口 | 制品与实际观测 |
| --- | --- |
| [合服四阶段](tests/test_merge_continuity.py) | 用 prepare_merge.py 交付普通包、目录工具与观察器，核对原宿主、生效点、最终 Mongo 写回和重启后的新 Locator。 |
| [配置发布、回滚及候选拒启](tests/test_config_rollout.py) | 用 prepare_release.py 交付普通包和 A/B 快照。两种坏配置各启动独立候选 Game，核对退出原因、注册成员与原角色领奖。 |
| [Sched 发布恢复](tests/test_sched_release.py) | 用 prepare.py --sched-release 交付专用 A/B 代码制品、clusterctl 与 sched-probe。覆盖 Sched 停机到期、任务/类型暂停、Game 换宿主和同一批次去重。有限 Sched 继续使用普通制品。 |
| [Room 生命周期及显式排水](tests/test_room_lifecycle.py) | 用 prepare.py --txclient 交付普通包、观察器和 txctl。四个实例分别执行 drain、wait-drained，再核对退出结果及 Actor 日志。 |
| [玩家场景](tests/test_player_scenarios.py)、[大厅控制](tests/test_lobby_control.py)、[双 Pvp 宿主](tests/test_battle_hosts.py) | 普通 txbot 通过公开场景命令及 stdio 验证双玩家、大厅 SID/Ack、KCP 新旧宿主和结算。弱网与发生器专项留在 txbot。 |

按行选择对应制品与用例，在独立运行目录执行 `python3 -m pytest <用例> --bundle <制品目录> --manifest <选定清单> --run-dir <新目录>`。旧清单及报告对应各自原构建。以上整批切换后的系统场景等待真实进程验收。

本次离线制品清单覆盖[合服](manifests/merge-system-cutover-darwin-amd64.json)、[配置候选拒启](manifests/config-rollout-candidates-darwin-amd64.json)、[Sched A/B](manifests/sched-release-darwin-amd64.json)和[普通玩家与显式排水](manifests/lifecycle-drain-darwin-amd64.json)。每组清单对应独立制品目录；玩家场景可复用最后一组。

生产方入口接入后的 darwin/amd64 离线制包清单见[普通包](manifests/producer-base-darwin-amd64.json)、[合服](manifests/producer-merge-darwin-amd64.json)、[配置 A/B](manifests/producer-config-darwin-amd64.json)和 [Sched A/B](manifests/producer-sched-darwin-amd64.json)。本机构建目录为 `artifacts/producer-final/{base,merge,config,sched}`。合服与配置制备复用该普通包的归档与玩家程序。已逐文件比对四份 clusterctl 与当前入口源码，并核对各文件摘要、三份配置快照内的来源标记、Sched 声明摘要及 A/B 服务二进制差异。该轮仅验证制备与离线入口。
