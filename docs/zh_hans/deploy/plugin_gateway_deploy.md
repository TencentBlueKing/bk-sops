# 插件网关部署指南

本文说明插件网关上线后，如何完成代码发布、数据库迁移、来源配置初始化，以及 API 网关侧的资源同步。

## 1. 能力概览

当前插件网关由以下代码共同承载：

- Django app：`gcloud.plugin_gateway`
- APIGW 视图：`gcloud.apigw.views.plugin_gateway`
- APIGW 路径前缀：`/apigw/plugin-gateway/`

当前版本提供的能力包括：

- 内置插件与第三方插件的分类、列表、详情查询
- 插件执行登记
- 同步完成、轮询、回调三种执行模式
- 执行状态查询与详情查询，状态覆盖 `CREATED/RUNNING/WAITING_CALLBACK/SUCCEEDED/FAILED/CANCELLED`
- 取消执行
- 执行结果回调桥接
- 来源级白名单、黑名单、默认项目、空间项目映射与超时配置

当前版本的运行边界也需要明确：

- 插件执行采用组件运行壳，不创建标准运维引擎 `PipelineModel` 实例
- `context.operator` 会进入组件运行上下文，底层系统继续按真实操作人鉴权
- `context.scope_type/scope_value` 在标准运维侧解析为项目；解析失败时 run 会明确失败
- 运行壳上下文不完备的组件应配置到来源 `do_not_open_list`

## 2. 发布步骤

### 2.1 发布代码

将包含 `gcloud.plugin_gateway` 和 `gcloud.apigw.views.plugin_gateway` 变更的版本发布到部署环境。

### 2.2 开启功能开关

插件网关由 `BKAPP_PLUGIN_GATEWAY_ENABLE` 控制，**默认关闭**，取值为 `1/true/yes/on` 时开启。

关闭时的行为：

- 不注册 `sweep_expired_plugin_gateway_runs` 周期任务，beat 不会向 `open_plugin_polling` 投递消息
- 创建执行接口返回 `error_type=gateway_disabled`，不会写入 run 记录，也不会向 `open_plugin_dispatch` 投递消息
- 网关内部回调接口与 `node_callback` 的插件网关分支不会向 `open_plugin_callback` 投递消息

因此未部署 `open_plugin_*` worker 的环境不会出现队列堆积。开启开关前，请先确认 2.5 中的三条队列已经有 worker 消费。

beat 使用 `django_celery_beat` 的 `DatabaseScheduler`，周期任务配置会落到 `PeriodicTask` 表且不会随配置移除自动清理。迁移 `plugin_gateway.0005` 会删除残留的 `sweep_expired_plugin_gateway_runs` 记录，开关开启时 beat 启动会重新登记，无需手工处理。

### 2.3 安装依赖

如部署流程会重建 Python 运行环境，请按常规方式安装依赖：

```bash
pip install -r requirements.txt
```

### 2.4 执行数据库迁移

插件网关新增了以下模型：

- `PluginGatewaySourceConfig`
- `PluginGatewayRun`

部署后必须执行迁移：

```bash
python manage.py migrate
```

如需只迁移该 app，可执行（迁移与开关无关，关闭状态下也可以先建表）：

```bash
python manage.py migrate plugin_gateway
```

### 2.5 重启服务

部署后应至少重启：

- Web 进程
- Celery Worker：至少包含 `open_plugin_dispatch`、`open_plugin_polling`、`open_plugin_callback` 三条队列
- Beat / Periodic Task 进程：用于周期性扫描超时 run

如环境按队列拆分 worker，可以参考：

```bash
python manage.py celery worker -l info -Q open_plugin_dispatch
python manage.py celery worker -l info -Q open_plugin_polling
python manage.py celery worker -l info -Q open_plugin_callback
```

`sweep_expired_plugin_gateway_runs` 默认关闭。使用开放插件的环境需在所有连接该环境数据库和 RabbitMQ 的
Beat 进程中显式设置 `BKAPP_ENABLE_PLUGIN_GATEWAY_SWEEP=1`，同时保持 `BKAPP_PLUGIN_GATEWAY_ENABLE=1`，
重启后由 Beat 每 60 秒触发超时扫描。关闭插件网关总开关也会停用该调度，并同步已有记录。

未使用开放插件、未部署对应消费者的环境，在所有连接该环境数据库和 RabbitMQ 的 Beat 进程中设置
`BKAPP_ENABLE_PLUGIN_GATEWAY_SWEEP=0`，并重启 Beat，停止投递超时扫描任务。未配置时默认值为 `0`。

