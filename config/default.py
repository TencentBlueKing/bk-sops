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
import datetime
import importlib
import os
import sys
from base64 import urlsafe_b64decode, urlsafe_b64encode
from hashlib import sha256
from urllib.parse import urljoin, urlparse

from bamboo_engine.config import Settings as BambooSettings
from bkcrypto import constants as bkcrypto_constants
from bkcrypto.asymmetric.options import RSAAsymmetricOptions
from blueapps.conf.default_settings import *  # noqa
from blueapps.conf.log import get_logging_config_dict
from blueapps.opentelemetry.utils import inject_logging_trace_info
from django.db.backends.mysql.features import DatabaseFeatures
from django.utils.functional import cached_property
from django.utils.translation import gettext_lazy as _
from pipeline.celery.queues import ScalableQueues

import env
from config.iam import resolve_iam_identity
from gcloud.exceptions import ApiRequestError

# 测试数据库迁移和请求中间件不得访问真实外部服务。
IS_RUNNING_TESTS = sys.argv[1:2] == ["test"]

# 生产和预发布配置会分别覆盖为 prod 和 stage。
BK_APIGW_STAGE_NAME = "dev"

# 这里是默认的 INSTALLED_APPS，大部分情况下，不需要改动
# 如果你已经了解每个默认 APP 的作用，确实需要去掉某些 APP，请去掉下面的注释，然后修改
# INSTALLED_APPS = (
#     'bkoauth',
#     # 框架自定义命令
#     'blueapps.contrib.bk_commands',
#     'django.contrib.admin',
#     'django.contrib.auth',
#     'django.contrib.contenttypes',
#     'django.contrib.sessions',
#     'django.contrib.sites',
#     'django.contrib.messages',
#     'django.contrib.staticfiles',
#     # account app
#     'blueapps.account',
# )

APP_NAME = _("标准运维")
OPEN_VER = env.RUN_VER
# 区分社区版和其他open版本
if OPEN_VER == "open":
    OPEN_VER = env.OPEN_VER
    if not OPEN_VER:
        raise Exception("OPEN_VER is not set when RUN_VER is open")

# 请在这里加入你的自定义 APP
INSTALLED_APPS += (
    "gcloud.core",
    "gcloud.tasktmpl3",
    "gcloud.taskflow3",
    "gcloud.resources",
    "gcloud.contrib.analysis",
    "gcloud.contrib.appmaker",
    "gcloud.contrib.function",
    "gcloud.contrib.audit",
    "gcloud.contrib.notice",
    "gcloud.contrib.collection",
    "gcloud.contrib.operate_record",
    "gcloud.contrib.template_market",
    "gcloud.contrib.itsm_workflow",
    "gcloud.contrib.init_tenant",
    "gcloud.contrib.sync_agent",
    "gcloud.apigw",
    "gcloud.plugin_gateway.apps.PluginGatewayConfig",
    "gcloud.common_template",
    "gcloud.label",
    "gcloud.contrib.cleaner",
    "gcloud.periodictask",
    "gcloud.external_plugins",
    "gcloud.contrib.admin",
    "gcloud.iam_auth",
    "gcloud.project_constants",
    "gcloud.analysis_statistics",
    "gcloud.analysis_statistics.data_migrate",
    "gcloud.clocked_task",
    "gcloud.template_base",
    "gcloud.user_custom_config",
    "pipeline",
    "pipeline.component_framework",
    "pipeline.variable_framework",
    "pipeline.engine",
    "pipeline.log",
    "gcloud.analysis_statistics.apps.HistoricalStatisticsConfig",
    "pipeline.contrib.periodic_task",
    "pipeline.contrib.external_plugins",
    "pipeline.contrib.engine_admin",
    "pipeline.django_signal_valve",
    "pipeline_plugins",
    "pipeline_plugins.components",
    "pipeline_plugins.variables",
    "pipeline.eri",
    "pipeline_web.core",
    "pipeline_web.label",
    "pipeline_web.plugin_management",
    "data_migration",
    "version_log",
    "files",
    "corsheaders",
    "rest_framework",
    "django_filters",
    "bk_resource",
    "bksops_iam_migrations",
    "drf_yasg",
    "plugin_service",
    "django_dbconn_retry",
    "blueapps.opentelemetry.instrument_app",
    "apigw_manager.apigw",
    "bk_notice_sdk",
    "bk_audit.contrib.bk_audit",
    "gcloud.utils.webhook_app.SopsWebhookConfig",
)

# 流程卡住治理 M1：诊断 app 随 bamboo-pipeline>=4.0.4 提供。
# 条件注册——依赖未升级到含 diagnostics 的版本时保持惰性，不影响启动。
import importlib.util as _importlib_util  # noqa: E402

if _importlib_util.find_spec("pipeline.contrib.diagnostics") is not None:
    INSTALLED_APPS += ("pipeline.contrib.diagnostics",)

# 这里是默认的中间件，大部分情况下，不需要改动
# 如果你已经了解每个默认 MIDDLEWARE 的作用，确实需要去掉某些 MIDDLEWARE，或者改动先后顺序，请去掉下面的注释，然后修改
# MIDDLEWARE = (
#     # request instance provider
#     'blueapps.middleware.request_provider.RequestProvider',
#     'django.contrib.sessions.middleware.SessionMiddleware',
#     'django.middleware.common.CommonMiddleware',
#     'django.middleware.csrf.CsrfViewMiddleware',
#     'django.contrib.auth.middleware.AuthenticationMiddleware',
#     'django.contrib.auth.middleware.SessionAuthenticationMiddleware',
#     'django.contrib.messages.middleware.MessageMiddleware',
#     # 跨域检测中间件， 默认关闭
#     # 'django.middleware.clickjacking.XFrameOptionsMiddleware',
#     'django.middleware.security.SecurityMiddleware',
#     # 蓝鲸静态资源服务
#     'whitenoise.middleware.WhiteNoiseMiddleware',
#     # Auth middleware
#     'blueapps.account.middlewares.RioLoginRequiredMiddleware',
#     'blueapps.account.middlewares.WeixinLoginRequiredMiddleware',
#     'blueapps.account.middlewares.LoginRequiredMiddleware',
#     # exception middleware
#     'blueapps.core.exceptions.middleware.AppExceptionMiddleware'
# )

# 自定义中间件
MIDDLEWARE += (
    "django.middleware.locale.LocaleMiddleware",
    "gcloud.core.middlewares.TimezoneMiddleware",
    "gcloud.core.middlewares.TenantMiddleware",
    "gcloud.core.middlewares.ObjectDoesNotExistExceptionMiddleware",
    "gcloud.iam_auth.middleware.IAMPermissionDeniedMiddleware",
    "pipeline_plugins.middlewares.PluginApiRequestHandleMiddleware",
    "gcloud.utils.middleware.ApiGatewayJWTMiddleware",  # JWT 认证
    "apigw_manager.apigw.authentication.ApiGatewayJWTAppMiddleware",  # JWT 透传的应用信息
    # "apigw_manager.apigw.authentication.ApiGatewayJWTUserMiddleware",  # JWT 透传的用户信息
    "gcloud.utils.middleware.ApiGatewayJWTUserMiddleware",
)


def resolve_authentication_backends(backends, run_ver):
    # 只有 open 站点使用 bk_token，需要按应用租户校验。其他站点保留框架的登录方式和会话路径。
    if run_ver == "open":
        token_backend = "gcloud.utils.token_backend.TenantAwareTokenBackend"
        backends = tuple(token_backend if b == "blueapps.account.backends.UserBackend" else b for b in backends)
    return backends + ("gcloud.utils.middleware.CustomUserModelBackend",)


AUTHENTICATION_BACKENDS = resolve_authentication_backends(AUTHENTICATION_BACKENDS, env.RUN_VER)

ENABLE_IPV6 = env.ENABLE_IPV6
# paasv3 和 开启了ipv6 才会尝试加载 BK_API_URL_TMPL 这个变量
ENABLE_GSE_V2 = env.ENABLE_GSE_V2

# IAM V4 统一复用框架已经解析完成的应用身份。APP_CODE/SECRET_KEY 在
# PaaS V2 community 和 PaaS V3 中都存在，不额外要求平台注入变量。
BK_APP_CODE = APP_CODE
BK_APP_SECRET = SECRET_KEY

if env.IS_PAAS_V3 or ENABLE_IPV6 or ENABLE_GSE_V2:
    BK_API_URL_TMPL = env.BK_APIGW_URL_TMPL

# 默认与显式 V4 使用相同的发布检查，保留已迁移的模型。
IAM_VERSION = os.getenv("BKAPP_IAM_VERSION", "v4").strip().lower()
BK_APIGW_NAME = "bk-sops"
if env.IS_PAAS_V3:
    BK_APIGW_MANAGER_MAINTAINERS = env.BK_APIGW_MANAGER_MAINTAINERS

    api_host = urlparse(env.BKAPP_APIGW_API_HOST)
    BK_APIGW_API_SERVER_HOST = api_host.netloc
    BK_APIGW_API_SERVER_SUB_PATH = api_host.path.lstrip("/")

    callback_host = urlparse(env.BKAPP_APIGW_CALLBACK_HOST)
    BK_APIGW_CALLBACK_SERVER_HOST = callback_host.netloc
    BK_APIGW_CALLBACK_SERVER_SUB_PATH = callback_host.path.lstrip("/")

    BK_APIGW_RESOURCE_DOCS_ARCHIVE_FILE = os.path.join(
        BASE_DIR, "gcloud", "apigw", "docs", "apigw-docs.tgz" if IAM_VERSION == "v4" else "apigw-docs.tar.gz"
    )

