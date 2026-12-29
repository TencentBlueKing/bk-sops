# 任务结束后的工时 Trace

## 哪些任务会上报

开启后，根任务完成或撤销时由现有归档任务投递一次导出任务。覆盖一次性任务、API 和 MCP 创建的任务、Web 和网关创建的计划任务。手动创建的模板任务仅在 MCP 启动，或由网关认证应用识别到 Agent 且有执行人时纳入。普通 API 启动不纳入，仅有 CLI 标识或 traceparent 不足以证明 Agent 身份。排除周期任务以及轻应用、移动端模板任务。创建未启动、预约后取消、创建或启动失败且未进入执行终态的任务没有执行工时。失败等待重试期间不结算。

任务只上报一个 `async_task.execution`（SERVER），每次有起止时间的节点执行上报一个 `async_task.node.execution`（INTERNAL）。内嵌子流程以容器节点为父，独立子任务通过父节点 ID 和版本挂接，子任务不单独结算。已有的插件诊断 Span 保持原样。统计时限定上述两个名称，不累计诊断 Span。

## 部署与配置

本次无新增表或数据库迁移，APM 不新增 Redis 缓存。Admin 新建历史统计迁移记录时默认不勾选迁移开关，已有开关和进度保持不变。直接通过 ORM 创建记录仍沿用原模型默认值（开启）。曾部署本 PR 早期版本的测试环境需单独核对迁移历史，本次不会自动清除旧表或数据。

### 统计切换与发布顺序

引擎的旧统计应用只保留模型、迁移与后台入口。新版不再注册流程模板保存、实例创建、完成和撤销的旧采集信号，过期清理也跳过旧节点执行表。保留四张历史表和原有迁移开关。此改动独立于 APM 开关，关闭 APM 后仍需运行 `stats-worker`。

| 队列 | 消费任务 |
| --- | --- |
| `analysis_statistics` | 任务保存、模板保存、完成或撤销归档、模板变量回填、历史迁移调度 |
| `task_execution_trace` | 任务及节点工时导出 |

1. 确认历史数据依赖和迁移进度。每 10 分钟仅检查一次 `MigrateLog(pk=1)` 的开关。记录缺失或关闭时不创建记录、不查历史表。管理员需要迁移时显式开启该记录，已有迁移按原游标继续，空表直接完成，全部完成后自动关闭。
2. **先保留旧消费者。** 在替换原 `stats-worker` 前保留一个旧版本副本。若平台无法保留旧副本，先用旧镜像、同一 Broker 和旧环境启动临时排空进程，并确认它已订阅旧队列。新版不注册旧任务，不能直接让新版消费旧消息。
   ```bash
   celery -A blueapps.core.celery worker -P threads -Q pipeline_statistics_priority -n stats_drain@%h -c 6 --prefetch-multiplier=1 -l info
   ```
3. 更新 pipeline 模块的 `stats-worker`，确认 `analysis_statistics` 和 `task_execution_trace` 都有消费者后，更新执行 Worker、Web、API 和 Beat。PaaS 使用 2 个 4C2G 副本，Supervisor 沿用原统计进程。每进程 6 线程，预取倍数 1。已投到 `default` 的在途统计消息仍由原队列处理。
4. 保留旧队列监控。全部旧生产端退出，确认 `pipeline_statistics_priority` 无新增投递且 ready、unacked 均为 0，再停旧消费者。若仍有积压保留该进程排查，禁止清空队列。验证保存、完成和撤销只更新新表，再按需统一开启 APM。回滚时先关 APM，先恢复旧消费者再回退生产端，保留新版消费者直到新队列排空。

创建、更新和归档按任务写入同一条汇总。归档找不到汇总时补建，迟到的非终态消息保留结束时间。节点明细在同一事务内替换，失败回滚。APM 不改变既有执行数据清理周期。

每进程最多同时执行 2 个工时导出。两个名额都被占用或接收端熔断时，队列消息直接丢弃并记录日志，释放线程给其他统计任务。

