# Plugin Gateway Deployment Guide

This document explains how to deploy the plugin gateway, initialize source configuration, and sync API gateway resources after the feature is released.

## 1. Overview

The current implementation is split into:

- Django app: `gcloud.plugin_gateway`
- APIGW views: `gcloud.apigw.views.plugin_gateway`
- API prefix: `/apigw/plugin-gateway/`

The current version provides:

- built-in and third-party plugin category, list, and detail APIs
- execution registration
- synchronous completion, polling, and callback execution modes
- status and detail query APIs with `CREATED/RUNNING/WAITING_CALLBACK/SUCCEEDED/FAILED/CANCELLED`
- cancellation
- callback bridge
- source-level allow-list, block-list, default project, scope-to-project mapping, and timeout configuration

Current runtime boundary:

- plugin execution uses the component runtime shell and does not create a bk-sops engine `PipelineModel`
- `context.operator` is written into the plugin runtime context, so downstream systems keep real-user permission checks
- `context.scope_type/scope_value` is resolved to a bk-sops project inside bk-sops; unresolved context fails the run explicitly
- components that require unavailable engine node context should be configured in source-level `do_not_open_list`

## 2. Release Steps

### 2.1 Publish Code

Deploy the version that contains `gcloud.plugin_gateway` and `gcloud.apigw.views.plugin_gateway`.

### 2.2 Turn On the Feature Switch

The gateway is controlled by `BKAPP_PLUGIN_GATEWAY_ENABLE` and is **disabled by default**. It is enabled when the value is one of `1/true/yes/on`.

While disabled:

- `sweep_expired_plugin_gateway_runs` is not registered, so beat never publishes to `open_plugin_polling`
- the run creation endpoint returns `error_type=gateway_disabled` without persisting a run or publishing to `open_plugin_dispatch`
- the internal callback endpoint and the plugin gateway branch of `node_callback` never publish to `open_plugin_callback`

Deployments without `open_plugin_*` workers therefore accumulate no messages. Make sure the three queues in 2.5 have consumers before turning the switch on.

Beat runs on the `django_celery_beat` `DatabaseScheduler`, which persists schedule entries into `PeriodicTask` and does not prune them when they disappear from settings. Migration `plugin_gateway.0005` deletes a leftover `sweep_expired_plugin_gateway_runs` row; beat re-registers it on startup once the switch is on, so no manual cleanup is needed.

### 2.3 Install Dependencies

If your deployment rebuilds the Python environment, install dependencies as usual:

```bash
pip install -r requirements.txt
```

### 2.4 Run Migrations

The gateway adds two models:

- `PluginGatewaySourceConfig`
- `PluginGatewayRun`

Run:

```bash
python manage.py migrate
```

Or only for this app:

```bash
python manage.py migrate plugin_gateway
```

### 2.5 Restart Services

Restart at least:

- web processes
- Celery workers for `open_plugin_dispatch`, `open_plugin_polling`, and `open_plugin_callback`
- beat / periodic task processes for timeout sweeping

If workers are split by queue, use commands similar to:

```bash
python manage.py celery worker -l info -Q open_plugin_dispatch
python manage.py celery worker -l info -Q open_plugin_polling
python manage.py celery worker -l info -Q open_plugin_callback
```

`sweep_expired_plugin_gateway_runs` is disabled by default. Environments using open plugins must explicitly set
`BKAPP_ENABLE_PLUGIN_GATEWAY_SWEEP=1` in every Beat process connected to that environment's database and RabbitMQ.
With `BKAPP_PLUGIN_GATEWAY_ENABLE=1` as well, timeout sweeping runs every 60 seconds after restarting Beat.
Disabling the plugin gateway also disables this schedule and synchronizes existing records.

For environments that do not use open plugins or deploy their consumers, set
`BKAPP_ENABLE_PLUGIN_GATEWAY_SWEEP=0` in every Beat process connected to that environment's database and RabbitMQ,
then restart Beat to stop publishing timeout sweeps. When unset, the flag defaults to `0`.

With the configured `django_celery_beat.schedulers.DatabaseScheduler`, Beat synchronizes this flag to the
`PeriodicTask` record named `sweep_expired_plugin_gateway_runs` at startup. Existing records are disabled as well;
no record deletion or migration is needed. After restarting, verify that the record has `enabled=False` and
no new sweep messages are published. Other periodic tasks continue running.

This flag only controls timeout sweeping. It does not disable plugin execution, business polling, or callbacks,
and does not remove queued messages. Keep sweeping enabled when using open plugins, especially executions
waiting for callbacks that depend on the sweep for timeout handling. To resume, set the flag to `1` in all
relevant Beat processes and restart them; the existing record will be enabled again.

## 3. Initialize Source Configuration

### Upgrading existing sources

If the plugin gateway is enabled, confirm each source's caller app codes before upgrading. After database migration and before resuming traffic, list unbound sources, preview the binding and apply it. Replace both sample values. Repeat `--app-code` in the same command for multiple callers.

