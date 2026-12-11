import functools
import logging

from . import env
from .conf import PLUGIN_CLIENT_LOGGER
from .utils import dump_masked, handle_plain_message

logger = logging.getLogger(PLUGIN_CLIENT_LOGGER)

MAX_RESPONSE_LOG_LENGTH = 1000


def _response_summary(response):
    """响应体只保留截断后的文本，避免把整份响应（可能含凭据字段）写进日志。"""
    content = getattr(response, "text", "")
    if not isinstance(content, str):
        return ""
    if len(content) > MAX_RESPONSE_LOG_LENGTH:
        content = "{}...(truncated, length={})".format(content[:MAX_RESPONSE_LOG_LENGTH], len(content))
    return handle_plain_message(content)


def data_parser(func):
    """用于解析插件服务应用标准格式接口返回数据"""

    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        try:
            result = func(*args, **kwargs)
        except Exception as e:
            context = dump_masked({"params": args, "kwargs": kwargs})
            message = f"plugin client request {func.__name__} error: {e}, with params and kwargs: {context}."
            return False, {"message": message}
        if not result.get("result"):
            logger.error(f"{func.__name__} request error: {result.get('message')}")
            data = {"message": result.get("message")}
            if "trace_id" in result:
                data["trace_id"] = result["trace_id"]
            return False, data
        else:
            data = result.get("data")
            if "trace_id" in result and isinstance(data, dict):
                data["trace_id"] = result["trace_id"]
            return True, data

    return wrapper


def json_response_decoder(func):
    """用于处理json格式接口返回"""

    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        response = func(*args, **kwargs)
        if response.status_code != 200:
            inject_authorization = kwargs.get("inject_authorization") or {}
            for auth_item in inject_authorization:
                inject_authorization[auth_item] = "******"

            context = dump_masked({"params": args, "kwargs": kwargs})
            message = handle_plain_message(
                f"{func.__name__} gets error status code [{response.status_code}], "
                f"request with params and kwargs: {context}. "
            )
            logger.error(message + f"response content: {_response_summary(response)}")
            return {"result": False, "data": None, "message": message}
        return response.json()

    return wrapper


def check_use_plugin_service(func):
    """检查是否启用插件服务"""

    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        if not env.USE_PLUGIN_SERVICE == "1":
            return {"result": False, "message": "插件服务未启用，请联系管理员进行配置", "data": None}
        return func(*args, **kwargs)

    return wrapper