| 环境变量 | 用法 |
| --- | --- |
| `BKAPP_TASK_EXECUTION_TRACE_ENABLED` | 默认关闭，设为 `1` 启用。与原有诊断开关独立。 |
| `BKAPP_TASK_TRACE_ENDPOINT` | 可选的专用 OTLP gRPC 接收地址。设置后需同时配置专用 `BKAPP_TASK_TRACE_TOKEN` 和 `BKAPP_TASK_TRACE_DATA_ID`，凭证由部署环境注入。留空时使用 Blueapps 默认 OTLP 配置。 |
| `BKAPP_TASK_TRACE_AGENT_APPS` | 逗号分隔的应用映射，例如 `v_mcp_example=ai-example`。仅在认证应用可唯一标识 Agent 时配置。多个 Agent 共用的虚拟应用不能填写固定映射。 |
| `BKAPP_TASK_TRACE_AGENT_PLUGINS` | 逗号分隔的智能体插件编码，含第三方插件真实编码。不推断通用 HTTP 请求的目标。 |
| `BKAPP_TASK_TRACE_AGENT_PLUGIN_PREFIXES` | 仅匹配第三方插件真实编码的前缀，默认 `aidev-`，多个前缀以逗号分隔。如果本环境还有其他插件共用这个前缀，请设为空并用上一项精确配置。 |
| `MANUAL_WAITING_COMPONENT_CODES` | 复用有效时长接口的人工等待配置，先读系统环境变量表，再读同名进程环境变量。逗号分隔，配置第三方插件时用真实插件编码。内置审批、暂停、计时和子流程仍保留专门分类。 |

手动创建的模板任务在取得启动权后、下发引擎前，将本次新建的 TreeInfo 主键记入内部上下文。启动失败时撤回本次记录，并保留并发修改的业务字段。归档和导出均核对当前执行的 TreeInfo，标识缺失或不匹配时跳过，避免普通 API 重试被归给之前失败的 Agent。滚动升级时，旧 Worker 启动的手动模板任务可能因此少报。

网关优先使用合法的 W3C `traceparent`，缺失时尝试使用当前请求 Span，均不可用时按执行实例生成稳定 Trace ID。一键创建并启动和分步启动均使用 Celery 消息头传递启动者，兼容协议 2 异步消费与直接调用，只有启动成功的请求可以更新归属。API 或 MCP 创建的任务由 Web 成功启动时，记录 `async_task.start_source=web`，保留创建时的应用、已识别的 Agent 及上游链路。实际执行人取自任务实例，省略启动应用字段。若创建上下文缺失，任务的 `create_info` 仅用于回填网关应用编码，不据此推断 Agent。

网关创建任务时将可信调用上下文随原有 INSERT 写入 `TaskFlowInstance.extra_info._apm_context`，保留原有全局变量键名等字段。启动成功后按主键和原字段值更新，遇到并发修改或写入失败时放弃本次更新。短任务若在启动结果写回前归档，导出在收集节点后重新读取一次。仍未确认（含重读前任务已被归档删除）时保留创建方，省略 Agent、启动应用及上游链路，标记 `async_task.context_complete=false`。不向流程变量、任务详情、克隆任务和历史归档复制内部字段。

Web 和网关预约在已有的一次性定时消息 kwargs 中携带来源，预约业务参数和导出模板保持原样。实际触发时随新任务一并写入上下文和最终计划时间。旧预约缺少来源时填 `unknown`。旧任务只在预约 ID、项目和任务 ID 一致时回查计划时间。网关请求、响应和权限保持原样。

网关按认证应用识别 Agent，不接受客户端自行声明身份。对于 MCP、共享应用 `bkaidev`、`bk-aidev` 和已识别的 Agent，汇总中的 `async_task.agent_identified` 表示是否同时具备智能体编码和执行人。身份不明确或缺失有效上游时，设置 `async_task.context_complete=false`，已有节点明细仍会导出。若新启动者是不同的 Agent 且没有携带 traceparent，保留原调用树，但不把创建者的上游 ID 标为启动者的可信上游。部署前核对网关认证应用、插件真实编码和单次调用实际传入的 traceparent。

单租户版本使用固定的 `async_task.tenant_id=default`。

## 统计约定