# 默认数据库AUTO字段类型
DEFAULT_AUTO_FIELD = "django.db.models.AutoField"

CORS_ORIGIN_ALLOW_ALL = False
CORS_ORIGIN_WHITELIST = ()
PLUGIN_GATEWAY_FORM_CORS_ALLOW = str(env.BKAPP_PLUGIN_GATEWAY_FORM_CORS_ALLOW or "").lower() in {
    "1",
    "true",
    "yes",
    "on",
}
PLUGIN_GATEWAY_FORM_CORS_ALLOWED_ORIGINS = {
    origin.strip().rstrip("/") for origin in env.BKAPP_PLUGIN_GATEWAY_FORM_CORS_WHITELIST.split(",") if origin.strip()
}
PLUGIN_GATEWAY_BIZ_SCOPE_TYPES = env.BKAPP_PLUGIN_GATEWAY_BIZ_SCOPE_TYPES

if env.BKAPP_CORS_ALLOW:
    CORS_ORIGIN_WHITELIST = env.BKAPP_CORS_WHITELIST.split(",")

if env.BKAPP_CORS_ALLOW or PLUGIN_GATEWAY_FORM_CORS_ALLOW:
    MIDDLEWARE = (
        "gcloud.plugin_gateway.cors.PluginFormCorsResponseMiddleware",
        "corsheaders.middleware.CorsMiddleware",
    ) + MIDDLEWARE

CORS_ALLOW_CREDENTIALS = bool(env.BKAPP_CORS_ALLOW or PLUGIN_GATEWAY_FORM_CORS_ALLOW)

USE_X_FORWARDED_HOST = True
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
CSRF_TRUSTED_ORIGINS = [origin for origin in env.BKAPP_CSRF_TRUSTED_ORIGINS.split(",") if origin]

if env.BKAPP_PYINSTRUMENT_ENABLE:
    MIDDLEWARE += ("pyinstrument.middleware.ProfilerMiddleware",)

MIDDLEWARE = (
    "gcloud.core.middlewares.HttpRedirectMiddleware",
    "gcloud.core.middlewares.TraceIDInjectMiddleware",
) + MIDDLEWARE

# 所有环境的日志级别可以在这里配置
LOG_LEVEL = "INFO"

# load logging settings
LOGGING = get_logging_config_dict(locals())

# 静态资源文件(js,css等）在APP上线更新后, 由于浏览器有缓存,
# 可能会造成没更新的情况. 所以在引用静态资源的地方，都把这个加上
# Django模板中：<script src="/a.js?v="></script>
# mako模板中：<script src="/a.js?v=${ STATIC_VERSION }"></script>
# 如果静态资源修改了以后，上线前改这个版本号即可

STATIC_VERSION = "3.35.25-rc.1"
DEPLOY_DATETIME = datetime.datetime.now().strftime("%Y%m%d%H%M%S")
# apigw-manager 会按 PEP 440 转换预发布后缀，网关资源版本按 SemVer 校验。
apigw_base_version, _, apigw_prerelease = STATIC_VERSION.partition("-")
APIGW_DOCS_VERSION = f"{apigw_base_version}+{DEPLOY_DATETIME}"
if apigw_prerelease:
    APIGW_DOCS_VERSION += f".{apigw_prerelease}"

STATICFILES_DIRS = [os.path.join(BASE_DIR, "static")]

# CELERY 开关，使用时请改为 True，修改项目目录下的 Procfile 文件，添加以下两行命令：
# python manage.py celery worker -l info
# python manage.py celery beat -l info
# 不使用时，请修改为 False，并删除项目目录下的 Procfile 文件中 celery 配置
IS_USE_CELERY = True

# CELERY 并发数，默认为 2，可以通过环境变量或者 Procfile 设置
CELERYD_CONCURRENCY = env.BK_CELERYD_CONCURRENCY

# CELERY 配置，申明任务的文件路径，即包含有 @task 装饰器的函数文件
CELERY_IMPORTS = ()

# celery settings
if IS_USE_CELERY:
    INSTALLED_APPS = locals().get("INSTALLED_APPS", [])
    INSTALLED_APPS += ("django_celery_beat", "django_celery_results")
    CELERY_ENABLE_UTC = False
    CELERY_TASK_SERIALIZER = "pickle"
    CELERYBEAT_SCHEDULER = "django_celery_beat.schedulers.DatabaseScheduler"

TEMPLATE_DATA_SALT = "821a11587ea434eb85c2f5327a90ae54"
OLD_COMMUNITY_TEMPLATE_DATA_SALT = "e5483c1ccde63392bd439775bba6a7ae"

LOGGING["loggers"]["pipeline"] = {
    "handlers": ["root"],
    "level": LOG_LEVEL,
    "propagate": True,
}

# 初始化管理员列表，列表中的人员将拥有预发布环境和正式环境的管理员权限
# 注意：请在首次提测和上线前修改，之后的修改将不会生效
INIT_SUPERUSER = []

# 国际化配置
USE_TZ = True
TIME_ZONE = "Asia/Shanghai"
LANGUAGE_CODE = "zh-hans"
SITE_ID = 1
# 设定使用根目录的locale
LOCALE_PATHS = (os.path.join(BASE_DIR, "locale"),)
# 设定是否使用header的Accept-Language，如果设置为True，
# 程序会自动分析访客使用的语言，来显示相应的翻译结果
LOCALEURL_USE_ACCEPT_LANGUAGE = True
# 界面可选语言

# max body size
DATA_UPLOAD_MAX_MEMORY_SIZE = 26214400


def _(s):
    return s  # noqa


LANGUAGES = (
    ("en", _("English")),
    ("zh-hans", _("简体中文")),
)
USE_I18N = True
USE_L10N = True

LANGUAGE_SESSION_KEY = "blueking_language"
LANGUAGE_COOKIE_NAME = "blueking_language"

HAYSTACK_CONNECTIONS = {
    "default": {"ENGINE": "haystack.backends.simple_backend.SimpleEngine"},
}

# 通知公告域名
PUSH_URL = env.BK_PUSH_URL

# remove disabled apps
if locals().get("DISABLED_APPS"):
    INSTALLED_APPS = locals().get("INSTALLED_APPS", [])
    DISABLED_APPS = locals().get("DISABLED_APPS", [])

    INSTALLED_APPS = [_app for _app in INSTALLED_APPS if _app not in DISABLED_APPS]

    _keys = (
        "AUTHENTICATION_BACKENDS",
        "DATABASE_ROUTERS",
        "FILE_UPLOAD_HANDLERS",
        "MIDDLEWARE",
        "PASSWORD_HASHERS",
        "TEMPLATE_LOADERS",
        "STATICFILES_FINDERS",
        "TEMPLATE_CONTEXT_PROCESSORS",
    )

    import itertools

    for _app, _key in itertools.product(DISABLED_APPS, _keys):
        if locals().get(_key) is None:
            continue
        locals()[_key] = tuple([_item for _item in locals()[_key] if not _item.startswith(_app + ".")])

# db cache
# create cache table by execute:
# python manage.py createcachetable django_cache
CACHES = {
    "default": {"BACKEND": "django.core.cache.backends.db.DatabaseCache", "LOCATION": "django_cache"},
    "login_db": {"BACKEND": "django.core.cache.backends.db.DatabaseCache", "LOCATION": "account_cache"},
    "locmem": {"BACKEND": "gcloud.utils.cache.LocMemCache", "LOCATION": "django_cache"},
    "dummy": {"BACKEND": "django.core.cache.backends.dummy.DummyCache"},
}

# 针对CC接口数据相关的缓存时间(单位s)
DEFAULT_CACHE_TIME_FOR_CC = 5

# 针对本地用户信息更新标志缓存的时间
DEFAULT_CACHE_TIME_FOR_USER_UPDATE = 5

# 针对平台用户接口缓存的时间
DEFAULT_CACHE_TIME_FOR_AUTH = 5

# 蓝鲸PASS平台URL
BK_PAAS_HOST = env.BK_PAAS_HOST

# 蓝鲸 ESB API 暴露给前端的
BK_PAAS_ESB_API_HOST = env.BK_PAAS_ESB_API_HOST

# 用于 用户认证、用户信息获取 的蓝鲸主机
BK_PAAS_INNER_HOST = env.BK_PAAS_INNER_HOST

# AJAX 请求弹窗续期登陆设置
IS_AJAX_PLAIN_MODE = True

# init admin list
INIT_SUPERUSER = [env.BK_ADMIN_USERNAME]

# 系统管理员用户名（导出到 Django settings）
BK_ADMIN_USERNAME = env.BK_ADMIN_USERNAME

# cc、job、iam、 nodeman域名
BK_CC_HOST = env.BK_CC_HOST
BK_JOB_HOST = env.BK_JOB_HOST
BK_NODEMAN_HOST = env.BK_NODEMAN_HOST

