# 大厅旁路压测

从 txe2e 根目录使用 Python 3.12+。只有单独执行运行命令才会接入集群。pytest 的系统验收继续使用普通 test 包和普通 txbot，压测复用 txbot 工程交付的独立 txbench。测试凭证会在目标区服创建账号和角色，使用专用测试环境。

供给率、完成率的计算和托管取证顺序见[旁路压测如何判定](../docs/design.md#旁路压测如何判定)。

```text
external   已有集群 ──────────────────────┐
managed    clusterctl 装配 → 等待集群就绪 ─┤
                                        ↓
txe2e → txbench 分片 → 单一 Login 签票 → Gate WS → 选角、预热
     → 全片 Ready → 统一放行 → 到期停止发起 → 结算
       external → 关闭发生器
       managed  → 在线等待 Gate 裁剪 → 允许关闭 → 回收本轮环境
     → 同包 txbench summarize → 结合退出与取证判定
```

## 制品交付

构建端使用各工程的公开打包脚本，运行端使用交付目录，支持把目录复制到没有 Go 源码的机器。每次选择新目录。清单记录平台、来源提交、工作区是否有改动、本地依赖和 SHA-256。工作区有改动时，仅凭提交号无法重建本轮包。

```sh
# external 只交付本机 txbench
python3 tools/prepare.py --bench --txbot ../txbot --output artifacts/ide

# managed 另交付 clusterctl 与 program-bench.tar.gz
python3 tools/prepare.py --bench --txbot ../txbot --txgame ../txgame --output artifacts/bench

# Linux 跨机交付，编排端可以是 Mac
GOOS=linux GOARCH=amd64 CGO_ENABLED=0 python3 tools/prepare.py --bench \
  --txbot ../txbot --txgame ../txgame --output artifacts/bench-linux
```

## external 接入已有进程

先在 IDE 启动支持测试凭证的 Login、Gate、Game，可以合在一个进程。使用独立发生器运行有限计划，在 IDE 选择目标进程采集 CPU、内存和阻塞情况。

```sh
python3 -m bench.run --target external --bundle artifacts/ide \
  --login http://127.0.0.1:9102 --server 1001 \
  --sessions 100 --up-rate 20 --down-rate 20 --duration 120s
```

仅传一个 Login HTTP 根地址，可使用已有负载均衡入口。每个账号经 `/v1/sessions` 取得票据，按票据返回的 WebSocket 端点接入。没有 Gate 地址参数、挑选 Gate 的重试或 Login 故障转移。发生器使用独立的本轮账号前缀。停机、清理数据和采集 Profile 由环境持有者决定。

默认本机一片。外部模式每片登录间隔为 120 ms 乘以本机分片数，避免持续超过 debug 默认每 IP 每秒 10 次的额度。可指定 `--ramp-ms` 调整每片间隔。IDE 共用主机和采样开销会影响结果。服务端二进制摘要留空，`serverEvidence.status=not-collected`，通过只说明本轮客户端供给及完成达标。

要在 GoLand 中查看同一发流窗口的 CPU 和堆快照，可以使用带 `txbench` 标签的[诊断构建](../../txgame/server/cmd/server/profile_txbench.go)。由目标进程的启动方设置 `TXGAME_PROFILE_DIR`，启动后从该目录的 `<服务端 PID>.addr` 读取本机回环地址。等到 `run.json` 的 `Start`，在窗口内依次采集，预留足够时间。普通 debug 构建可直接发 20/20，不提供这个 HTTP 采样入口。

```sh
# 在目标主机执行，SERVER_PID 为本轮目标服务进程号
addr=$(cat "$TXGAME_PROFILE_DIR/$SERVER_PID.addr")
curl -fsS "http://$addr/debug/pprof/profile?seconds=6" -o cpu.pprof
curl -fsS "http://$addr/debug/pprof/heap" -o heap.pprof
```

在 GoLand 中执行 `Import Pprof Profile`，分别选取两个文件。采样由目标环境持有者控制，txbench 只需 Login 地址。

## managed 托管集群

本机使用 [lobby](../topologies/lobby.json) 或 [dual-gate](../topologies/dual-gate.json) 的实例声明及已准备的 Docker 镜像。只接受诊断 test 包。txgame 环境工具为本轮分配端口、数据空间，确认注册和就绪，返回 Login 地址和逐 Gate 指标地址。诊断环境的 Login 每 IP 限速和突发额度均为 2000，普通包和外部环境保持原配置。

```sh
python3 -m bench.run --target managed --bundle artifacts/bench \
  --topology topologies/dual-gate.json --shards 2 \
  --sessions 20 --duration 30s --down-rate 50
```

本机默认每片按 25 ms 间隔准备托管会话。正式开始前的准备时间默认按最大分片的登录间隔总和加 15 秒估算，可通过 `--prepare-seconds` 单独调整。准备期不足会中止本轮，窗口不顺延。托管拓扑使用一个 Login，要求总会话数能均分到各 Gate。每个 Gate 在基线及结束时必须保持各自的 SID 数。

### Linux 跨机

复制[单 Gate 示例](cloud-inventory.example.json)或[双 Gate 示例](cloud-inventory.dual-gate.example.json)，按本轮资源替换 SSH 目标、密钥路径和私网地址。双 Gate 的 `loginHost` 选择承载唯一 Login 进程的宿主。每个发生器宿主指定分片及每进程 GOMAXPROCS。依赖、Game、Gate 和发生器使用各自的专用宿主。

- 控制机提前核对 SSH 主机指纹，使用严格校验。业务网络走私网，开放本轮依赖、发现、动态 RPC、Login 和 Gate 所需内网端口。
- 远端准备 Python 3.9+、tar、sysstat、procps、chrony 和足够的文件描述符。开始和结束核对校时，保留进程及系统工具输出。
- 依赖宿主预装 Docker Compose v2 与 `redis:8.8`、`mongo:8.0`、`quay.io/coreos/etcd:v3.5.15`、`nats:2.14.6-alpine`。仅回收本轮独立 Compose 项目。

```sh
# 只渲染和核对部署目录，未分配正式开始时间，不使用 SSH
python3 -m bench.run --target managed --bundle artifacts/bench-linux \
  --inventory /path/to/inventory.json --output runs/cloud-01 --prepare-only \
  --sessions 20 --duration 30s --down-rate 50 --prepare-seconds 180

# 独立运行步骤，需有实际目标环境及执行授权
python3 -m bench.run --remote-run runs/cloud-01
```

指定 inventory 时省略 `--prepare-only` 会直接执行。控制端复核已准备的文件摘要，使用一次性运行目录。各宿主上传完成后冻结统一 UTC 窗口，默认 180 秒准备期包括依赖、服务启动和玩家预热。Login 等待所有 Gate 登记后启动。远端监管进程脱离 SSH，独立执行期限与退出取证。停止顺序为发生器、Gate、Game、依赖。同阶段并行，未确认业务进程退出时保留依赖至自身监管期限。远端证据位于 `/tmp/<RunID>/<HostID>`。失败后保留证据，重新执行要用新目录和新运行身份。

离线汇总优先选用已取回证据的发生器宿主，沿用同包 `txbench` 和本轮完整 `run.json`。传输失败时仅将汇总操作转到其他已启动的发生器宿主，每台最多尝试一次，不重新发流。缺片仍计入计划分母。`txbench summarize` 返回 1 时直接保留未达标结果，不换机重算。`evidence.json` 记录返回汇总的 `summaryHost` 和传输错误，即使换机汇总达标，发生传输错误的轮次也判失败。

## 两种负载与判定

| 每会话上行/下行 | txbench 场景 | Game 行为 |
| --- | --- | --- |
| 20/20，编排默认 | `txbench-pong-v1` | 每次一个 Pong。普通 IDE 构建可用，托管诊断包选择 `pong` |
| 20/50 | `txbench-alternate-v1` | 需要 `txbench` 构建标签和 `TXBENCH_PING_EXTRA_DOWN_COUNT=alternate`，交替 1、2 条 Notify 再返回 Pong |

每个账号预热两次检查下行约定，排除预热量。Go 负责发送、顺序校验、累计 Ack 和合并直方图。窗口内可追赶尚未发送的请求，已发请求不自动重投。实际预期下行按 ProbeID 逐条累计。

1. `run.json` 固定完整计划、分片范围、客户端和服务端程序摘要。归档摘要单独见 `manifest.json`。编排把观察到的退出码写入 `*.observed.json`，保留原件。
2. `summary.json` 分别报告 `SupplyRate`、`LoadSatisfied`、实际已发的上下行完成率、响应时延和 Gate 分布。分片及汇总的完成率至少 99.99%，响应 P99 小于 60 ms。供给不足时，即便 `ClientPassed=true` 也不判目标通过。缺片、坏片保留完整分母并汇总健康部分。
3. 托管模式在放行前取基线，结算时分片提交最终 Ack 并保持在线。逐 Gate 读取正式邮箱指标，核对消息、正文和记账字节归零，发布错误及回收为零，各自发布增量与该端点实收相等。核对后才发关闭许可，随后校对在线数和每片汇总。该证据仅覆盖实际探针及 SID 邮箱路径。
4. `evidence.json` 给出最终结论和失败原因。本机托管环境逐项核对启动时的运行身份、实例名、PID、退出码和依赖回收记录。迟到、取消、异常退出、强杀、托管取证缺失或环境回收异常均使本轮失败。不得用外部模式推断服务端零丢失。

[本机及屏障离线断言](../tests/test_bench.py)和[跨机离线断言](../tests/test_bench_remote.py)使用替身。原云端结果见[原构建报告](../../txbot/docs/acceptance/cloud-final-report-20261202.md)，不代表本批实测。

<a id="s3-c"></a>
## S3-C 编排与取证

新托管轮需交付配套的 [txbench](../../txbot/README.md#t3-d2-同机分片启动) 和 [clusterctl](../../txgame/cmd/README.md#bench)。外部模式仍只指定一个 Login，不读取服务端指标，不控制目标进程。

```text
全片 Ready → 逐 Gate 记录 SID 数与发布基线 → 同一窗口发流
    → 逐片提交 Ack，按签票端点统计实收 → 逐 Gate 核对发布增量与邮箱清零
    → 允许关闭 → 逐片记录角色在线数 → 退出 → 同包汇总与结算逐项核对
```

- **计划与身份**　`evidence.json` 在启动前记录 `plannedUp`、`plannedDown`。未取得结果时实发量未知。按进程所属分片核对文件里的 ID 和范围，避免错片挤掉健康片。Ready、结算和结果使用同一份清单摘要，摘要由 Go 计算。完整供给和已发完成分别判断，原阈值保持不变。
- **托管证据**　按 `wsUrl` 汇合各片 `ReceivedByGate` 和各 Gate 的发布增量。清零后发出所有许可时，`serverEvidence.status` 为 `captured`。随后逐片核对 `OnlineAtPermit`、成功上行、实收下行，并比对汇总 Gate 分布与基线，全部符合才记 `passed`。在线数反映 txbot 在许可时已知的角色接入状态，无法证明此前每个时刻都在线。最终结论以整轮 `status` 为准。
- **跨机退出**　区分文件未生成、传输错误和超时。宿主就绪后只认编排端的停止文件。逐个核对声明的进程与实际退出码，含同宿主的 Login。Compose 受控退出且依赖清理成功时允许 130。业务进程退出未确认时保留依赖至监管期限，已确认非零退出时仍回收依赖并判失败。

2026-12-13 离线回归使用文件、短命子进程和本机回环替身。txgame 命令测试 23 项通过，txbot 的发生器、汇总、场景、玩家和会话共 8 个包普通及 race 通过。txe2e 离线 127 项及 19 个子测试通过，26 项系统用例仅收集。

当前 `txbench summarize` 离线重算 [P4](#p4-local) 四轮，客户端汇总 JSON 与原件逐项一致。对双 Gate 的一片副本分别注入冒用另一片身份、缩小下行分母、移动下行阶段和缺少退出码，四次均失败。每次保留计划 12,000 / 30,000，健康片完成 6,000 / 15,000，另一片对应数量计为未知。原件摘要未变。P4 缺少本批新增的逐端点实收和许可时在线数，不能追认新断言。新制品本机和 Linux 跨机链路均未实测。

<a id="p4-local"></a>
## P4 本机验收

2026-12-12，darwin/amd64。四轮复用同一 txbench，每轮 20 会话，区服 1001。见[外部模式制品](../manifests/p4-external-darwin-amd64.json)、[托管制品](../manifests/p4-managed-darwin-amd64.json)和[逐轮结果与摘要](../evidence/p4-local-darwin-amd64.json)。原始日志、直方图和快照留在本机 `runs/`。构建时工作区有未提交变更。

| 目标 | 分片 | Gate 会话 | 每会话每秒上/下行 | 窗口 | 完成上行 / 实收下行 | 响应 P99 | 从计划时刻算起的 P99 |
| --- | ---: | --- | --- | ---: | ---: | ---: | ---: |
| external 普通 debug 单进程 | 1 | 20 | 20/20 | 10 s | 4,000 / 4,000 | 17.167 ms | 18.367 ms |
| external 诊断 test 单进程，采样 | 1 | 20 | 20/20 | 15 s | 6,000 / 6,000 | 1.389 ms | 2.857 ms |
| managed 单 Gate | 1 | 20 | 20/20 | 10 s | 4,000 / 4,000 | 1.280 ms | 3.365 ms |
| managed 双 Gate | 2 | 10 + 10 | 20/50 | 30 s | 12,000 / 30,000 | 1.912 ms | 4.147 ms |

四轮供给率、已发上行完成率和预期下行完成率均为 100%，全部在正式窗口内完成。响应 P99 从客户端实际发起算到收到 Pong，最后一列计入发生器等待。两项都取自[客户端统计](../../txbot/internal/bench/traffic.go)，双分片合并直方图后计算。

- **external** 由独立启动方在命令行用 `--services login,gate,game` 启动单进程，使用隔离的配置副本和依赖。发生器只接收一个 Login 地址。发生器退出后原服务 PID、注册实例 ID 不变，Login 和 Gate 仍可连接，随后由启动方回收。服务端摘要及采样单列于 `externalOwner`，两轮 `serverEvidence` 均为 `not-collected`。
- **采样** 在诊断轮正式窗口内获取 CPU 与堆快照。pprof 解析出 6.14 秒内 1.07 秒 CPU 样本及 17,593.55 kB 的 `inuse_space` 估计值，两份均已导入 GoLand 火焰图。未使用 GoLand 直接启动或附加采样。两轮构建、环境与时长不同，不能据此计算采样开销。
- **managed** 单 Gate 的 SID 邮箱发布计数从 40 到 4,040。双 Gate 两片在 A/B 上分别接入 7/3 和 3/7 个会话，两端各从 50 到 15,050，合计增加 12,000 个 Pong 和 18,000 条 Notify。各分片提交最终 Ack 后保持在线，逐 Gate 核对会话数不变，积压条数、正文及记账字节、发布错误和回收数均为零，之后才允许关闭。
- **退出与限制** 9 个服务进程、5 个发生器正常退出，16 个临时容器均已移除。日志出现 Due 的 `./etc` 缺失、事件未登记及窗口结束后的重拨告警，未见未知结果或强杀。本次只验证本机链路和取证，未执行跨机部署或容量测试。