```bash
python manage.py bind_plugin_gateway_apps
python manage.py bind_plugin_gateway_apps --source bkflow --app-code bkflow-app
python manage.py bind_plugin_gateway_apps --source bkflow --app-code bkflow-app --apply
```

Empty lists deny access by default. The command fills only empty lists, skips identical bindings and refuses to overwrite existing permissions. It never grants access based on past calls. Verify plugin details and execution with both an authorized and an unauthorized app. Use the example below only for a new source.

There is no standalone admin page yet. Initialize `PluginGatewaySourceConfig` through Django shell, a bootstrap script, or a data migration.

Example:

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

Important rules:

- an empty `callback_domain_allow_list` rejects all callback URLs
- a source can execute every catalog plugin by default without per-plugin configuration
- plugins that cannot run safely in the component shell must be added to `do_not_open_list`
- built-in plugin ids use `builtin__<component_code>`; third-party plugin ids keep the bare code
- `scope_project_map` keys use `<scope_type>:<scope_value>`
- `do_not_open_list` blocks list, detail, and execute consistently
- `execution_timeout_seconds` controls the timeout sweep for a single run

### 3.1 Business Scope Types

The plugin gateway automatically treats the `scope_type` values configured by the following environment variable as CMDB business IDs and resolves them to bk-sops projects:

```text
BKAPP_PLUGIN_GATEWAY_BIZ_SCOPE_TYPES=biz,cmdb_biz,bkcc
```

The default is `biz,cmdb_biz,bkcc`. The comma-separated value replaces the default list. Scope types outside the configured list continue through the source-level `scope_project_map` and `default_project_id` fallbacks.

### 3.2 Credentialed CORS for Native Forms

Native dynamic-form cross-origin access is disabled by default. Enable it in Stage only after confirming the BKFlow origin and registered helper routes:

```text
BKAPP_PLUGIN_GATEWAY_FORM_CORS_ALLOW=true
BKAPP_PLUGIN_GATEWAY_FORM_CORS_WHITELIST=https://plugin-form.example.com
```

Every origin in `BKAPP_PLUGIN_GATEWAY_FORM_CORS_WHITELIST` must include its scheme and must not include a path; never configure `*`. The switch enables credentialed CORS only for the allowlisted origin and registered form helper routes. It does not allow cross-origin access to other `/pipeline/` paths or unregistered plugin data APIs.

After deployment, verify Cookie, CSRF, CSP, and the real username recognized by bk-sops before testing dynamic forms. Pause the rollout if any authentication check fails; do not enable an anonymous fallback.

## 4. Sync API Gateway Artifacts

The gateway-related artifacts are:

- resource definition: `gcloud/apigw/management/commands/data/api-resources.yml`
- gateway definition: `gcloud/apigw/management/commands/data/api-definition.yml`
- resource docs archive: `gcloud/apigw/docs/apigw-docs.tgz`

Resources to expose:

| Method | Path | Description |
|--------|------|-------------|
| `GET` | `/apigw/plugin-gateway/categories/` | get categories |
| `GET` | `/apigw/plugin-gateway/plugins/` | get plugin list |
| `GET` | `/apigw/plugin-gateway/plugins/{plugin_id}/` | get plugin detail |
| `POST` | `/apigw/plugin-gateway/runs/` | create execution record |
| `GET` | `/apigw/plugin-gateway/runs/status/` | poll status |
| `GET` | `/apigw/plugin-gateway/runs/{run_id}/` | get execution detail |
| `POST` | `/apigw/plugin-gateway/runs/{run_id}/internal-callback/` | internal callback for callback-mode plugins |
| `POST` | `/apigw/plugin-gateway/runs/{run_id}/cancel/` | cancel execution |

Recommended sync sequence:

1. update `api-resources.yml`
2. update `docs/{zh_hans,en}/apidoc/*.md`
3. rebuild `gcloud/apigw/docs/apigw-docs.tgz`
4. run the existing APIGW sync command

## 5. Post-Deployment Checks

Check source config:

```bash
python manage.py shell -c "
from gcloud.plugin_gateway.models import PluginGatewaySourceConfig
print(list(PluginGatewaySourceConfig.objects.values('source_key', 'is_enabled')))
"
```

Check catalog API:

```bash
curl -X GET 'https://{gateway-host}/apigw/plugin-gateway/plugins/' \
  -H 'X-Bkapi-Authorization: ...'
```

Check execution registration:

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

The created run starts as `CREATED`, then `open_plugin_dispatch` advances it to a terminal state or an async waiting state.

## 6. Operational Boundary

The current release should be treated as a full plugin gateway layer with these operational notes:

- catalog discovery covers both built-in and third-party plugins
- registration, synchronous completion, polling, callback, detail query, cancellation, and terminal callback are ready
- BKFlow only passes `context`; bk-sops resolves the target project
- execution does not create engine instances, so components that require engine node state or global variable decryption should be added to `do_not_open_list`
- third-party plugins now execute through the runtime shell path; run equivalence regression for synchronous third-party plugins before production rollout