BKPAAS_USER_URL = env.BKPAAS_USER_URL
BK_IAM_SAAS_HOST = os.getenv("BKPAAS_IAM_URL", "")
if IAM_VERSION == "v3":
    BK_IAM_SAAS_HOST = os.getenv("BK_IAM_V3_SAAS_HOST") or BK_IAM_SAAS_HOST

# ESB 默认版本配置 '' or 'v2'
DEFAULT_BK_API_VER = "v2"
# ESB 域名配置
BK_PAAS_ESB_HOST = env.BKAPP_SOPS_PAAS_ESB_HOST

BK_IAM_SYSTEM_ID, IAM_V3_APP_CODE, IAM_V3_APP_SECRET = resolve_iam_identity(
    IAM_VERSION, BK_APP_CODE, BK_APP_SECRET, os.environ
)
BK_IAM_SYSTEM_NAME = "标准运维"
BKIAM_APIGW_NAME = "bkiam"
BK_IAM_V4_API_URL = ""
BK_IAM_RESOURCE_API_HOST = env.BK_SOPS_HOST
IAM_V4_BATCH_AUTH_CHUNK_SIZE = 20
IAM_V4_TENANT_HEADER = "X-Bk-Tenant-Id"
IAM_V4_REQUEST_TIMEOUT = 10
IAM_V4_MODEL_REGISTRATION_TENANT_ID = os.getenv("BKPAAS_APP_TENANT_ID") or "system"
IAM_V4_SYSTEM_MANAGERS = tuple(item.strip() for item in env.BK_APIGW_MANAGER_MAINTAINERS if item.strip())

# 仅跳过发布阶段的 IAM V4 模型注册与检查，运行时鉴权仍然生效。
# Django test 创建临时数据库时也会执行 migration，此时不得写入真实 IAM。
BK_IAM_SKIP = env.BK_IAM_SKIP or IS_RUNNING_TESTS

# 用户管理配置
BK_USER_MANAGE_HOST = env.BK_USER_MANAGE_HOST

# 人员选择数据来源
BK_MEMBER_SELECTOR_DATA_HOST = env.BK_MEMBER_SELECTOR_DATA_HOST

TEMPLATES[0]["OPTIONS"]["context_processors"] += ("gcloud.core.context_processors.mysetting",)

STATIC_VER = {"DEVELOP": "dev", "PRODUCT": "prod", "STAGING": "stag"}

# drf 配置
REST_FRAMEWORK = {
    "DEFAULT_RENDERER_CLASSES": ("rest_framework.renderers.JSONRenderer",),
    "DEFAULT_SCHEMA_CLASS": "rest_framework.schemas.coreapi.AutoSchema",
}

# pipeline settings
PIPELINE_TEMPLATE_CONTEXT = "gcloud.tasktmpl3.domains.context.get_template_context"
PIPELINE_INSTANCE_CONTEXT = "gcloud.taskflow3.models.get_instance_context"

PIPELINE_PARSER_CLASS = "pipeline_web.parser.WebPipelineAdapter"

PIPELINE_RERUN_MAX_TIMES = int(env.BKAPP_PIPELINE_RERUN_MAX_TIMES)

PIPELINE_RERUN_INDEX_OFFSET = 0

# 是否只允许加载远程 https 仓库的插件
EXTERNAL_PLUGINS_SOURCE_SECURE_RESTRICT = env.BKAPP_EXTERNAL_PLUGINS_SOURCE_SECURE_LOOSE == "0"

PIPELINE_DATA_BACKEND = env.BKAPP_PIPELINE_DATA_BACKEND

PIPELINE_DATA_CANDIDATE_BACKEND = env.BKAPP_PIPELINE_DATA_CANDIDATE_BACKEND

PIPELINE_DATA_BACKEND_AUTO_EXPIRE = True

BAMBOO_PERIODIC_TASK_ROOT_PIPELINE_CONTEXT_PROVIER = "gcloud.taskflow3.context.root_pipeline_context_provider"
BAMBOO_PERIODIC_TASK_SUBPROCESS_CONTEXT_PROVIER = "gcloud.taskflow3.context.subprocess_context_provider"

# pipeline mako render settings
MAKO_SANDBOX_SHIELD_WORDS = [
    "ascii",
    "bytearray",
    "bytes",
    "callable",
    "chr",
    "classmethod",
    "compile",
    "delattr",
    "dir",
    "divmod",
    "exec",
    "eval",
    "filter",
    "frozenset",
    "getattr",
    "globals",
    "hasattr",
    "hash",
    "help",
    "id",
    "input",
    "isinstance",
    "issubclass",
    "iter",
    "locals",
    "map",
    "memoryview",
    "next",
    "object",
    "open",
    "print",
    "property",
    "repr",
    "setattr",
    "staticmethod",
    "super",
    "type",
    "vars",
    "__import__",
]

# 不再预置导入表。环境管理员通过 BKAPP_SOPS_MAKO_IMPORT_MODULES 主动配置，
# 逗号分隔；``path:alias`` 可把模块挂到不同于路径的根名。
# 例：datetime,datetime.datetime,re,hashlib,random,time,os.path,json
# 或：config.mock.mock_json:json
# 类路径（datetime.datetime）需要引擎提供 resolve_import_object，否则跳过该项。
# 在解析对象前拒绝危险路径，避免模块导入本身的副作用；新旧引擎均执行此检查。
_MAKO_IMPORT_DENY_ROOTS = frozenset(
    {
        "os",
        "sys",
        "subprocess",
        "importlib",
        "imp",
        "runpy",
        "operator",
        "inspect",
        "pickle",
        "_pickle",
        "cpickle",
        "marshal",
        "shelve",
        "dill",
        "ctypes",
        "cffi",
        "pty",
        "platform",
        "pydoc",
        "code",
        "codeop",
        "builtins",
        "__builtin__",
        "gc",
        "socket",
        "shutil",
        "signal",
        "multiprocessing",
        "threading",
        "_thread",
        "mmap",
        "fcntl",
        "resource",
        "tempfile",
        "pdb",
        "bdb",
        "trace",
        "timeit",
        "ast",
        "compileall",
        "py_compile",
        "io",
        "_io",
        "http",
        "urllib",
        "ftplib",
        "smtplib",
        "xmlrpc",
        "webbrowser",
        "antigravity",
    }
)
_MAKO_IMPORT_SAFE_SUBMODULES = frozenset({"os.path"})

try:
    from bamboo_engine.template.sandbox import resolve_import_object as _resolve_mako_import

    _HAS_RESOLVE_IMPORT_OBJECT = True
except ImportError:
    _HAS_RESOLVE_IMPORT_OBJECT = False

    def _resolve_mako_import(mod_path):
        return importlib.import_module(mod_path)

    def _is_mako_class_path(mod_path):
        module_path, _, class_name = mod_path.rpartition(".")
        if not module_path:
            return False
        try:
            return isinstance(getattr(importlib.import_module(module_path), class_name), type)
        except (ImportError, AttributeError):
            return False


MAKO_SANDBOX_IMPORT_MODULES = {}
for _raw in (getattr(env, "SOPS_MAKO_IMPORT_MODULES", "") or "").split(","):
    _item = _raw.strip()
    if not _item:
        continue
    if ":" in _item:
        _mod_path, _alias = [part.strip() for part in _item.split(":", 1)]
    else:
        _mod_path = _alias = _item
    if _mod_path not in _MAKO_IMPORT_SAFE_SUBMODULES and _mod_path.split(".", 1)[0] in _MAKO_IMPORT_DENY_ROOTS:
        print("refuse dangerous mako import module: {} (alias={})".format(_mod_path, _alias))
        continue
    try:
        _resolve_mako_import(_mod_path)
    except (ImportError, AttributeError) as e:
        if not _HAS_RESOLVE_IMPORT_OBJECT and _is_mako_class_path(_mod_path):
            print(
                "skip {} in BKAPP_SOPS_MAKO_IMPORT_MODULES: class path needs resolve_import_object ({})".format(
                    _mod_path, e
                )
            )
            continue
        err = "{} module in SOPS_MAKO_IMPORT_MODULES import error: {}".format(_mod_path, e)
        print(err)
        raise ImportError(err)
    MAKO_SANDBOX_IMPORT_MODULES[_mod_path] = _alias

# 叠加引擎自身的导入策略；旧引擎没有该函数时，保留上面已过滤的导入表。
try:
    from bamboo_engine.template.sandbox import filter_import_modules as _filter_mako_import_modules
except ImportError:

    def _filter_mako_import_modules(modules):
        return modules


MAKO_SANDBOX_IMPORT_MODULES = _filter_mako_import_modules(MAKO_SANDBOX_IMPORT_MODULES)

# 渲染期注入的系统根名；不要把 ``_module`` / ``caller`` 写进 extra 名单。
MAKO_TEMPLATE_NAME_EXTRA_WHITELIST = frozenset({"_system", "_loop"})
MAKO_TEMPLATE_NAME_WHITELIST_MODE = getattr(env, "SOPS_MAKO_WHITELIST_MODE", "enforce").strip().lower()
if MAKO_TEMPLATE_NAME_WHITELIST_MODE not in {"off", "warn", "enforce"}:
    raise ValueError("BKAPP_SOPS_MAKO_WHITELIST_MODE must be off, warn or enforce")