当前使用 `django_celery_beat.schedulers.DatabaseScheduler`，Beat 启动时会将该开关同步到
`PeriodicTask` 中名为 `sweep_expired_plugin_gateway_runs` 的记录，已有记录也会被停用，无需删除记录或执行迁移。
重启后应确认该记录的 `enabled=False`，且不再新增此类扫描消息；其他周期任务继续运行。

该开关只控制超时扫描，不关闭插件执行、业务轮询或回调，也不清理已入队消息。
使用开放插件的环境需要保留扫描，特别是等待回调的执行依赖它进行超时兜底。
恢复使用时，将所有相关 Beat 进程的开关设为 `1` 并重启，原记录会重新启用。

## 3. 初始化来源配置

### 存量来源升级

启用了开放插件网关的环境，先按来源核实实际调用方的应用编码。完成数据库迁移后，在恢复流量前执行以下命令。将 `bkflow` 和 `bkflow-app` 换成实际来源和应用编码。多个调用方在同一条命令里重复传 `--app-code`。

```bash
# 查看已启用但未绑定调用方的来源
python manage.py bind_plugin_gateway_apps
# 预览
python manage.py bind_plugin_gateway_apps --source bkflow --app-code bkflow-app
# 核对后写入
python manage.py bind_plugin_gateway_apps --source bkflow --app-code bkflow-app --apply
```

命令只初始化空名单，重复执行相同配置会跳过，已有其他授权时拒绝覆盖。历史调用不会自动转为授权。验证允许的应用可以查询插件详情和创建执行记录，其他应用会被拒绝。以下初始化示例仅用于新增来源，请勿用示例值覆盖存量配置。

当前版本没有独立的来源配置页面，`PluginGatewaySourceConfig` 需要通过 Django shell、初始化脚本或数据迁移录入。

推荐在 Django shell 中初始化：

```bash
python manage.py shell
```

```python
from gcloud.plugin_gateway.models import PluginGatewaySourceConfig

PluginGatewaySourceConfig.objects.update_or_create(
    source_key="bkflow",
    defaults={
        "display_name": "BKFlow",
        "default_project_id": 2001,
        "callback_domain_allow_list": ["bkflow.example.com"],
        "allowed_app_codes": ["bkflow-app"],
        "scope_project_map": {
            "bkflow_space:space-1": 2001,
        },
        "do_not_open_list": ["builtin__unsafe_component"],
        "execution_timeout_seconds": 7200,
        "is_enabled": True,
    },
)
```

字段说明：

| 字段 | 说明 |
|------|------|
| `source_key` | 消费方调用时使用的来源标识 |
| `display_name` | 来源展示名 |
| `allowed_app_codes` | 允许调用的应用编码列表，与来源标识分别配置。默认空列表拒绝调用 |
| `default_project_id` | 未传 `project_id` 时的默认回填值 |
| `callback_domain_allow_list` | 允许回调的域名白名单 |
| `scope_project_map` | 当 `context.scope_type/scope_value` 无法按业务自动解析时的项目映射，键格式为 `<scope_type>:<scope_value>` |
| `do_not_open_list` | 来源级黑名单；命中后列表、详情、执行都会拦截 |
| `execution_timeout_seconds` | 单次执行的超时时间，超时后由周期任务置为失败 |
| `is_enabled` | 来源总开关 |

配置约束：

- `callback_domain_allow_list` 为空时，所有回调地址都会被拒绝
- 来源默认允许调用目录中的全部插件，无需逐插件配置
- 不能通过运行壳安全执行的插件应加入 `do_not_open_list`
- `callback_domain_allow_list` 只应配置受信任平台域名
- 内置插件 ID 采用 `builtin__<component_code>`，第三方插件兼容裸 `code`

### 3.1 业务 Scope 类型

插件网关会将以下环境变量配置的 `scope_type` 按 CMDB 业务 ID 自动解析为标准运维项目：

```text
BKAPP_PLUGIN_GATEWAY_BIZ_SCOPE_TYPES=biz,cmdb_biz,bkcc
```

默认值为 `biz,cmdb_biz,bkcc`。配置值使用英文逗号分隔，会替换默认列表；未包含的 `scope_type` 继续使用来源配置中的 `scope_project_map` 和 `default_project_id` 兜底。

### 3.2 原生表单凭证 CORS

原生动态表单跨域访问默认关闭。仅在 Stage 已确认 BKFlow Origin 和登记接口后，显式配置：

```text
BKAPP_PLUGIN_GATEWAY_FORM_CORS_ALLOW=true
BKAPP_PLUGIN_GATEWAY_FORM_CORS_WHITELIST=https://plugin-form.example.com
```