- 按 `app_code`、`async_task.tenant_id`、`async_task.execution_id` 关联原始明细，按 `node.execution_id` 去重。跨天的上游调用可能已离开 APM 预聚合窗口，不依赖 Trace 列表的汇总。
- 任务和节点保留真实时间。计划与实际启动时间为毫秒时间戳。耗时字段以后缀 `_ms` 表示毫秒。任务 `async_task.effective_duration_ms` 保留有效工时的毫秒值，`execute_time` 兼容整秒向下取整，仅成功任务计入。撤销为 ERROR，工时为零。
- 取有效节点与任务时间范围的交集，再合并重叠区间。排除跳过记录以及 `approval`、`manual`、`timer`、`agent`、`subprocess`、`control`。保留失败尝试的实际执行时间，排除两次执行间空档。未专门分类的插件默认按自动化执行计算。与旧的有效时长接口独立，统计侧可以按插件和分类重算。
- 历史表无独立状态时，按下一次执行是否同轮推断重试前失败或重入前完成。无法判断时标记 UNKNOWN。节点执行人代理、单个插件内部的等待分段无法仅凭归档表还原。不导出节点输入输出、脚本、回调正文和错误详情。
- `async_task.data_completeness` 区分三种情况。`complete` 表示未发现缺口，`incomplete` 表示有明确缺失，例如成功调用独立子流程却没有对应子任务、仅剩执行历史而缺少当前状态，或循环与重试次数表明执行记录有缺口。`unknown` 表示无法确认，例如部分节点没有状态，可能是未执行的分支，也可能是记录已清理。只有 `complete` 对应 `async_task.data_complete=true`。
- V1 按节点累计重试数和实际执行轮次核对记录，V2 按每轮的重试序号核对记录。跳过标记不能代替跳过前的失败执行。相同任务、相同节点的多处缺口只计一次。独立子任务回调指向的父节点缺失时，按父任务和父节点 ID 去重。部分记录丢失且没有计数或状态证据时，无法仅凭剩余记录判断缺口。
- `async_task.unknown_node_count` 统计无法确定是否执行的节点定义数，不作为已丢失的数量。`async_task.missing_child_count` 和 `async_task.missing_node_count` 反映可识别的缺口。保留可用明细，工时只覆盖已知区间，严格核算还需同时满足 `data_completeness=complete` 和 `branch_inferred=false`。需在清理根任务执行快照之前导出。
- 节点 ID 每 500 个分批查历史，内嵌子流程按时间二分定位父节点，独立子流程按回调版本关联。单租户旧版 SDK 每批导出至多 64 条 Span，汇总在最后一批。组装内存仍随执行记录总数增长。

- `async_task.unknown_reason` 只在非完整的汇总 Span 上给出一个主因。按优先级依次为缺失独立子任务 `missing_child`、节点执行历史或父节点缺口 `missing_execution`（这两类属于 `incomplete`）、启动来源未确认 `start_unconfirmed`、预约来源或计划时间缺失 `clocked_context_missing`、Agent 身份或执行人不明 `agent_unidentified`、缺少可信上游 `upstream_missing`、节点路径无法确认 `node_path_unconfirmed`。同时存在多个原因时，结合各缺口计数及上下文标记排查。任务是否成功仍看 `async_task.status`。
- `async_task.unvisited_node_count` 记录根据执行状态和流程拓扑推断未经过的节点，包括未进入的子流程。单次成功的互斥网关可通过独占入口识别已走分支。若同时观察到一个独占入口和一个共享出口，需沿单一路径验证每个节点单次成功、时间有序，且共享出口的其余入边均有解释。直接到达多入边节点或结束事件时，要求其他入边均来自未走区域，且时间顺序一致。旁路如可提前结束，还需核实结束事件及其入边。
- 仅汇总 Span 携带 `async_task.branch_inferred`。若根任务、内嵌子流程或独立子任务中有任何互斥分支仅靠共享出口或结束事件推断为直达，该值为 `true`。整条旁路的状态和历史被清理后也可能呈现相同结果，因此保留 `complete` 用于观测，严格核算排除此类工时。`false` 仅表示没有采用这种推断，仍需检查完整性。
- 条件并行可以命中多个分支。仅当 V2 条件并行存在缺少记录的入口时，统计进程才按根流程 ID 分批查询（每批最多 500 个根流程）。按汇聚点和当前位置统计进程数，核对已结束的子进程数、已执行的独占入口数和汇聚状态。直达汇聚的分支需要子进程当前位置和终点相同。若子进程位置落在拟排除的分支或其中的子流程内，即使数量吻合也保留路径不确定。证据不足、循环重试、跳过、汇聚后缺口仍保守处理。不新增执行链路读写，不为未执行节点生成 Span。

## 跨天核算及去重