BambooSettings.MAKO_SANDBOX_IMPORT_MODULES = MAKO_SANDBOX_IMPORT_MODULES
BambooSettings.MAKO_SANDBOX_SHIELD_WORDS = MAKO_SANDBOX_SHIELD_WORDS
BambooSettings.MAKO_TEMPLATE_NAME_WHITELIST_MODE = MAKO_TEMPLATE_NAME_WHITELIST_MODE
BambooSettings.MAKO_TEMPLATE_NAME_EXTRA_WHITELIST = MAKO_TEMPLATE_NAME_EXTRA_WHITELIST


# bamboo-engine 不会自动读取环境变量或 Django settings，需在首次渲染前显式绑定。
# PaaS V2/V3 共用此入口；默认使用 subprocess；显式配置 inprocess 可切回进程内，详见部署文档 mako_render.md。
def _mako_render_bool(name, default):
    value = os.getenv(name, default).strip().lower()
    if value not in {"0", "1", "false", "true"}:
        raise ValueError("{} must be 0/1 or false/true".format(name))
    return value in {"1", "true"}


MAKO_RENDER_BACKEND = os.getenv("BKAPP_MAKO_RENDER_BACKEND", "subprocess").strip().lower()
if MAKO_RENDER_BACKEND not in {"inprocess", "subprocess"}:
    raise ValueError("BKAPP_MAKO_RENDER_BACKEND must be inprocess or subprocess")
MAKO_RENDER_POOL_SIZE = int(os.getenv("BKAPP_MAKO_RENDER_POOL_SIZE", "4"))
MAKO_RENDER_MAX_USES = int(os.getenv("BKAPP_MAKO_RENDER_MAX_USES", "500"))
MAKO_RENDER_TIMEOUT = float(os.getenv("BKAPP_MAKO_RENDER_TIMEOUT", "30"))
MAKO_RENDER_FALLBACK_INPROCESS = _mako_render_bool("BKAPP_MAKO_RENDER_FALLBACK_INPROCESS", "0")
MAKO_RENDER_OS_HARDEN = _mako_render_bool("BKAPP_MAKO_RENDER_OS_HARDEN", "1")
# Network namespace isolation is opt-in for PaaS containers without namespace privileges.
MAKO_RENDER_NO_NETWORK = _mako_render_bool("BKAPP_MAKO_RENDER_NO_NETWORK", "0")
MAKO_RENDER_RLIMIT_CPU = int(os.getenv("BKAPP_MAKO_RENDER_RLIMIT_CPU", "30"))
MAKO_RENDER_RLIMIT_AS_MB = int(os.getenv("BKAPP_MAKO_RENDER_RLIMIT_AS_MB", "1024"))
MAKO_RENDER_ENV_SCRUB_EXTRA = [
    name.strip() for name in os.getenv("BKAPP_MAKO_RENDER_ENV_SCRUB_EXTRA", "").split(",") if name.strip()
]

BambooSettings.MAKO_RENDER_BACKEND = MAKO_RENDER_BACKEND
BambooSettings.MAKO_RENDER_POOL_SIZE = MAKO_RENDER_POOL_SIZE
BambooSettings.MAKO_RENDER_MAX_USES = MAKO_RENDER_MAX_USES
BambooSettings.MAKO_RENDER_TIMEOUT = MAKO_RENDER_TIMEOUT
BambooSettings.MAKO_RENDER_FALLBACK_INPROCESS = MAKO_RENDER_FALLBACK_INPROCESS
BambooSettings.MAKO_RENDER_OS_HARDEN = MAKO_RENDER_OS_HARDEN
BambooSettings.MAKO_RENDER_NO_NETWORK = MAKO_RENDER_NO_NETWORK
BambooSettings.MAKO_RENDER_RLIMIT_CPU = MAKO_RENDER_RLIMIT_CPU
BambooSettings.MAKO_RENDER_RLIMIT_AS_MB = MAKO_RENDER_RLIMIT_AS_MB
BambooSettings.MAKO_RENDER_ENV_SCRUB_EXTRA = MAKO_RENDER_ENV_SCRUB_EXTRA

ENABLE_EXAMPLE_COMPONENTS = False

UUID_DIGIT_STARTS_SENSITIVE = True

# engine queue setttings

# 添加通过api gateway调用的celery任务队列
API_TASK_QUEUE_NAME = "api_task_queue"
ScalableQueues.add(name=API_TASK_QUEUE_NAME)

# 添加周期任务的celery任务队列
PERIODIC_TASK_QUEUE_NAME = "periodic_task_queue"
ScalableQueues.add(name=PERIODIC_TASK_QUEUE_NAME)

# 插件网关总开关，关闭时不向 open_plugin_* 队列投递消息
PLUGIN_GATEWAY_ENABLE = env.PLUGIN_GATEWAY_ENABLE

# 插件网关独立队列
OPEN_PLUGIN_DISPATCH_QUEUE_NAME = "open_plugin_dispatch"
OPEN_PLUGIN_POLLING_QUEUE_NAME = "open_plugin_polling"
OPEN_PLUGIN_CALLBACK_QUEUE_NAME = "open_plugin_callback"
ScalableQueues.add(name=OPEN_PLUGIN_DISPATCH_QUEUE_NAME)
ScalableQueues.add(name=OPEN_PLUGIN_POLLING_QUEUE_NAME)
ScalableQueues.add(name=OPEN_PLUGIN_CALLBACK_QUEUE_NAME)

from pipeline.celery.settings import *  # noqa
from pipeline.eri.celery import queues as eri_queues  # noqa

from gcloud.contrib.cleaner import settings as cleaner_settings  # noqa
from gcloud.taskflow3.celery import settings as taskflow3_celery_settings  # noqa
from gcloud.taskflow3.domains.queues import PrepareAndStartTaskQueueResolver  # noqa

# 新统计与导出分别排队，由同一组 stats-worker 消费。保留引擎原路由供旧版本排空在途消息。
ANALYSIS_STATISTICS_QUEUE = "analysis_statistics"
CELERY_QUEUES.append(Queue(ANALYSIS_STATISTICS_QUEUE, default_exchange, routing_key=ANALYSIS_STATISTICS_QUEUE))
CELERY_ROUTES.update(
    {
        f"gcloud.analysis_statistics.{name}": {
            "queue": ANALYSIS_STATISTICS_QUEUE,
            "routing_key": ANALYSIS_STATISTICS_QUEUE,
        }
        for name in (
            "tasks.taskflowinstance_post_save_statistics_task",
            "tasks.tasktemplate_post_save_statistics_task",
            "tasks.pipeline_archive_statistics_task",
            "tasks.backfill_template_variable_statistics_task",
            "data_migrate.tasks.migrate_schedule",
        )
    }
)
TASK_TRACE_QUEUE = "task_execution_trace"
CELERY_QUEUES.append(Queue(TASK_TRACE_QUEUE, default_exchange, routing_key=TASK_TRACE_QUEUE))
CELERY_ROUTES["gcloud.analysis_statistics.tasks.report_execution_trace"] = {
    "queue": TASK_TRACE_QUEUE,
    "routing_key": TASK_TRACE_QUEUE,
}

API_TASK_QUEUE_NAME_V2 = "api"
PERIODIC_TASK_QUEUE_NAME_V2 = "periodic_task"
CELERY_QUEUES.extend(eri_queues.CELERY_QUEUES)
CELERY_QUEUES.extend(eri_queues.QueueResolver(API_TASK_QUEUE_NAME_V2).queues())
CELERY_QUEUES.extend(eri_queues.QueueResolver(PERIODIC_TASK_QUEUE_NAME_V2).queues())
CELERY_QUEUES.extend(PrepareAndStartTaskQueueResolver(API_TASK_QUEUE_NAME_V2).queues())
CELERY_QUEUES.extend(taskflow3_celery_settings.CELERY_QUEUES)
CELERY_QUEUES.extend(cleaner_settings.CELERY_QUEUES)
CELERY_QUEUES.extend(
    [
        Queue(OPEN_PLUGIN_DISPATCH_QUEUE_NAME, default_exchange, routing_key=OPEN_PLUGIN_DISPATCH_QUEUE_NAME),
        Queue(OPEN_PLUGIN_POLLING_QUEUE_NAME, default_exchange, routing_key=OPEN_PLUGIN_POLLING_QUEUE_NAME),
        Queue(OPEN_PLUGIN_CALLBACK_QUEUE_NAME, default_exchange, routing_key=OPEN_PLUGIN_CALLBACK_QUEUE_NAME),
    ]
)

CELERYBEAT_SCHEDULE = locals().get("CELERYBEAT_SCHEDULE", {})
CELERYBEAT_SCHEDULE.update(
    {
        "review_child_callbacks": {
            "task": "gcloud.taskflow3.celery.tasks.review_child_callbacks",
            "schedule": 60.0,
            "options": {
                "queue": taskflow3_celery_settings.CHILD_EVENT_QUEUE,
                "routing_key": taskflow3_celery_settings.CHILD_EVENT_QUEUE,
            },
        },
        "sweep_expired_plugin_gateway_runs": {
            "task": "gcloud.plugin_gateway.tasks.sweep_expired_plugin_gateway_runs",
            "schedule": 60.0,
            "options": {"queue": OPEN_PLUGIN_POLLING_QUEUE_NAME},
            # 保留条目，让 DatabaseScheduler 同步停用数据库中已有的周期任务。
            "enabled": PLUGIN_GATEWAY_ENABLE and env.ENABLE_PLUGIN_GATEWAY_SWEEP,
        },
    }
)