`BKAPP_PLUGIN_GATEWAY_FORM_CORS_WHITELIST` 中每个 Origin 必须包含 scheme，且不能带路径；不得配置 `*`。开关只为白名单 Origin 与已登记的表单辅助接口启用凭证 CORS，不会为其他 `/pipeline/` 路径或未登记的插件 data API 放行跨域请求。

发布后先验证 Cookie、CSRF、CSP 和标准运维识别到的真实用户名，再测试动态表单。认证任一项失败即暂停发布，不启用匿名降级。

## 4. API 网关资源与文档同步

插件网关接口已统一收敛到 APIGW 体系下，相关产物位于：

- 资源定义：`gcloud/apigw/management/commands/data/api-resources.yml`
- 网关定义：`gcloud/apigw/management/commands/data/api-definition.yml`
- 资源文档归档：`gcloud/apigw/docs/apigw-docs.tgz`

当前需要同步的资源如下：

| 方法 | 资源路径 | 说明 |
|------|----------|------|
| `GET` | `/apigw/plugin-gateway/categories/` | 查询分类 |
| `GET` | `/apigw/plugin-gateway/plugins/` | 查询插件列表 |
| `GET` | `/apigw/plugin-gateway/plugins/{plugin_id}/` | 查询插件详情 |
| `POST` | `/apigw/plugin-gateway/runs/` | 创建执行记录 |
| `GET` | `/apigw/plugin-gateway/runs/status/` | 轮询执行状态 |
| `GET` | `/apigw/plugin-gateway/runs/{run_id}/` | 查询执行详情 |
| `POST` | `/apigw/plugin-gateway/runs/{run_id}/internal-callback/` | 插件网关内部回调 |
| `POST` | `/apigw/plugin-gateway/runs/{run_id}/cancel/` | 取消执行 |

同步建议：

1. 更新 `api-resources.yml`
2. 同步更新 `docs/{zh_hans,en}/apidoc/*.md`
3. 重新打包 `gcloud/apigw/docs/apigw-docs.tgz`
4. 再执行现有的 APIGW 同步命令

## 5. 部署后检查

### 5.1 检查来源配置

```bash
python manage.py shell -c "
from gcloud.plugin_gateway.models import PluginGatewaySourceConfig
print(list(PluginGatewaySourceConfig.objects.values('source_key', 'is_enabled')))
"
```

### 5.2 检查目录接口

```bash
curl -X GET 'https://{gateway-host}/apigw/plugin-gateway/plugins/' \
  -H 'X-Bkapi-Authorization: ...'
```

### 5.3 检查执行登记

```bash
curl -X POST 'https://{gateway-host}/apigw/plugin-gateway/runs/' \
  -H 'Content-Type: application/json' \
  -H 'X-Bkapi-Authorization: ...' \
  -d '{
    "source_key": "bkflow",
    "plugin_id": "builtin__job_execute_task",
    "plugin_version": "legacy",
    "client_request_id": "demo_task_1_node_1_attempt_1",
    "callback_url": "https://bkflow.example.com/api/callback",
    "callback_token": "callback-token",
    "inputs": {
      "target_ip": "127.0.0.1"
    },
    "context": {
      "scope_type": "biz",
      "scope_value": "2",
      "operator": "bkflow-user",
      "space_id": "bkflow-space-1",
      "task_id": "demo_task_1",
      "node_id": "node_1"
    }
  }'
```

若成功，记录会先进入 `CREATED`，随后由 `open_plugin_dispatch` worker 推进到终态或异步等待态。

### 5.4 检查回调链路

当前版本包含两类回调链路：

- 回调型组件写回标准运维内部回调入口：`/apigw/plugin-gateway/runs/{run_id}/internal-callback/`
- 插件网关在 run 到达终态后回调消费方 `callback_url`

对消费方的终态回调会在单次回调内做有限重试：

- 最多重试 3 次
- 失败后记录日志并返回 `False`
- `callback_token` 会加密存储，回调时解密后写入 `X-Callback-Token`

建议在日志平台中关注包含 `[plugin_gateway] callback request failed` 的错误日志。

## 6. 当前版本的运维边界

上线后需要和接入方明确以下事实：

- 目录发现已覆盖内置插件和第三方插件
- 执行登记、同步完成、轮询、回调、详情、取消和终态回调已经可用
- BKFlow 只透传 `context`，项目解析在标准运维侧完成
- 插件执行不创建引擎实例，强依赖引擎节点态或全局变量解密的组件需要进入 `do_not_open_list`
- 第三方插件已从直连插件服务切到运行壳路径，上线前需要按接入来源做同步等价性回归
