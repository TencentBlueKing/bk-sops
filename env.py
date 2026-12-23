# -*- coding: utf-8 -*-
"""
Tencent is pleased to support the open source community by making 蓝鲸智云PaaS平台社区版 (BlueKing PaaS Community
Edition) available.
Copyright (C) 2017 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at
http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import os

RUN_VER = os.getenv("RUN_VER", "open")

IS_PAAS_V3 = int(os.getenv("BKPAAS_MAJOR_VERSION", False)) == 3
IS_OPEN_V3 = IS_PAAS_V3 and RUN_VER == "open"

if IS_OPEN_V3:
    from env_v3 import *  # noqa
else:
    from env_v2 import *  # noqa


def _get_int_env(name, default):
    value = os.getenv(name)
    if value in (None, ""):
        return default

    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _get_bool_env(name, default):
    value = os.getenv(name)
    if value in (None, ""):
        return default
    return value.strip().lower() not in {"0", "false", "no", "off"}


# 蓝鲸监控自定义上报配置
BK_MONITOR_REPORT_ENABLE = int(os.getenv("MONITOR_REPORT_ENABLE", 0)) == 1
BK_MONITOR_REPORT_URL = os.getenv("MONITOR_REPORT_URL")
BK_MONITOR_REPORT_DATA_ID = int(os.getenv("MONITOR_REPORT_DATA_ID", -1))
BK_MONITOR_REPORT_ACCESS_TOKEN = os.getenv("MONITOR_REPORT_ACCESS_TOKEN")
BK_MONITOR_REPORT_TARGET = os.getenv("MONITOR_REPORT_TARGET")
BK_MONITOR_REPORT_INTERVAL = int(os.getenv("MONITOR_REPORT_INTERVAL", 10))
BK_MONITOR_REPORT_CHUNK_SIZE = int(os.getenv("MONITOR_REPORT_CHUNK_SIZE", 200))

ENABLE_OTEL_TRACE = os.getenv("BKAPP_ENABLE_OTEL_TRACE", True if os.getenv("OTEL_BK_DATA_TOKEN") else False)

BK_APP_OTEL_INSTRUMENT_DB_API = os.getenv("BKAPP_OTEL_INSTRUMENT_DB_API", False)

NODE_CALLBACK_RETRY_TIMES = int(os.getenv("NODE_CALLBACK_RETRY_TIMES", os.getenv("BKAPP_NODE_CALLBACK_RETRY_TIMES", 5)))

# 异步重试 node_callback 的间隔时间（秒）
ASYNC_NODE_CALLBACK_RETRY_INTERVAL = int(
    os.getenv("ASYNC_NODE_CALLBACK_RETRY_INTERVAL", os.getenv("BKAPP_ASYNC_NODE_CALLBACK_RETRY_INTERVAL", 20))
)

# 蓝鲸插件开发地址
BK_PLUGIN_DEVELOP_URL = os.getenv("BK_PLUGIN_DEVELOP_URL", "")

# 蓝鲸插件授权过滤 APP
PLUGIN_DISTRIBUTOR_NAME = os.getenv("PLUGIN_DISTRIBUTOR_NAME", os.getenv("BKAPP_PLUGIN_DISTRIBUTOR_NAME"))

# 插件网关总开关，默认关闭。
# 关闭时不会向 open_plugin_dispatch / open_plugin_polling / open_plugin_callback 投递任何消息，
# 因此未部署对应 worker 的环境不会出现队列堆积；创建执行的网关接口会直接返回不可用。
PLUGIN_GATEWAY_ENABLE = os.getenv("BKAPP_PLUGIN_GATEWAY_ENABLE", "").strip().lower() in {"1", "true", "yes", "on"}

# IAM APIGW 地址
BK_IAM_APIGW_HOST = os.getenv("BK_IAM_APIGW_HOST")

# 节点日志持久化时间
BK_NODE_LOG_PERSISTENT_DAYS = int(os.getenv("BKAPP_NODE_LOG_PERSISTENT_DAYS", 30))

# CALLBACK 回调入口，处理走网关回调的场景
BKAPP_INNER_CALLBACK_ENTRY = os.getenv("BKAPP_INNER_CALLBACK_ENTRY", "")

# node_callback 相关安全配置
# 用于 callback token 加解密的 Fernet 密钥（URL-safe base64 编码的 32 字节随机串）
# 生产与预发布必须配置。未配置时，本地开发和测试从 SECRET_KEY 派生。
BKAPP_CALLBACK_KEY = os.getenv("BKAPP_CALLBACK_KEY", "")

# 插件网关按业务 ID 自动解析项目的 scope_type 列表
BKAPP_PLUGIN_GATEWAY_BIZ_SCOPE_TYPES = tuple(
    scope_type.strip()
    for scope_type in os.getenv(
        "BKAPP_PLUGIN_GATEWAY_BIZ_SCOPE_TYPES",
        "biz,cmdb_biz,bkcc",
    ).split(",")
    if scope_type.strip()
)

# 多租户模式开关（需要在 BK_ADMIN_USERNAME 之前定义）
ENABLE_MULTI_TENANT_MODE = (
    os.getenv("BKPAAS_MULTI_TENANT_MODE", os.getenv("ENABLE_MULTI_TENANT_MODE", "false")).lower() == "true"
)

# 优先使用平台下发的管理员，未配置时沿用各模式的默认账号。
BK_ADMIN_USERNAME = os.getenv("BKPAAS_ADMIN_USERNAME", "").strip() or (
    "bk_admin" if ENABLE_MULTI_TENANT_MODE else "admin"
)

# 网关管理员（使用系统管理员作为默认值）
BK_APIGW_MANAGER_MAINTAINERS = os.getenv("BK_APIGW_MANAGER_MAINTAINERS", BK_ADMIN_USERNAME).split(",")

# 启动节点日志数据源拉取
NODE_LOG_DATA_SOURCE = os.getenv("NODE_LOG_DATA_SOURCE", "DATABASE")
NODE_LOG_DATA_SOURCE_CONFIG = json.loads(os.getenv("NODE_LOG_DATA_SOURCE_CONFIG", "{}"))

# PAAS V3 APIGW token
PAASV3_APIGW_API_TOKEN = os.getenv("BKAPP_PAASV3_APIGW_API_TOKEN")

# Light applications always use PaaS V3, including local development.
PAASV3_APIGW_NAME = os.getenv("PAASV3_APIGW_NAME", "bkpaas3")

# APIGW 访问地址
BK_APIGW_URL_TMPL = os.getenv("BK_API_URL_TMPL") or os.getenv("BKAPP_BK_API_URL_TMPL", "")

# 是否允许 celery worker 发送监控事件
CELERY_SEND_EVENTS = bool(os.getenv("CELERY_SEND_EVENTS", False))

# 插件网关超时扫描默认关闭；使用开放插件的环境需显式设为 1
ENABLE_PLUGIN_GATEWAY_SWEEP = int(os.getenv("BKAPP_ENABLE_PLUGIN_GATEWAY_SWEEP", 0)) == 1

# requests请求重试次数
REQUEST_RETRY_NUMBER = int(os.getenv("BKAPP_REQUEST_RETRY_NUMBER", 3))

# 节点自动重试间隔上限（秒）
TASKFLOW_NODE_AUTO_RETRY_MAX_INTERVAL = int(os.getenv("BKAPP_TASKFLOW_NODE_AUTO_RETRY_MAX_INTERVAL", 60))

# 默认请求重定向配置
NEED_HTTP_REDIRECT = os.getenv("BKAPP_NEED_HTTP_REDIRECT", False)
DEFAULT_REDIRECT_HOST = os.getenv("BKAPP_DEFAULT_REDIRECT_HOST", "")
REDIRECT_HOSTS = os.getenv("BKAPP_REDIRECT_HOSTS", "")
NOT_REDIRECT_HOSTS = os.getenv("BKAPP_NOT_REDIRECT_HOSTS", "")

# 数据清理配置
EXPIRED_TASK_CLEAN = False if os.getenv("BKAPP_EXPIRED_TASK_CLEAN") is None else True
EXPIRED_TASK_CLEAN_NUM_LIMIT = int(os.getenv("BKAPP_EXPIRED_TASK_CLEAN_NUM_LIMIT", 100))
TASK_EXPIRED_MONTH = int(os.getenv("BKAPP_TASK_EXPIRED_MONTH", 6))
MAX_EXPIRED_SESSION_CLEAN_NUM = int(os.getenv("BKAPP_MAX_EXPIRED_SESSION_CLEAN_NUM", 1000))
EXPIRED_SESSION_CLEAN_CRON = json.loads(
    os.getenv("BKAPP_EXPIRED_SESSION_CLEAN_CRON", '{"hour": "15", "minute": "0"}')
)  # UTC time

# V2引擎任务清理配置
ENABLE_CLEAN_EXPIRED_V2_TASK = bool(os.getenv("BKAPP_ENABLE_CLEAN_EXPIRED_V2_TASK", False))
CLEAN_EXPIRED_V2_TASK_CRON = tuple(os.getenv("BKAPP_CLEAN_EXPIRED_V2_TASK_CRON", "30 0 * * *").split())
V2_TASK_VALIDITY_DAY = int(os.getenv("BKAPP_V2_TASK_VALIDITY_DAY", 730))
CLEAN_EXPIRED_V2_TASK_BATCH_NUM = int(os.getenv("BKAPP_CLEAN_EXPIRED_V2_TASK_BATCH_NUM", 100))
CLEAN_EXPIRED_V2_TASK_NODE_BATCH_NUM = int(os.getenv("BKAPP_CLEAN_EXPIRED_V2_TASK_NODE_BATCH_NUM", 10000))
CLEAN_EXPIRED_V2_TASK_INSTANCE = bool(os.getenv("BKAPP_CLEAN_EXPIRED_V2_TASK_INSTANCE", False))
CLEAN_EXPIRED_V2_TASK_CREATE_METHODS = os.getenv("BKAPP_CLEAN_EXPIRED_V2_TASK_CREATE_METHODS", "periodic").split(",")
# 没有配置则默认清除所有项目
CLEAN_EXPIRED_V2_TASK_PROJECTS = json.loads(os.getenv("BKAPP_CLEAN_EXPIRED_V2_TASK_PROJECTS", "[]"))
ENABLE_ARCHIVE_EXPIRED_V2_TASK = bool(os.getenv("BKAPP_ENABLE_ARCHIVE_EXPIRED_V2_TASK", False))
ARCHIVE_EXPIRED_V2_TASK_CRON = tuple(os.getenv("BKAPP_ARCHIVE_EXPIRED_V2_TASK_CRON", "30 0 * * *").split())
ARCHIVE_EXPIRED_V2_TASK_BATCH_NUM = int(os.getenv("BKAPP_ARCHIVE_EXPIRED_V2_TASK_BATCH_NUM", 100))

# 流程卡住治理（诊断检测打底 M1）
# 诊断能力随 bamboo-pipeline>=4.0.4 提供；下列开关默认全关，需按运维 checklist 显式开启。
# SCAN 默认关的原因：Layer0 分组查询（WHERE dead=0 GROUP BY root_pipeline_id）在大 eri_process
# 表上开销不可忽略。长等待节点（人工确认 / 长作业）心跳停摆产生噪音的问题已在 3.24.15/3.24.16 收敛：
# 判据会识别等待外部回调、人工暂停、失败等人工、并行网关等失败分支这类设计内停车，不再判为卡住。
# 开 SCAN 前务必先到 3.24.16——3.24.15 只改了专属判据，兜底 stalled_no_progress 仍会报出同一批流程。
# EVENT 与 SCAN 是两个独立开关：仅关 SCAN 不足以关热点路径事件写，务必同时关 EVENT。
_DIAG_TRUE = ("1", "true", "yes", "on")
DIAGNOSTICS_SCAN_ENABLED = os.getenv("BKAPP_DIAGNOSTICS_SCAN_ENABLED", "0").lower() in _DIAG_TRUE
DIAGNOSTICS_EVENT_ENABLED = os.getenv("BKAPP_DIAGNOSTICS_EVENT_ENABLED", "0").lower() in _DIAG_TRUE
DIAGNOSTICS_ALERT_ENABLED = os.getenv("BKAPP_DIAGNOSTICS_ALERT_ENABLED", "0").lower() in _DIAG_TRUE
DIAGNOSTICS_APPLY_ENABLED = os.getenv("BKAPP_DIAGNOSTICS_APPLY_ENABLED", "0").lower() in _DIAG_TRUE
DIAGNOSTICS_STALL_THRESHOLD_SECONDS = int(os.getenv("BKAPP_DIAGNOSTICS_STALL_THRESHOLD_SECONDS", 3600))
DIAGNOSTICS_SCAN_BATCH = int(os.getenv("BKAPP_DIAGNOSTICS_SCAN_BATCH", 200))
# Layer0 取样池的静默上界：心跳停在数百天前的历史遗留 root 会长期占满 batch，
# 让新出现的停滞永远排不进候选池（实测队头静默 1771 天）。0 表示不设上界。
DIAGNOSTICS_SCAN_MAX_SILENT_SECONDS = int(os.getenv("BKAPP_DIAGNOSTICS_SCAN_MAX_SILENT_SECONDS", 7 * 24 * 3600))
DIAGNOSTICS_SECOND_CONFIRM_SECONDS = int(os.getenv("BKAPP_DIAGNOSTICS_SECOND_CONFIRM_SECONDS", 3))
DIAGNOSTICS_SUPPLEMENT_BATCH = int(os.getenv("BKAPP_DIAGNOSTICS_SUPPLEMENT_BATCH", 200))
# 补充检测的治理窗口：下界挡短命任务正常收尾的误判，上界挡跑了几百天、已无法治理的历史僵尸任务。
DIAGNOSTICS_SUPPLEMENT_MIN_RUNNING_SECONDS = int(os.getenv("BKAPP_DIAGNOSTICS_SUPPLEMENT_MIN_RUNNING_SECONDS", 3600))
DIAGNOSTICS_SUPPLEMENT_MAX_RUNNING_SECONDS = int(
    os.getenv("BKAPP_DIAGNOSTICS_SUPPLEMENT_MAX_RUNNING_SECONDS", 7 * 24 * 3600)
)
DIAGNOSTICS_SUPPLEMENT_CLOSE_BATCH = int(os.getenv("BKAPP_DIAGNOSTICS_SUPPLEMENT_CLOSE_BATCH", 500))
DIAGNOSTICS_SCAN_CRON = tuple(os.getenv("BKAPP_DIAGNOSTICS_SCAN_CRON", "*/10 * * * *").split())
DIAGNOSTICS_CLEANUP_CRON = tuple(os.getenv("BKAPP_DIAGNOSTICS_CLEANUP_CRON", "30 3 * * *").split())

# 是否启动swagger ui
ENABLE_SWAGGER_UI = os.getenv("BKAPP_ENABLE_SWAGGER_UI", False)

ENABLE_IPV6 = False if os.getenv("BKAPP_ENABLE_IPV6") is None else True
ENABLE_GSE_V2 = int(os.getenv("BKAPP_ENABLE_GSE_V2", 0)) == 1

# 流程最高嵌套层数
TEMPLATE_MAX_RECURSIVE_NUMBER = int(os.getenv("BKAPP_TEMPLATE_MAX_RECURSIVE_NUMBER", 200))

# 节点历史最大执行记录数
MAX_RECORDED_NODE_EXECUTION_TIMES = int(os.getenv("BKAPP_MAX_RECORDED_NODE_EXECUTION_TIMES", 5))

# 节点最大执行时间限制（需要插件实现中进行主动失败）
WITHOUT_NODE_MAX_EXECUTION_DAYS_TAG = -1
NODE_MAX_EXECUTION_DAYS = int(os.getenv("BKAPP_NODE_MAX_EXECUTION_DAYS", WITHOUT_NODE_MAX_EXECUTION_DAYS_TAG))

# 获取 PaaS 注入的蓝鲸域名
BKPAAS_BK_DOMAIN = os.getenv("BKPAAS_BK_DOMAIN", "") or os.getenv("BK_DOMAIN", "")

# PaaS 注入的蓝鲸共享资源域名
BKPAAS_SHARED_RES_URL = os.getenv("BKPAAS_SHARED_RES_URL", "")

# 任务状态展示版本, v2 为支持了等待处理展示的版本，修改为 v1 会退化为不计算独立子任务的状态
TASK_STATUS_DISPLAY_VERSION = os.getenv("BKAPP_TASK_STATUS_DISPLAY_VERSION", "v2")


# 获取加密类型
BKPAAS_BK_CRYPTO_TYPE = (
    os.getenv("BKPAAS_BK_CRYPTO_TYPE", "")
    or os.getenv("BKAPP_BK_CRYPTO_TYPE", "")
    or os.getenv("BK_CRYPTO_TYPE")
    or "CLASSIC"
)
BKAPP_CSRF_TRUSTED_ORIGINS = os.getenv("BKAPP_CSRF_TRUSTED_ORIGINS", "")

# 任务列表展示时间，默认六个月
BKAPP_TASK_LIST_STATUS_FILTER_DAYS = int(os.getenv("BKAPP_TASK_LIST_STATUS_FILTER_DAYS", 180))

# 我的动态展示时间，默认六个月
BKAPP_MY_DYNAMIC_LIST_FILTER_DAYS = int(os.getenv("BKAPP_MY_DYNAMIC_LIST_FILTER_DAYS", 30))


# 第三方插件特殊轮询时间配置
REMOTE_PLUGIN_FIX_INTERVAL_CODES_STR = os.getenv("BKAPP_REMOTE_PLUGIN_FIX_INTERVAL_CODES", "")
REMOTE_PLUGIN_FIX_INTERVAL_CODES = (
    REMOTE_PLUGIN_FIX_INTERVAL_CODES_STR.split(",") if REMOTE_PLUGIN_FIX_INTERVAL_CODES_STR else []
)
REMOTE_PLUGIN_FIX_INTERVAL = int(os.getenv("BKAPP_REMOTE_PLUGIN_FIX_INTERVAL", 60))

# 周期任务自动关闭扫描频率(单位：月)
PERIODIC_TASK_REMINDER_TIME = int(os.getenv("BKAPP_PERIODIC_TASK_REMINDER_TIME", 1))

# 发送周期任务消息通知开关
PERIODIC_TASK_REMINDER_SWITCH = int(os.getenv("BKAPP_PERIODIC_TASK_REMINDER_SWITCH", 0))

# 周期任务自动关闭扫描周期(每月1号10点20)
PERIODIC_TASK_REMINDER_SCAN_CRON = tuple(os.getenv("BKAPP_PERIODIC_TASK_REMINDER_SCAN_CRON", "20 10 1 * *").split())

# 周期任务消息通知类型
PERIODIC_TASK_REMINDER_NOTIFY_TYPE = json.loads(os.getenv("PERIODIC_TASK_REMINDER_NOTIFY_TYPE", '["email"]'))

# 周期任务最短时间间隔，以分钟为单位，例如：30，0 表示无限制
PERIODIC_TASK_SHORTEST_TIME = int(os.getenv("PERIODIC_TASK_SHORTEST_TIME", 0))
# 周期任务迭代次数
PERIODIC_TASK_ITERATION = int(os.getenv("PERIODIC_TASK_ITERATION", 10))

# 支持限制接口的 app
ALLOWED_LIMITED_API_APPS = [app for app in os.getenv("BKAPP_ALLOWED_LIMITED_API_APPS", "").split(",") if app]

# 自动化测试辅助接口配置
AUTO_TEST_ENABLE = os.getenv("BKAPP_AUTO_TEST_ENABLE", "").strip().lower() in {"1", "true", "yes", "on"}
AUTO_TEST_SECRET_KEY = os.getenv("BKAPP_AUTO_TEST_SECRET_KEY", "").strip()
AUTO_TEST_TOKEN_MAX_EXPIRE_SECONDS = _get_int_env("BKAPP_AUTO_TEST_TOKEN_MAX_EXPIRE_SECONDS", 600)

# 报错联系助手链接
MESSAGE_HELPER_URL = os.getenv("BKAPP_MESSAGE_HELPER_URL", "")

# bk_audit
BK_AUDIT_ENDPOINT = os.getenv("BK_AUDIT_ENDPOINT", None)
BK_AUDIT_DATA_TOKEN = os.getenv("BK_AUDIT_DATA_TOKEN", None)
BK_AUDIT_DELEGATED_OPERATOR_APPS = {
    app_code.strip() for app_code in os.getenv("BK_AUDIT_DELEGATED_OPERATOR_APPS", "").split(",") if app_code.strip()
}

# bk_chat通知渠道
ENABLE_BK_CHAT_CHANNEL = False if os.getenv("BKAPP_ENABLE_BK_CHAT_CHANNEL") is None else True
# bk_chat通知路由
BK_CHAT_API_ENTRY = os.getenv("BK_CHAT_API_ENTRY", "")
# bk_chat通知渠道过滤app
BK_CHAT_APP_CODE = os.getenv("BK_CHAT_APP_CODE", os.getenv("BKPAAS_APP_ID"))
BK_CHAT_APP_SECRET_KEY = os.getenv("BK_CHAT_APP_SECRET_KEY", os.getenv("BKPAAS_APP_SECRET"))

# 流程商店
ENABLE_TEMPLATE_MARKET = int(os.getenv("ENABLE_TEMPLATE_MARKET", 0))
# 流程商店 API 地址
TEMPLATE_MARKET_API_URL = os.getenv("TEMPLATE_MARKET_API_URL", "")
# 模板市场路由
TEMPLATE_MARKET_HOST = os.getenv("TEMPLATE_MARKET_HOST", "")
# 模板市场文档路由
TEMPLATE_MARKET_DOC_URL = os.getenv("TEMPLATE_MARKET_DOC_URL", "")

# 统计信息清理配置
CLEAN_EXPIRED_STATISTICS_CRON = tuple(os.getenv("BKAPP_CLEAN_EXPIRED_STATISTICS_CRON", "30 0 * * *").split())
BKPAAS_USER_URL = os.getenv("BKPAAS_USER_URL")

CLEAN_EXPIRED_V2_TASK_DATA_CONFIG = os.getenv("BKAPP_CLEAN_EXPIRED_V2_TASK_DATA_CONFIG", "")
ARCHIVE_EXPIRED_V2_TASK_DATA_CONFIG = os.getenv("BKAPP_ARCHIVE_EXPIRED_V2_TASK_DATA_CONFIG", "")
CLEAR_STATISTICS_INFO_CONFIG = os.getenv("BKAPP_CLEAR_STATISTICS_INFO_CONFIG", "")
BKPAAS_USER_URL = os.getenv("BKPAAS_USER_URL")

# 允许的HTTP插件域名
ENABLE_HTTP_PLUGIN_DOMAINS_CHECK = bool(int(os.getenv("ENABLE_HTTP_PLUGIN_DOMAINS_CHECK", 1)))
ALLOWED_HTTP_PLUGIN_DOMAINS = os.getenv("ALLOWED_HTTP_PLUGIN_DOMAINS", "")
# HTTP 插件与远程下拉数据源 TLS 证书校验开关，默认开启；内网自签名环境可通过 0/false 关闭
HTTP_PLUGIN_VERIFY_SSL = _get_bool_env("BKAPP_HTTP_PLUGIN_VERIFY_SSL", True)
# HTTP 插件与远程下拉数据源最大重定向跳数，0 表示禁止跟随重定向
HTTP_PLUGIN_MAX_REDIRECTS = max(0, _get_int_env("BKAPP_HTTP_PLUGIN_MAX_REDIRECTS", 3))

# 任务回调、模板 webhook、AI 群通知的出站地址白名单，与 HTTP 插件白名单分开配置
ENABLE_OUTBOUND_CALLBACK_DOMAINS_CHECK = bool(int(os.getenv("BKAPP_ENABLE_OUTBOUND_CALLBACK_DOMAINS_CHECK", 1)))
# 逗号分隔，如 "example.com,*.example.org"；为空时只允许蓝鲸域名
ALLOWED_OUTBOUND_CALLBACK_DOMAINS = os.getenv("BKAPP_ALLOWED_OUTBOUND_CALLBACK_DOMAINS", "")
# 内网部署时白名单域名可能解析到内网地址，开启后允许内网地址，本机和链路本地地址仍会被拒绝
ALLOW_OUTBOUND_CALLBACK_PRIVATE_IP = bool(int(os.getenv("BKAPP_ALLOW_OUTBOUND_CALLBACK_PRIVATE_IP", 0)))
# AI 群通知额外允许的机器人域名
ALLOWED_AI_NOTIFY_WEBHOOK_DOMAINS = os.getenv("BKAPP_ALLOWED_AI_NOTIFY_WEBHOOK_DOMAINS", "qyapi.weixin.qq.com")

BK_DATA_REPORT_API_URL = os.getenv("BK_DATA_REPORT_API_URL", "")

# webhook配置
MAX_WEBHOOK_RETRY_TIMES = int(os.getenv("MAX_WEBHOOK_RETRY_TIMES", 5))
MAX_WEBHOOK_RETRY_INTERVAL = int(os.getenv("MAX_WEBHOOK_RETRY_INTERVAL", 600))
MAX_WEBHOOK_TIMEOUT = int(os.getenv("MAX_WEBHOOK_TIMEOUT", 10))

# agent配置
AI_SOPS_AGENT_URL = os.getenv("AI_SOPS_AGENT_URL", "")  # 智能体网关地址，需携带环境
BK_AGENT_FLOWS_BUILD_URL = os.getenv("BK_AGENT_FLOWS_BUILD_URL", "")

# 旧版网关尚未支持 MCP 同步时可单独关闭，保留资源发布和公钥获取。
SYNC_APIGW_MCP_SERVERS = _get_bool_env("BKAPP_SYNC_APIGW_MCP_SERVERS", True)

# APIGW MCP app_code前缀配置
APIGW_MCP_APP_CODE_PREFIX = os.getenv("APIGW_MCP_APP_CODE_PREFIX", "v_mcp")

# APIGW MCP Server ID HTTP Header 配置
APIGW_MCP_SERVER_ID_HEADER = os.getenv("APIGW_MCP_SERVER_ID_HEADER", "HTTP_X_BKAPI_MCP_SERVER_ID")

# 监控策略分页大小
MONITOR_PAGE_SIZE = int(os.getenv("MONITOR_PAGE_SIZE", 100))

# APIGW环境
BKAPP_APIGW_ENVIRONMENT = os.getenv("BKAPP_APIGW_ENVIRONMENT")

# 标准运维智能体版本
AGENT_VERSION = os.getenv("AGENT_VERSION", "1.0.0")

# 是否开启AI分析通知
ENABLE_AI_NOTIFICATION = int(os.getenv("ENABLE_AI_NOTIFICATION", 0))

# AI失败任务分析通知标题
AI_ANALYSIS_FAIL_TASK_NOTIFY_TITLE = os.getenv("AI_ANALYSIS_FAIL_TASK_NOTIFY_TITLE", "标准运维AI错误分析报告")

# AI总结报告通知标题
AI_SUMMARY_TASK_NOTIFY_TITLE = os.getenv("AI_SUMMARY_TASK_NOTIFY_TITLE", "标准运维任务执行情况AI总结报告")