CELERY_ROUTES.update({"gcloud.clocked_task.tasks.clocked_task_start": PIPELINE_ADDITIONAL_PRIORITY_ROUTING})

# CELERY与RabbitMQ增加60秒心跳设置项
BROKER_HEARTBEAT = 60
BROKER_POOL_LIMIT = env.CELERY_BROKER_POOL_LIMIT

# 多租户和单租户统一使用 BK_ADMIN_USERNAME（已在 env.py 根据模式设置默认值）
SYSTEM_USE_API_ACCOUNT = env.BK_ADMIN_USERNAME

# VER settings
ver_settings = importlib.import_module("config.sites.%s.ver_settings" % OPEN_VER)
for _setting in dir(ver_settings):
    if _setting.upper() == _setting:
        locals()[_setting] = getattr(ver_settings, _setting)

# 若用户通过环境变量配置了 BKAPP_CALLBACK_KEY，则覆盖 ver_settings 中的默认值；
# 生产和预发布必须显式配置；测试和本地开发从 SECRET_KEY 派生，不再使用源码中的公开密钥。
if env.BKAPP_CALLBACK_KEY:
    try:
        CALLBACK_KEY = urlsafe_b64decode(env.BKAPP_CALLBACK_KEY.encode("utf-8"))
    except Exception:
        raise Exception("BKAPP_CALLBACK_KEY must be a URL-safe base64 Fernet key")
    if len(CALLBACK_KEY) != 32:
        raise Exception("BKAPP_CALLBACK_KEY must decode to 32 bytes")
    CALLBACK_KEY = env.BKAPP_CALLBACK_KEY.encode("utf-8")
elif IS_RUNNING_TESTS or (
    os.getenv("BKPAAS_ENVIRONMENT") not in ("prod", "stag")
    and os.getenv("BK_ENV", "development") not in ("production", "testing")
):
    CALLBACK_KEY = urlsafe_b64encode(sha256(SECRET_KEY.encode("utf-8")).digest())
else:
    raise Exception("BKAPP_CALLBACK_KEY is required outside local development and tests")

# Fernet 外壳自带签发时间。等待类节点的等待时长没有统一上限，默认 0 表示不限制；
# 配置正整数（秒）后，超过该时长的回调地址会被拒绝。
NODE_CALLBACK_TOKEN_TTL = int(os.getenv("BKAPP_NODE_CALLBACK_TOKEN_TTL", "0")) or None

# version log config
VERSION_LOG = {"FILE_TIME_FORMAT": "%Y-%m-%d", "LATEST_VERSION_INFORM": True, "LANGUAGE_MAPPINGS": {"en": "en"}}

# migrate api token
MIGRATE_TOKEN = env.MIGRATE_TOKEN

# keywords to shield in node log
LOG_SHIELDING_KEYWORDS = SECRET_KEY + "," + env.BKAPP_LOG_SHIELDING_KEYWORDS
LOG_SHIELDING_KEYWORDS = LOG_SHIELDING_KEYWORDS.strip().strip(",").split(",") if LOG_SHIELDING_KEYWORDS else []
if IAM_V3_APP_SECRET and IAM_V3_APP_SECRET not in LOG_SHIELDING_KEYWORDS:
    LOG_SHIELDING_KEYWORDS.append(IAM_V3_APP_SECRET)

# variable key blacklist
VARIABLE_KEY_BLACKLIST = env.VARIABLE_KEY_BLACKLIST.strip().strip(",").split(",") if env.VARIABLE_KEY_BLACKLIST else []

AUTO_UPDATE_VARIABLE_MODELS = os.getenv("BKAPP_AUTO_UPDATE_VARIABLE_MODELS", "1") == "1"
AUTO_UPDATE_COMPONENT_MODELS = os.getenv("BKAPP_AUTO_UPDATE_COMPONENT_MODELS", "1") == "1"

PAGE_NOT_FOUND_URL_KEY = "page_not_found"
BLUEAPPS_SPECIFIC_REDIRECT_KEY = "page_not_found"

# 自定义插件和变量Exception类型
PLUGIN_SPECIFIC_EXCEPTIONS = (ApiRequestError,)
VARIABLE_SPECIFIC_EXCEPTIONS = (ApiRequestError,)


# SaaS统一日志配置
def logging_addition_settings(logging_dict: dict, environment="prod"):
    # formatters
    logging_dict["formatters"]["light"] = {"format": "%(message)s"}
    logging_dict["formatters"]["engine"] = {"format": "[%(asctime)s][%(levelname)s] %(message)s"}

    # handlers
    logging_dict["handlers"]["pipeline_engine_context"] = {
        "class": "pipeline.log.handlers.EngineContextLogHandler",
        "formatter": "light",
    }

    logging_dict["handlers"]["bamboo_engine_context"] = {
        "class": "pipeline.eri.log.EngineContextLogHandler",
        "formatter": "engine",
    }

    logging_dict["handlers"]["engine"] = {
        "class": "pipeline.log.handlers.EngineLogHandler",
        "formatter": "light",
    }

    logging_dict["handlers"]["pipeline_eri"] = {
        "class": "pipeline.eri.log.ERINodeLogHandler",
        "formatter": "engine",
    }

    for handler, handler_config in logging_dict["handlers"].items():
        if handler in ["root", "component", "mysql", "celery", "blueapps"]:
            handler_config["maxBytes"] = 1024 * 1024 * 30

    # loggers
    logging_dict["loggers"]["iam"] = {
        "handlers": ["component"],
        "level": "INFO" if environment == "prod" else "DEBUG",
        "propagate": True,
    }

    logging_dict["loggers"]["component"] = {
        "handlers": ["component", "pipeline_engine_context", "bamboo_engine_context"],
        "level": "DEBUG",
        "propagate": True,
    }

    logging_dict["loggers"]["root"] = {
        "handlers": ["root", "pipeline_engine_context", "bamboo_engine_context"],
        "level": "INFO",
        "propagate": True,
    }

    logging_dict["loggers"]["pipeline.logging"] = {
        "handlers": ["engine"],
        "level": "INFO",
        "propagate": True,
    }

    logging_dict["loggers"]["pipeline"] = {"handlers": ["root"], "level": "INFO", "propagate": True}

    logging_dict["loggers"]["pipeline.eri.log"] = {"handlers": ["pipeline_eri"], "level": "INFO", "propagate": True}

    logging_dict["loggers"]["bamboo_engine"] = {
        "handlers": ["root", "bamboo_engine_context"],
        "level": "INFO",
        "propagate": True,
    }

    logging_dict["loggers"]["pipeline_engine"] = {
        "handlers": ["root", "pipeline_engine_context"],
        "level": "INFO",
        "propagate": True,
    }

    logging_dict["loggers"]["bk-monitor-report"] = {
        "handlers": ["root"],
        "level": "INFO",
        "propagate": True,
    }

    # 对于不开启数据库日志记录的情况，进行统一处理
    if env.NODE_LOG_DATA_SOURCE != "DATABASE":
        for logger_config in logging_dict["loggers"].values():
            logger_config["handlers"] = [
                handler
                for handler in logger_config["handlers"]
                if handler not in ["pipeline_engine_context", "bamboo_engine_context", "pipeline_eri"]
            ]
            if not logger_config["handlers"]:
                logger_config["handlers"] = ["root"]

    def handler_filter_injection(filters: list):
        for _, handler in logging_dict["handlers"].items():
            handler.setdefault("filters", []).extend(filters)

    logging_dict.setdefault("filters", {}).update(
        {"bamboo_engine_node_info_filter": {"()": "gcloud.core.logging.BambooEngineNodeInfoFilter"}}
    )
    handler_filter_injection(["bamboo_engine_node_info_filter"])

    # 日志中添加trace_id
    if env.ENABLE_OTEL_TRACE:
        trace_format = (
            "[trace_id]: %(otelTraceID)s [span_id]: %(otelSpanID)s [resource.service.name]: %(otelServiceName)s"
        )
    else:
        logging_dict.setdefault("filters", {}).update(
            {"trace_id_inject_filter": {"()": "gcloud.core.logging.TraceIDInjectFilter"}}
        )
        handler_filter_injection(["trace_id_inject_filter"])
        trace_format = "[trace_id]: %(trace_id)s"
    inject_logging_trace_info(logging_dict, ("verbose",), trace_format)