- 原始明细和汇总都带任务完成时间 `async_task.finish_time_ms`。按完成日分桶，扫描范围覆盖任务真实起止日期以及排队和上报延迟。不能只查完成日的节点开始时间。原始 Span 已超出保留期时无法仅从汇总恢复明细。
- 汇总将有效上游请求的 Trace ID 和父 Span ID 另存为 `async_task.upstream_trace_id`、`async_task.upstream_span_id`。按这两个字段回查上游调用。核算不要求 Agent 父 Span 仍在同一预聚合窗口。
- [对账 SQL](task-execution-trace.sql) 以展开后的原始明细视图 `task_spans` 为输入。列名去除 `async_task.` 前缀，`name` 取 Span 名称，`status` 改名为 `task_status`，`agent.info.code`、`agent.session.executor`、`node.execution_id` 分别映射为 `agent_code`、`executor`、`node_execution_id`，缺失值用 NULL。消费端按实际存储字段建立映射，新增布尔列 `branch_inferred`，旧记录映射为 NULL，保留完整性结果但不计入严格工时。
- 每个租户、应用、执行实例只保留一行。相同汇总与重复节点不重复计入，缺汇总、明细数不符、汇总有冲突时分别返回 pending、partial、conflict。仅成功、完整、有明确 Agent 和上游且 `branch_inferred=false` 的记录返回 `agent_duration_ms`。补齐后按同一唯一键更新，避免追加累计。部署时应单独监控上述异常状态及 unknown 占比。
- 这套查询需要原始 Span 已入库。实际 APM 采集、保留期、跨天查询及统计任务需在目标环境验收，标准运维不会改动 APM 预聚合。

## 上报失败时的行为

- 完成和撤销信号只投递原有归档任务。归档 Worker 判断范围并投递独立的导出消息，发布失败仍继续统计。导出只读已有数据，无定时扫描、失败补发、进度记录或清理延期。
- 节点收集预算 300 秒，检查点不会打断正在执行的单条 SQL。组装和发送预算另计 45 秒，单次 gRPC 最多等待 5 秒。部分拒收或失败会停止发送后续批次。进程内连续 3 次接收失败后熔断 60 秒。
- 消息丢失、过载、进程中断、任务数据已清理等情况都可能漏报。接收端可能仅收到部分节点，重复归档也可能重复上报。下游按稳定执行 ID 去重，按明细和汇总核对完整性，不能用 APM 代替任务台账。
- 观察 Celery 的 `analysis_statistics` 和 `task_execution_trace` 队列、导出失败数和 `Dropped task trace` 日志。对照符合上报条件的任务数与已收到的汇总数，按任务规模检查漏报比例。

## 验收

1. 用网关创建后再启动含并行脚本、审批、循环重试和子流程的任务。按 Trace ID 检查父子关系、插件版本、执行次数及审批过滤后的时间并集。
2. 预约跨天执行并修改预约时间。核对实际调度延迟，确保预约等待不计入。验证周期任务无上报，撤销任务无成功工时。
3. 在测试环境模拟接收端部分拒收、超时和导出名额占满，确认任务回调和原有统计仍可完成，后续无补发。重复投递归档消息时核对下游按执行 ID 去重。
4. 关闭开关并重启相关进程，确认不再采集和投递。重新开启后不追补历史任务。

## 可重复的并发压测

仅在隔离的 Django 测试配置下运行。SQLite 的 NAME 和 TEST.NAME 必须是两个不同的临时文件路径，分别指向空库和可销毁的测试库。设置连接 timeout 为 30 秒，使用内存缓存及内存 Broker，禁用外部 IAM 写入。每个线程独立连接。

```bash
TRACE_BENCH_WORKERS=4 TRACE_BENCH_NODES=2000 python manage.py test gcloud.tests.analysis_statistics.benchmark_execution_trace
```

本地 Python 3.6、纯 Python Protobuf 环境中，4 个任务各 2,000 个节点在每批 64 条时全部上报。先前每批 256 条时，相同规模出现单次 gRPC 超时，4 个任务各 50,000 个节点超过 45 秒发送预算。缩小批次后尚未验证 50,000 节点规模，不能保证大任务完整上报。

压测创建独立 V2 根任务，每个节点并行执行 15 秒，直接并发调用导出任务，并通过本机随机端口的 OTLP gRPC 接收器核对明细数、汇总数和有效工时。同步压测调用会等待进程内导出名额，计时不含夹具准备和 Celery 排队。RSS 峰值包括 Django、夹具及接收器。生产环境还需要验证 MySQL、实际快照大小、循环重试、网络和下游写入能力。观察队列积压和内存后再调整统计 Worker 并发。
