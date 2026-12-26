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

本机由 clusterctl、跨机由 [worker](worker.py) 在启动托管进程时隔离宿主的 `TX_METRICS_*`、`OTEL_*`，保留本轮显式分配的指标地址。跨机由各宿主在回环地址采集。external 目标由进程持有者[按需启用观测](../../txgame/docs/design.md#observability)，编排不改目标环境。

```sh
python3 -m bench.run --target managed --bundle artifacts/bench \
  --topology topologies/dual-gate.json --shards 2 \
  --sessions 20 --duration 30s --down-rate 50
```

本机默认每片按 25 ms 间隔准备托管会话。正式开始前的准备时间默认按最大分片的登录间隔总和加 15 秒估算，可通过 `--prepare-seconds` 单独调整。准备期不足会中止本轮，窗口不顺延。托管拓扑使用一个 Login，要求总会话数能均分到各 Gate。每个 Gate 在基线及结束时必须保持各自的 SID 数。

<a id="observation"></a>
### 本机观测开销对照

仅本机 `managed` 显式指定 `--observation A|B|C` 时启用。先按 [M6 方案](../../tx/docs/observability-overhead-plan.md)确认制品、主机资源和负载。普通入口及跨机部署无需安装观测依赖。离线检查使用 `requirements-test.txt`，已含观测依赖。

```sh
python3 -m pip install -r requirements-observation.txt

# 获准执行后才运行。示例只启动 A 的一轮，替换组别及输出目录后逐轮执行。
python3 -m bench.run --target managed --bundle artifacts/bench --observation A \
  --sessions 100 --duration 120s --output runs/1A

# 已有九个完整目录时按运行顺序离线比较，不启动服务或发生器。
python3 -m bench.compare runs/1A runs/1B runs/1C runs/2B runs/2C runs/2A \
  runs/3C runs/3A runs/3B > comparison.json
```

```text
回环接收就绪 → 环境就绪 → 分片 Ready → Gate 基线 → 统一放行
    → 起点快照 → Start → 窗内抓取 → End → 终点快照
    → 结算与最终 Ack 核对 → 许可关闭 → 停服 → 停止接收 → 清点
```

- [本机编排](local.py)只在放行后用原轮询采集。A 关闭三项计时和 Trace，只取 Gate、Game 的起止指标与锁等待。B 开启发布计时、业务 Unary 和 Actor，Start 后 7.5 秒开始每 15 秒额外抓取指标。C 在 B 上追加 1% Trace。三组均启动同一个[接收端](trace_receiver.py)实现，仅 C 为服务配置回环导出。
- [观测报告](observation.py)在回收后写入 `observation.json`。请求时间以 Start 为零点，原件为 `<实例>.<阶段>.metrics` 和 `.mutex`。逐进程列出首尾值、增量及实际间隔，合计 CPU 微秒、分配字节、分配次数和锁等待微秒均除以实发上行数。接收线程与编排主线程 CPU 另列。核查原始启动参数和退出状态用 `environment/environment.json`。
- `evidence.json` 保留原有客户端与逐 Gate 判定。托管失败、错窗、缺样、计数回退、开关或导出证据不符时，观测报告为 `unavailable`，不输出成本，命令返回非零。保留全部原始目录。
- [比较器](compare.py)核对轮序、运行身份、原件摘要、主机、制品、拓扑、依赖镜像名、负载及 Go 运行参数。任一轮不合格时列出问题并返回非零，不输出配对结论。完整时报告三组配对差值和相对增幅，时延只取微秒差。按建议预算逐项标为 `within`、`review`、`investigate` 或 `unavailable`，比较成功只表示数据可用。主机供电、配额、镜像实际内容和其他同机负载仍需另行核对。

<a id="m6b-wiring"></a>
### M6-B 本机接线结果

2026-12-15 使用[同批制品清单](../manifests/m6b-wiring-darwin-amd64.json)与 [lobby](../topologies/lobby.json)，按 A、B、C 顺序各运行一次。上文单轮命令用 `--sessions 20 --duration 30s --down-rate 20 --shards 1`。本机保留 `artifacts/m6b-wiring-20261215-1701` 及 `runs/m6b-wiring-20261215-1701/{A,B,C}`，制品和原始运行目录按现有规则忽略。工作区含未提交修改，复用时核对制品摘要。

- darwin/amd64，Go 1.27.0，CGO 关闭。主机接交流电，8 核 16 线程、32 GiB 内存。固定 `GOMAXPROCS=16 GOGC=100 GOMEMLIMIT=off`。Docker Desktop 使用 16 个逻辑 CPU、约 7.75 GiB 内存。原有 7 个容器保持运行。窗内约第 14 秒用系统进程快照及一次 Docker 统计单列 Login、发生器和依赖资源，读数仅反映该时刻。
- [三轮证据](../evidence/m6b-wiring-darwin-amd64.json)均通过原有托管判定和独立观测检查。每轮窗内完成 12,000 次上行与 12,000 条下行，无结算补齐。C 组收到 123 条完整窗内 Ping 父子链。详见[窗口和分组数据](../../tx/docs/observability-overhead-plan.md#m6b-wiring)。
- 同包 `txbench summarize` 读取各轮 `run.json` 与 `client-0.observed.json`，三份输出均与原汇总逐字节一致。发生器日志有已知的 Due 初始化提示 `stat ./etc: no such file or directory`。分片均正常退出，核对本轮 12 个进程和 12 个临时容器均无残留。仅给三个目录时比较器拒绝输出正式配对结果。

<a id="m6b-formal"></a>
### M6-B 正式九轮

2026-12-15 使用[接线轮同批制品](../manifests/m6b-wiring-darwin-amd64.json)。核对安装依赖、脚本、实际程序、拓扑及四个依赖镜像的摘要。沿用上节主机、电源及 Go 参数。每轮独立装配，100 会话、单片、20/20，准备 18 秒，发流 120 秒。按 `1A 1B 1C 2B 2C 2A 3C 3A 3B` 串行运行，未补跑或混用接线轮。原始目录位于本机 `runs/m6b-formal-20261215-1710`。

- [正式证据](../evidence/m6b-formal-darwin-amd64.json)逐轮保留进程增量、采集偏移、接收统计、供给与完成分母、原件摘要及配对结果。每轮窗内完成 240,000 次上行和 240,000 条下行。100 个 SID 保持至许可关闭，邮箱积压、发布错误和水位回收均为零。A 无额外抓取，B、C 各轮每进程 8 次。窗内约第 59 秒单列一次同机进程与 Docker 资源快照。
- 原始目录中的 `comparison.json` 来自 `bench.compare`。同包离线重算的九份客户端汇总均与原件逐字节相同。另核对每轮首尾原始指标和锁等待、实际镜像、计时配置、Trace 关联及预算计算。发生器仍有上述 Due 配置提示。36 个本轮进程已退出，36 个临时容器已移除，原有 7 个运行容器保持不变。
- [预算判定及分进程说明](../../tx/docs/observability-overhead-plan.md#m6b-formal)与验收状态单列。指标组分配在预算内，Trace 组分配优先调查。CPU 和实发响应 P99 受基线波动影响，暂不下达标结论。

<a id="m6f-formal"></a>
### M6-F 前置抽样正式九轮复验

2026-12-15 按 [M6-B 正式九轮](#m6b-formal)的负载、顺序与主机设置执行。全组共用[新制品](../manifests/m6f-formal-darwin-amd64.json)。与 M6-B 相比，发生器二进制、clusterctl 包内文件、运行脚本、拓扑和四个依赖镜像一致。服务端归档中仅 `program/server`、`program/package.json` 有变化。工作区含未提交修改，复核时以摘要为准。本机制品在 `artifacts/m6f-formal-20261215-2127`，原始记录在 `runs/m6f-formal-20261215-2127`。

- [九轮证据](../evidence/m6f-formal-darwin-amd64.json)保留实际顺序、分母、进程增量、窗口采集、Trace 配对及原件摘要。未追加或替换轮次。逐轮用同包 `txbench summarize` 复算，九份输出与原件逐字节一致。首尾指标和锁等待从原始响应重读，分组、身份与预算另行复核。发生器仍有上述 Due 初始化提示，九轮均正常退出。
- 每轮保持 100 个 SID 至关闭许可，窗内完成上下行各 240,000，邮箱无积压、发布错误或水位回收。36 个进程退出，36 个临时容器移除，原有 7 个运行容器保持不变。
- [分项判定](../../tx/docs/observability-overhead-plan.md#m6f)中，B、C 的单位分配字节均在建议预算内。单位 CPU 和实发响应 P99 的基线均不稳定。

<a id="m6g"></a>
### M6-G 离线稳定性复核

[诊断数据](../evidence/m6g-stability-darwin-amd64.json)只读复用 [M6-B](#m6b-formal) 和 [M6-F](#m6f-formal) 各九轮。按批次、组别拆分，按 RunID 对照原件。两批分别重放 [bench.compare](compare.py)，配对与原判定不变。核对 198 份原件摘要、336 份采集响应。本次没有启动服务或发流。

- 按[发生器的直方图顺序](../../txbot/internal/bench/report/latency.go)读取每轮 `summary.json` 的 `Latency.histograms`，用原依赖 `hdrhistogram-go v1.1.2` 的 `Import`、`ValueAtQuantile` 读取 50、95、99、99.9 分位。72 个直方图各有 240,000 个样本，计数、P99 与最大值逐项回核。
- B、C 用 [snapshot](observation.py) 重读每进程 8 份周期指标，将相邻快照按顺序配对。Gate 用发布数增量、Game 用 Ping 计时数增量归一各自的 CPU，再相加。共 84 个内部区间，首尾不满 15 秒的区间只参与整轮核算。A 没有周期抓取，仅用进程累计 CPU 辅助估算前后段用核。
- [计时边界、同机干扰与隔离方案](../../tx/docs/observability-overhead-plan.md#m6g)另列。诊断结果不替代托管验收、原分组比较或新的独立测量。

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
3. 托管模式在放行前取基线，结算时分片提交最终 Ack 并保持在线。每次逐 Gate 抓取均先验证[邮箱和预算来源](../README.md#双-gate-会话验收)，使用已开启实例预算、关闭预算会撤销预算来源的诊断 test 包。核对各 Gate 的 SID 目录规模维持预期、最终 Ack 后回放计费归零，发布错误及回收为零，各自发布增量与该端点实收相等。核对后才发关闭许可，随后校对在线数和每片汇总。该证据仅覆盖实际探针及 SID 邮箱路径。

   负载期间按实际供给、连接规模和业务组合对照回放计费、GC 后存活堆、goroutine 及延迟长尾。停流后观察积压消化，重复连接和退出后比较资源基线。趋势用于研判，不能代替上述结算。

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