def monitor_report_config():
    boot_cmd = " ".join(sys.argv)
    if "celery worker" in boot_cmd:
        try:
            q_conf_index = sys.argv.index("-Q")
        except ValueError as e:
            sys.stdout.write(
                "[!]can't found -Q option in command: %s, skip celery monitor report config: %s\n" % (boot_cmd, e)
            )
            return

        try:
            queues = sys.argv[q_conf_index + 1]
        except IndexError as e:
            sys.stdout.write(
                "[!]can't found -Q value in command: %s, skip celery monitor report config: %s\n" % (boot_cmd, e)
            )
            return

        # 只对存在以下队列的情况进行上报
        monitor_queues = ["er_execute", "er_schedule", "timeout_node"]
        if not any([monitor_queue in queues for monitor_queue in monitor_queues]):
            sys.stdout.write("[!]can't found er queue in command: %s, skip celery monitor report config\n" % boot_cmd)
            return

        from bk_monitor_report import MonitorReporter  # noqa
        from bk_monitor_report.contrib.celery import MonitorReportStep  # noqa
        from blueapps.core.celery import celery_app  # noqa

        reporter = MonitorReporter(
            data_id=env.BK_MONITOR_REPORT_DATA_ID,  # 监控 Data ID
            access_token=env.BK_MONITOR_REPORT_ACCESS_TOKEN,  # 自定义上报 Token
            target=env.BK_MONITOR_REPORT_TARGET,  # 上报唯一标志符
            url=env.BK_MONITOR_REPORT_URL,  # 上报地址
            report_interval=env.BK_MONITOR_REPORT_INTERVAL,  # 上报周期，秒
            chunk_size=env.BK_MONITOR_REPORT_CHUNK_SIZE,  # 上报指标分块大小
        )

        # 针对多进程worker需要做特殊梳理，在worker进程中进行reporter start
        prefork_config_check = [("-P", "-P prefork"), ("--pool", "--pool=prefork")]
        if any([config[0] in boot_cmd and config[1] not in boot_cmd for config in prefork_config_check]):
            MonitorReportStep.setup_reporter(reporter)
            celery_app.steps["worker"].add(MonitorReportStep)
        else:
            from celery.signals import worker_process_init  # noqa

            worker_process_init.connect(reporter.start, weak=False)

    elif "gunicorn wsgi" or "node_timeout_process" in boot_cmd:
        from bk_monitor_report import MonitorReporter  # noqa

        reporter = MonitorReporter(
            data_id=env.BK_MONITOR_REPORT_DATA_ID,  # 监控 Data ID
            access_token=env.BK_MONITOR_REPORT_ACCESS_TOKEN,  # 自定义上报 Token
            target=env.BK_MONITOR_REPORT_TARGET,  # 上报唯一标志符
            url=env.BK_MONITOR_REPORT_URL,  # 上报地址
            report_interval=env.BK_MONITOR_REPORT_INTERVAL,  # 上报周期，秒
            chunk_size=env.BK_MONITOR_REPORT_CHUNK_SIZE,  # 上报指标分块大小
        )
        reporter.start()

    else:
        sys.stdout.write("[!]unknown boot cmd: %s, skip monitor report config\n" % boot_cmd)


# 自定义上报监控配置
if env.BK_MONITOR_REPORT_ENABLE:
    monitor_report_config()

CELERY_SEND_EVENTS = env.CELERY_SEND_EVENTS

ENABLE_OTEL_TRACE = env.ENABLE_OTEL_TRACE

# 独立于技术诊断 Trace，可指定工时统计专用的 OTLP gRPC 应用。
TASK_EXECUTION_TRACE_ENABLED = os.getenv("BKAPP_TASK_EXECUTION_TRACE_ENABLED", "0") == "1"
TASK_TRACE_ENDPOINT = os.getenv("BKAPP_TASK_TRACE_ENDPOINT", "")
TASK_TRACE_AGENT_APPS = dict(
    (app.strip(), agent.strip())
    for pair in os.getenv("BKAPP_TASK_TRACE_AGENT_APPS", "").split(",")
    for app, _, agent in [pair.partition("=")]
    if app.strip() and agent.strip()
)
TASK_TRACE_AGENT_PLUGINS = {
    code.strip() for code in os.getenv("BKAPP_TASK_TRACE_AGENT_PLUGINS", "").split(",") if code.strip()
}
TASK_TRACE_AGENT_PLUGIN_PREFIXES = tuple(
    prefix.strip()
    for prefix in os.getenv("BKAPP_TASK_TRACE_AGENT_PLUGIN_PREFIXES", "aidev-").split(",")
    if prefix.strip()
)


BK_APP_OTEL_INSTRUMENT_DB_API = env.BK_APP_OTEL_INSTRUMENT_DB_API

# 系统访问地址
BK_SOPS_HOST = env.BK_SOPS_HOST

# REDIS 过期时间节点池 KEY
EXECUTING_NODE_POOL = "sops_executing_node_pool"

# 节点超时最长配置时间
MAX_NODE_EXECUTE_TIMEOUT = 60 * 60 * 24

# 蓝鲸插件开发地址
BK_PLUGIN_DEVELOP_URL = env.BK_PLUGIN_DEVELOP_URL

# 蓝鲸插件授权过滤 APP
PLUGIN_DISTRIBUTOR_NAME = env.PLUGIN_DISTRIBUTOR_NAME or APP_CODE

# IAM APIGW 地址
BK_IAM_APIGATEWAY_STAGE = os.getenv("BK_IAM_APIGATEWAY_STAGE", "prod")
BK_IAM_APIGATEWAY_URL = env.BK_APIGW_URL_TMPL.format(api_name="bk-iam").rstrip("/") + "/"
BK_IAM_APIGATEWAY_URL = urljoin(BK_IAM_APIGATEWAY_URL, BK_IAM_APIGATEWAY_STAGE)
IAM_V3_INNER_HOST = os.getenv("BK_IAM_V3_INNER_HOST") or os.getenv("BK_IAM_HOST", "")
# 多租户 V3 通过权限中心网关传递租户。单租户继续兼容 7.2 的 IAM 直连及 ESB。
IAM_V3_GATEWAY = env.BK_IAM_APIGW_HOST
if not IAM_V3_GATEWAY and (env.ENABLE_MULTI_TENANT_MODE or not (IAM_V3_INNER_HOST and BK_PAAS_ESB_HOST)):
    IAM_V3_GATEWAY = BK_IAM_APIGATEWAY_URL

# 节点日志持久化时间
LOG_PERSISTENT_DAYS = env.BK_NODE_LOG_PERSISTENT_DAYS

# 启动节点日志数据源拉取
NODE_LOG_DATA_SOURCE = env.NODE_LOG_DATA_SOURCE
NODE_LOG_DATA_SOURCE_CONFIG = env.NODE_LOG_DATA_SOURCE_CONFIG
PAASV3_APIGW_API_TOKEN = env.PAASV3_APIGW_API_TOKEN

# requests请求尝试重试次数
REQUEST_RETRY_NUMBER = env.REQUEST_RETRY_NUMBER

# 节点自动重试间隔上限（秒）
TASKFLOW_NODE_AUTO_RETRY_MAX_INTERVAL = env.TASKFLOW_NODE_AUTO_RETRY_MAX_INTERVAL

# 请求默认重定向配置
NEED_HTTP_REDIRECT = env.NEED_HTTP_REDIRECT
DEFAULT_REDIRECT_HOST = env.DEFAULT_REDIRECT_HOST
REDIRECT_HOSTS = env.REDIRECT_HOSTS.split(",") if env.REDIRECT_HOSTS else []
NOT_REDIRECT_HOSTS = env.NOT_REDIRECT_HOSTS.split(",") if env.NOT_REDIRECT_HOSTS else []

# 数据清理相关
EXPIRED_TASK_CLEAN = env.EXPIRED_TASK_CLEAN
EXPIRED_TASK_CLEAN_NUM_LIMIT = env.EXPIRED_TASK_CLEAN_NUM_LIMIT
TASK_EXPIRED_MONTH = env.TASK_EXPIRED_MONTH
MAX_EXPIRED_SESSION_CLEAN_NUM = env.MAX_EXPIRED_SESSION_CLEAN_NUM
EXPIRED_SESSION_CLEAN_CRON = env.EXPIRED_SESSION_CLEAN_CRON

# V2引擎任务清理配置
ENABLE_CLEAN_EXPIRED_V2_TASK = env.ENABLE_CLEAN_EXPIRED_V2_TASK
CLEAN_EXPIRED_V2_TASK_CRON = env.CLEAN_EXPIRED_V2_TASK_CRON
V2_TASK_VALIDITY_DAY = env.V2_TASK_VALIDITY_DAY
CLEAN_EXPIRED_V2_TASK_BATCH_NUM = env.CLEAN_EXPIRED_V2_TASK_BATCH_NUM
CLEAN_EXPIRED_V2_TASK_NODE_BATCH_NUM = env.CLEAN_EXPIRED_V2_TASK_NODE_BATCH_NUM
CLEAN_EXPIRED_V2_TASK_INSTANCE = env.CLEAN_EXPIRED_V2_TASK_INSTANCE
CLEAN_EXPIRED_V2_TASK_CREATE_METHODS = env.CLEAN_EXPIRED_V2_TASK_CREATE_METHODS
CLEAN_EXPIRED_V2_TASK_PROJECTS = env.CLEAN_EXPIRED_V2_TASK_PROJECTS
ENABLE_ARCHIVE_EXPIRED_V2_TASK = env.ENABLE_ARCHIVE_EXPIRED_V2_TASK
ARCHIVE_EXPIRED_V2_TASK_CRON = env.ARCHIVE_EXPIRED_V2_TASK_CRON
ARCHIVE_EXPIRED_V2_TASK_BATCH_NUM = env.ARCHIVE_EXPIRED_V2_TASK_BATCH_NUM

