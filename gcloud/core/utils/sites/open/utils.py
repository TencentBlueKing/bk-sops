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

import logging

from django.core.cache import cache

from gcloud import exceptions
from gcloud.conf import settings
from gcloud.core.api_adapter import get_user_info
from gcloud.core.api_adapter.user_info import get_bk_username_by_tenant
from gcloud.core.models import EnvironmentVariables
from packages.bkapi.bk_cmdb.shortcuts import get_client_by_username

logger = logging.getLogger("root")


CACHE_PREFIX = __name__.replace(".", "_")
DEFAULT_CACHE_TIME_FOR_CC = settings.DEFAULT_CACHE_TIME_FOR_CC


def get_all_business_list(
    tenant_id,
    use_cache=True,
):
    bk_username = get_bk_username_by_tenant(tenant_id)
    cache_key = f"{CACHE_PREFIX}:all_businesses:{tenant_id}:{bk_username}"
    data = cache.get(cache_key)

    if not (use_cache and data):
        bk_supplier_account = EnvironmentVariables.objects.get_var("BKAPP_DEFAULT_SUPPLIER_ACCOUNT", 0)
        client = get_client_by_username(bk_username, stage=settings.BK_APIGW_STAGE_NAME)

        result = client.api.search_business(
            path_params={"bk_supplier_account": bk_supplier_account}, headers={"X-Bk-Tenant-Id": tenant_id}
        )

        if result["result"]:
            data = result["data"]["info"]
            cache.set(cache_key, data, DEFAULT_CACHE_TIME_FOR_CC)
        else:
            raise exceptions.APIError(system="cc", api="search_business", message=result["message"])

    return data


def get_user_business_list(username, tenant_id, use_cache=True):
    """Get authorized business list for a exact username.

    :param object username: User username
    :param str tenant_id: 租户 ID
    :param bool use_cache: (Optional)
    """
    cache_key = f"{CACHE_PREFIX}:user_businesses:{tenant_id}:{username}"
    if use_cache:
        cached = cache.get(cache_key)
        if cached:
            return cached

    client = get_client_by_username(username=username, stage=settings.BK_APIGW_STAGE_NAME)
    supplier = EnvironmentVariables.objects.get_var("BKAPP_DEFAULT_SUPPLIER_ACCOUNT", 0)
    businesses = {}
    total = None
    # search_business 每页最多 200 条，完整读取后再交给项目同步，避免缓存半批数据。
    while True:
        result = client.api.search_business(
            {
                "condition": {"bk_data_status": {"$in": ["enable", "disabled", None]}},
                "page": {"start": len(businesses), "limit": 200, "sort": "bk_biz_id"},
            },
            path_params={"bk_supplier_account": supplier},
            headers={"X-Bk-Tenant-Id": tenant_id},
        )
        if not result["result"]:
            raise exceptions.APIError(
                system="cc",
                api="search_business",
                message=result.get("message") or result.get("bk_error_msg"),
                result=result,
            )
        page = result["data"]
        rows = page["info"]
        count = page.get("count")
        if total is None:
            total = count
        before = len(businesses)
        businesses.update((row["bk_biz_id"], row) for row in rows)
        if count != total or len(businesses) != before + len(rows) or (total is not None and len(businesses) > total):
            raise exceptions.APIError(system="cc", api="search_business", message="业务分页总数变化或业务重复")
        if len(businesses) == total or (total is None and len(rows) < 200):
            break
        if not rows:
            raise exceptions.APIError(system="cc", api="search_business", message="业务分页数据不完整")

    data = list(businesses.values())
    cache.set(cache_key, data, DEFAULT_CACHE_TIME_FOR_CC)
    return data


def get_user_business_detail(username, bk_biz_id, tenant_id):
    """Get authorized business list for an exact username.

    :param username: User username
    :param bk_biz_id:
    :param tenant_id: 租户 ID
    """

    client = get_client_by_username(username=username, stage=settings.BK_APIGW_STAGE_NAME)
    result = client.api.search_business(
        {"condition": {"bk_data_status": {"$in": ["enable", "disabled", None]}, "bk_biz_id": bk_biz_id}},
        path_params={"bk_supplier_account": EnvironmentVariables.objects.get_var("BKAPP_DEFAULT_SUPPLIER_ACCOUNT", 0)},
        headers={"X-Bk-Tenant-Id": tenant_id},
    )

    if result["result"]:
        data = result["data"]["info"]
    else:
        raise exceptions.APIError(system="cc", api="search_business", message=result["message"], result=result)

    if len(data) != 1:
        raise exceptions.APIError(system="cc", api="search_business", message=result["message"], result=result)

    return data[0]


def _get_user_info(username, tenant_id, use_cache=True):
    """
    获取用户基本信息
    @param username:
    @param use_cache:
    @return:
    """
    cache_key = "%s_get_user_info_%s" % (CACHE_PREFIX, username)
    data = cache.get(cache_key)
    if not (use_cache and data):
        userinfo = get_user_info(username, tenant_id)
        userinfo.setdefault("code", -1)
        if userinfo["result"]:
            data = userinfo["data"]
            if data:
                cache.set(cache_key, data, DEFAULT_CACHE_TIME_FOR_CC)
        else:
            raise exceptions.APIError("bk_api", "get_user_info", userinfo.get("detail_message", userinfo["message"]))
    return data


def convert_readable_username(username):
    """将用户名转换成昵称"""
    return username


def convert_group_name(biz_cc_id, role):
    return "%s\x00%s" % (biz_cc_id, role)
