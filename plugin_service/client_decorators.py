import functools
import logging

from . import env
from .conf import PLUGIN_CLIENT_LOGGER
from .utils import dump_masked, handle_plain_message

logger = logging.getLogger(PLUGIN_CLIENT_LOGGER)

MAX_DECORATOR_LOG_LENGTH = 500


def data_parser(func):
    """用于解析插件服务应用标准格式接口返回数据"""

    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        try:
            result = func(*args, **kwargs)
        except Exception as e:
            masked_args = dump_masked(args, max_length=MAX_DECORATOR_LOG_LENGTH)
            masked_kwargs = dump_masked(kwargs, max_length=MAX_DECORATOR_LOG_LENGTH)
            message = handle_plain_message(
                f"plugin client request {func.__name__} error: {e}, "
                f"with params: {masked_args} and kwargs: {masked_kwargs}."
            )
            return False, {"message": message}
        if not result.get("result"):
            error_msg = handle_plain_message(str(result.get("message")))
            logger.error(f"{func.__name__} request error: {error_msg}")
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
            masked_args = dump_masked(args, max_length=MAX_DECORATOR_LOG_LENGTH)
            masked_kwargs = dump_masked(kwargs, max_length=MAX_DECORATOR_LOG_LENGTH)
            message = handle_plain_message(
                f"{func.__name__} gets error status code [{response.status_code}], "
                f"request with params: {masked_args} and kwargs: {masked_kwargs}. "
            )
            response_summary = dump_masked(response.content, max_length=MAX_DECORATOR_LOG_LENGTH)
            logger.error(f"{message}response content: {response_summary}")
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