# 流程卡住治理（诊断检测打底 M1）
# PIPELINE_DIAGNOSTICS_* 由 bamboo-pipeline diagnostics 的 conf.py 读取（getattr(settings, "PIPELINE_DIAGNOSTICS_<NAME>")）。
PIPELINE_DIAGNOSTICS_SCAN_ENABLED = env.DIAGNOSTICS_SCAN_ENABLED
DIAGNOSTICS_DETECTION_ENABLED = env.DIAGNOSTICS_DETECTION_ENABLED
DIAGNOSTICS_SCANNERS = env.DIAGNOSTICS_SCANNERS
DIAGNOSTICS_SUPPLEMENT_SCAN_ENABLED = env.DIAGNOSTICS_SUPPLEMENT_SCAN_ENABLED
DIAGNOSTICS_OBSERVABILITY_MODE = env.DIAGNOSTICS_OBSERVABILITY_MODE
PIPELINE_DIAGNOSTICS_EVENT_ENABLED = env.DIAGNOSTICS_EVENT_ENABLED
PIPELINE_DIAGNOSTICS_ALERT_ENABLED = env.DIAGNOSTICS_ALERT_ENABLED
PIPELINE_DIAGNOSTICS_APPLY_ENABLED = env.DIAGNOSTICS_APPLY_ENABLED
DIAGNOSTICS_MANUAL_APPLY_ENABLED = env.DIAGNOSTICS_MANUAL_APPLY_ENABLED
PIPELINE_DIAGNOSTICS_STALL_THRESHOLD_SECONDS = env.DIAGNOSTICS_STALL_THRESHOLD_SECONDS
PIPELINE_DIAGNOSTICS_SCAN_BATCH = env.DIAGNOSTICS_SCAN_BATCH
PIPELINE_DIAGNOSTICS_SCAN_MAX_SILENT_SECONDS = env.DIAGNOSTICS_SCAN_MAX_SILENT_SECONDS
PIPELINE_DIAGNOSTICS_SECOND_CONFIRM_SECONDS = env.DIAGNOSTICS_SECOND_CONFIRM_SECONDS
# bk-sops 侧周期任务调度与补充扫描
DIAGNOSTICS_SCAN_CRON = env.DIAGNOSTICS_SCAN_CRON
DIAGNOSTICS_CLEANUP_CRON = env.DIAGNOSTICS_CLEANUP_CRON
DIAGNOSTICS_SUPPLEMENT_BATCH = env.DIAGNOSTICS_SUPPLEMENT_BATCH
DIAGNOSTICS_SUPPLEMENT_MIN_RUNNING_SECONDS = env.DIAGNOSTICS_SUPPLEMENT_MIN_RUNNING_SECONDS
DIAGNOSTICS_SUPPLEMENT_MAX_RUNNING_SECONDS = env.DIAGNOSTICS_SUPPLEMENT_MAX_RUNNING_SECONDS
DIAGNOSTICS_SUPPLEMENT_CLOSE_BATCH = env.DIAGNOSTICS_SUPPLEMENT_CLOSE_BATCH
# 流程卡住治理三期 P3-1（检测全覆盖）
PIPELINE_DIAGNOSTICS_WINDOW_SCAN_ENABLED = env.DIAGNOSTICS_WINDOW_SCAN_ENABLED
PIPELINE_DIAGNOSTICS_WINDOW_TIERS = env.DIAGNOSTICS_WINDOW_TIERS
PIPELINE_DIAGNOSTICS_WINDOW_MAX_ROOTS = env.DIAGNOSTICS_WINDOW_MAX_ROOTS
PIPELINE_DIAGNOSTICS_SIGNATURE_SCAN_ENABLED = env.DIAGNOSTICS_SIGNATURE_SCAN_ENABLED
PIPELINE_DIAGNOSTICS_SYNC_ADVANCE_ENABLED = env.DIAGNOSTICS_SYNC_ADVANCE_ENABLED
PIPELINE_DIAGNOSTICS_SIGNATURE_FAST_THRESHOLD_SECONDS = env.DIAGNOSTICS_SIGNATURE_FAST_THRESHOLD_SECONDS
PIPELINE_DIAGNOSTICS_SIGNATURE_SLOW_THRESHOLD_SECONDS = env.DIAGNOSTICS_SIGNATURE_SLOW_THRESHOLD_SECONDS
PIPELINE_DIAGNOSTICS_POLL_EXCLUDE_CODES = env.DIAGNOSTICS_POLL_EXCLUDE_CODES
PIPELINE_DIAGNOSTICS_POLL_WAIT_RESOLVER = "gcloud.contrib.admin.diagnostics.timer_wait.is_waiting_for_timer"
PIPELINE_DIAGNOSTICS_CALLBACK_SCAN_ENABLED = env.DIAGNOSTICS_CALLBACK_SCAN_ENABLED
PIPELINE_DIAGNOSTICS_CALLBACK_CONFIRM_SECONDS = env.DIAGNOSTICS_CALLBACK_CONFIRM_SECONDS
DIAGNOSTICS_SIGNATURE_SCAN_CRON = env.DIAGNOSTICS_SIGNATURE_SCAN_CRON
DIAGNOSTICS_CALLBACK_SCAN_INTERVAL = env.DIAGNOSTICS_CALLBACK_SCAN_INTERVAL
# 流程卡住治理三期 P3-2（引擎门禁）：bamboo-engine 只读 BambooSettings，不读 Django settings
PIPELINE_FENCE_EMIT_ENABLED = env.PIPELINE_FENCE_EMIT_ENABLED
PIPELINE_FENCE_ENFORCE = env.PIPELINE_FENCE_ENFORCE
PIPELINE_FENCE_MODE = env.PIPELINE_FENCE_MODE
BambooSettings.FENCE_EMIT_ENABLED = PIPELINE_FENCE_EMIT_ENABLED
BambooSettings.FENCE_ENFORCE = PIPELINE_FENCE_ENFORCE
BambooSettings.SYNC_ADVANCE_CHECKPOINT_ENABLED = env.PIPELINE_SYNC_ADVANCE_CHECKPOINT_ENABLED
# 流程卡住治理三期 P3-3（恢复台账与人工重放）
PIPELINE_DIAGNOSTICS_RECOVERY_ENABLED = env.DIAGNOSTICS_RECOVERY_ENABLED
DIAGNOSTICS_RECOVERY_POLICY = env.DIAGNOSTICS_RECOVERY_POLICY
PIPELINE_DIAGNOSTICS_RECOVERY_SETTLE_SECONDS = env.DIAGNOSTICS_RECOVERY_SETTLE_SECONDS
DIAGNOSTICS_RECOVERY_CRON = env.DIAGNOSTICS_RECOVERY_CRON
# 流程卡住治理三期 P3-4（自动重放灰度）：引擎按点分路径调用范围判定函数，项目白名单由它读取
PIPELINE_DIAGNOSTICS_RECOVERY_MODE = env.DIAGNOSTICS_RECOVERY_MODE
PIPELINE_DIAGNOSTICS_AUTO_REPLAY_TYPES = env.DIAGNOSTICS_AUTO_REPLAY_TYPES
PIPELINE_DIAGNOSTICS_RECOVERY_SCOPE_RESOLVER = "gcloud.contrib.admin.diagnostics.recovery_scope.in_recovery_scope"
DIAGNOSTICS_RECOVERY_PROJECT_IDS = env.DIAGNOSTICS_RECOVERY_PROJECT_IDS

# 是否启动swagger ui
ENABLE_SWAGGER_UI = env.ENABLE_SWAGGER_UI

# 流程最高嵌套层数
TEMPLATE_MAX_RECURSIVE_NUMBER = env.TEMPLATE_MAX_RECURSIVE_NUMBER

# 节点历史最大执行记录数
MAX_RECORDED_NODE_EXECUTION_TIMES = env.MAX_RECORDED_NODE_EXECUTION_TIMES

# 节点最大执行时间限制（需要插件实现中进行主动失败）
WITHOUT_NODE_MAX_EXECUTION_DAYS_TAG = env.WITHOUT_NODE_MAX_EXECUTION_DAYS_TAG
NODE_MAX_EXECUTION_DAYS = env.NODE_MAX_EXECUTION_DAYS


# engine admin permission settings
def check_engine_admin_permission(request, *args, **kwargs):
    return request.user.is_superuser


PIPELINE_ENGINE_ADMIN_API_PERMISSION = "config.default.check_engine_admin_permission"

TASK_STATUS_DISPLAY_VERSION = env.TASK_STATUS_DISPLAY_VERSION


BKCRYPTO = {
    "ASYMMETRIC_CIPHERS": {
        "default": {
            "get_key_config": "gcloud.utils.crypto.get_default_asymmetric_key_config",
            "cipher_options": {
                bkcrypto_constants.AsymmetricCipherType.RSA.value: RSAAsymmetricOptions(
                    padding=bkcrypto_constants.RSACipherPadding.PKCS1_v1_5
                )
            },
        },
    },
    "SYMMETRIC_CIPHERS": {"default": {"get_key_config": "gcloud.utils.crypto.get_default_symmetric_key_config"}},
}

# 启用框架内置数据加密
BLUEAPPS_ENABLE_DB_ENCRYPTION = True
# 复用已有的 default 对称加密实例
BKCRYPTO["SYMMETRIC_CIPHERS"]["blueapps"] = BKCRYPTO["SYMMETRIC_CIPHERS"]["default"]


# 加密
if env.BKPAAS_BK_CRYPTO_TYPE == "SHANGMI":
    BKCRYPTO_ASYMMETRIC_CIPHER_TYPE = bkcrypto_constants.AsymmetricCipherType.SM2.value
    BKCRYPTO.update(
        {
            "ASYMMETRIC_CIPHER_TYPE": BKCRYPTO_ASYMMETRIC_CIPHER_TYPE,
            "SYMMETRIC_CIPHER_TYPE": bkcrypto_constants.SymmetricCipherType.SM4.value,
        }
    )
else:
    BKCRYPTO_ASYMMETRIC_CIPHER_TYPE = bkcrypto_constants.AsymmetricCipherType.RSA.value
    BKCRYPTO.update(
        {
            "ASYMMETRIC_CIPHER_TYPE": BKCRYPTO_ASYMMETRIC_CIPHER_TYPE,
            "SYMMETRIC_CIPHER_TYPE": bkcrypto_constants.SymmetricCipherType.AES.value,
        }
    )

# 任务列表过滤失败任务最大天数
TASK_LIST_STATUS_FILTER_DAYS = env.BKAPP_TASK_LIST_STATUS_FILTER_DAYS

# 我的动态过滤任务最大天数
MY_DYNAMIC_LIST_FILTER_DAYS = env.BKAPP_MY_DYNAMIC_LIST_FILTER_DAYS

# 第三方插件特殊轮询时间配置
REMOTE_PLUGIN_FIX_INTERVAL_CODES = env.REMOTE_PLUGIN_FIX_INTERVAL_CODES
REMOTE_PLUGIN_FIX_INTERVAL = env.REMOTE_PLUGIN_FIX_INTERVAL

# 通知中心
BK_NOTICE = {"BK_API_URL_TMPL": env.BK_APIGW_URL_TMPL or ""}

# 周期任务自动关闭扫描频率
PERIODIC_TASK_REMINDER_TIME = env.PERIODIC_TASK_REMINDER_TIME

# 发送周期任务消息通知开关(默认关)
PERIODIC_TASK_REMINDER_SWITCH = env.PERIODIC_TASK_REMINDER_SWITCH

# 周期任务自动关闭扫描周期
PERIODIC_TASK_REMINDER_SCAN_CRON = env.PERIODIC_TASK_REMINDER_SCAN_CRON

# 周期任务消息通知类型
PERIODIC_TASK_REMINDER_NOTIFY_TYPE = env.PERIODIC_TASK_REMINDER_NOTIFY_TYPE

# 周期任务最短时间间隔
PERIODIC_TASK_SHORTEST_TIME = env.PERIODIC_TASK_SHORTEST_TIME
# 周期任务迭代次数
PERIODIC_TASK_ITERATION = env.PERIODIC_TASK_ITERATION

# 支持限制接口的 app
ALLOWED_LIMITED_API_APPS = env.ALLOWED_LIMITED_API_APPS

# 自动化测试辅助接口配置
AUTO_TEST_ENABLE = env.AUTO_TEST_ENABLE
AUTO_TEST_SECRET_KEY = env.AUTO_TEST_SECRET_KEY
AUTO_TEST_TOKEN_MAX_EXPIRE_SECONDS = env.AUTO_TEST_TOKEN_MAX_EXPIRE_SECONDS

# 报错联系助手链接
MESSAGE_HELPER_URL = env.MESSAGE_HELPER_URL

# bk_audit
ENABLE_BK_AUDIT = True if env.BK_AUDIT_DATA_TOKEN else False
BK_AUDIT_DELEGATED_OPERATOR_APPS = env.BK_AUDIT_DELEGATED_OPERATOR_APPS
BK_AUDIT_SETTINGS = {
    "log_queue_limit": 50000,
    "exporters": ["bk_audit.contrib.opentelemetry.exporters.OTLogExporter"],
    "service_name_handler": "bk_audit.contrib.opentelemetry.utils.ServiceNameHandler",
    "ot_endpoint": env.BK_AUDIT_ENDPOINT,
    "bk_data_token": env.BK_AUDIT_DATA_TOKEN,
}


# 自定义 Broker
if "BKAPP_SOPS_BROKER_URL" in os.environ:
    BROKER_URL = os.getenv("BKAPP_SOPS_BROKER_URL")
    print(f"BROKER_URL: {BROKER_URL}")

# bk_chat通知渠道
ENABLE_BK_CHAT_CHANNEL = env.ENABLE_BK_CHAT_CHANNEL
# bk_chat路由
BK_CHAT_API_ENTRY = env.BK_CHAT_API_ENTRY
# bk_chat通知渠道过滤app
BK_CHAT_APP_CODE = env.BK_CHAT_APP_CODE
BK_CHAT_APP_SECRET_KEY = env.BK_CHAT_APP_SECRET_KEY


# 流程商店
ENABLE_TEMPLATE_MARKET = env.ENABLE_TEMPLATE_MARKET
# 流程商店 API 地址
TEMPLATE_MARKET_API_URL = env.TEMPLATE_MARKET_API_URL
# 模板市场路由
TEMPLATE_MARKET_HOST = env.TEMPLATE_MARKET_HOST
# 模板市场文档路由
TEMPLATE_MARKET_DOC_URL = env.TEMPLATE_MARKET_DOC_URL

# 统计信息清理配置
CLEAN_EXPIRED_STATISTICS_CRON = env.CLEAN_EXPIRED_STATISTICS_CRON
CLEAN_EXPIRED_V2_TASK_DATA_CONFIG = env.CLEAN_EXPIRED_V2_TASK_DATA_CONFIG
ARCHIVE_EXPIRED_V2_TASK_DATA_CONFIG = env.ARCHIVE_EXPIRED_V2_TASK_DATA_CONFIG
CLEAR_STATISTICS_INFO_CONFIG = env.CLEAR_STATISTICS_INFO_CONFIG

# 多租户相关配置
ENABLE_MULTI_TENANT_MODE = env.ENABLE_MULTI_TENANT_MODE
IS_GLOBAL_TENANT = True

# 允许的HTTP插件域名
ENABLE_HTTP_PLUGIN_DOMAINS_CHECK = env.ENABLE_HTTP_PLUGIN_DOMAINS_CHECK
ALLOWED_HTTP_PLUGIN_DOMAINS = env.ALLOWED_HTTP_PLUGIN_DOMAINS
HTTP_PLUGIN_VERIFY_SSL = env.HTTP_PLUGIN_VERIFY_SSL
HTTP_PLUGIN_MAX_REDIRECTS = env.HTTP_PLUGIN_MAX_REDIRECTS
ENABLE_OUTBOUND_CALLBACK_DOMAINS_CHECK = env.ENABLE_OUTBOUND_CALLBACK_DOMAINS_CHECK
ALLOWED_OUTBOUND_CALLBACK_DOMAINS = env.ALLOWED_OUTBOUND_CALLBACK_DOMAINS
ALLOW_OUTBOUND_CALLBACK_PRIVATE_IP = env.ALLOW_OUTBOUND_CALLBACK_PRIVATE_IP
ALLOWED_AI_NOTIFY_WEBHOOK_DOMAINS = env.ALLOWED_AI_NOTIFY_WEBHOOK_DOMAINS


# 定义一个补丁来兼容 MySQL 5.7
class PatchFeatures:
    @cached_property
    def minimum_database_version(self):
        if self.connection.mysql_is_mariadb:
            return (10, 4)
        else:
            return (5, 7)


# 将补丁应用到 DatabaseFeatures 中
DatabaseFeatures.minimum_database_version = PatchFeatures.minimum_database_version

SECURE_SSL_REDIRECT = False
SCHEME_HTTPS = "https"
SCHEME_HTTP = "http"
BKPAAS_BK_DOMAIN = env.BKPAAS_BK_DOMAIN
CSRF_TRUSTED_ORIGINS = [f"{SCHEME_HTTPS}://*.{BKPAAS_BK_DOMAIN}", f"{SCHEME_HTTP}://*.{BKPAAS_BK_DOMAIN}"]
BK_DATA_REPORT_API_URL = env.BK_DATA_REPORT_API_URL

# webhook配置
MAX_WEBHOOK_RETRY_TIMES = env.MAX_WEBHOOK_RETRY_TIMES
MAX_WEBHOOK_RETRY_INTERVAL = env.MAX_WEBHOOK_RETRY_INTERVAL
MAX_WEBHOOK_TIMEOUT = env.MAX_WEBHOOK_TIMEOUT

SYNC_APIGW_MCP_SERVERS = env.SYNC_APIGW_MCP_SERVERS

# APIGW MCP app_code前缀配置
APIGW_MCP_APP_CODE_PREFIX = env.APIGW_MCP_APP_CODE_PREFIX

# APIGW MCP Server ID HTTP Header 配置
APIGW_MCP_SERVER_ID_HEADER = env.APIGW_MCP_SERVER_ID_HEADER

# 监控策略分页大小
MONITOR_PAGE_SIZE = env.MONITOR_PAGE_SIZE
