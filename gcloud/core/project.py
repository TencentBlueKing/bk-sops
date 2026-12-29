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

from django.db import IntegrityError

from gcloud.conf import settings
from gcloud.core.models import Business, EnvironmentVariables, Project, UserDefaultProject
from gcloud.core.utils import get_user_business_list
from gcloud.iam_auth.utils import get_user_projects

logger = logging.getLogger("root")

CACHE_PREFIX = __name__.replace(".", "_")
DEFAULT_CACHE_TIME_FOR_CC = settings.DEFAULT_CACHE_TIME_FOR_CC
BUSINESS_LOCATION_V1 = "v1.0"


def sync_projects_from_cmdb(username, tenant_id, use_cache=True):
    biz_list = get_user_business_list(username=username, tenant_id=tenant_id, use_cache=use_cache)
    # 旧版 CMDB 不返回租户字段。显式租户不匹配时整批拒绝，避免部分同步。
    if settings.ENABLE_MULTI_TENANT_MODE and any(
        biz.get(key) and biz[key] != tenant_id for biz in biz_list for key in ("bk_tenant_id", "tenant_id")
    ):
        raise ValueError("CMDB returned a business for a different tenant")
    business_dict = {}
    all_biz_cc_ids = set()
    archived_biz_cc_ids = set()
    active_biz_cc_ids = set()
    # 新版 CMDB 可能不再返回供应商账号。只保留本租户的历史值，不能沿用其他租户的账号。
    missing_owners = [
        biz["bk_biz_id"] for biz in biz_list if "bk_biz_id" in biz and biz.get("bk_supplier_account") in (None, "")
    ]
    owners = dict(
        Business.objects.filter(tenant_id=tenant_id, cc_id__in=missing_owners).values_list("cc_id", "cc_owner")
    )
    default_owner = EnvironmentVariables.objects.get_var("BKAPP_DEFAULT_SUPPLIER_ACCOUNT", "0") or "0"

    for biz in biz_list:
        if biz["bk_biz_name"] == "资源池":
            continue

        biz_cc_id = biz["bk_biz_id"]
        biz_status = biz.get("bk_data_status", "enable")

        all_biz_cc_ids.add(biz_cc_id)

        if biz_status == "disabled":
            archived_biz_cc_ids.add(biz_cc_id)

            # do not create model for archived business
            try:
                Business.objects.get(cc_id=biz_cc_id)
            except Business.DoesNotExist:
                continue
        else:
            active_biz_cc_ids.add(biz_cc_id)

        owner = biz.get("bk_supplier_account")
        if owner in (None, ""):
            owner = owners.get(biz_cc_id) or default_owner
        defaults = {
            "cc_name": biz["bk_biz_name"],
            "cc_owner": owner,
            "cc_company": biz.get("bk_supplier_id") or 0,
            "time_zone": biz.get("time_zone", ""),
            "life_cycle": biz.get("life_cycle") or "",
            "status": biz_status,
            "tenant_id": tenant_id,
        }

        # update or create business obj
        Business.objects.update_or_create(cc_id=biz_cc_id, defaults=defaults)

        business_dict[biz_cc_id] = {
            "cc_name": defaults["cc_name"],
            "time_zone": defaults["time_zone"],
            "creator": username,
            "tenant_id": tenant_id,
        }

    # 查询成功但无业务（含仅返回资源池）也可能是同步账号失权，不能据此推断全部业务已删除。
    if not all_biz_cc_ids:
        logger.warning("CMDB returned no businesses for tenant %s, skipping project sync", tenant_id)
        return

    # sync projects from business
    try:
        Project.objects.sync_project_from_cmdb_business(business_dict)
    except IntegrityError as e:
        logger.warning("[sync_project_from_cmdb_business] create projects failed due to: {}".format(e))

    # search_business 仅返回账号可见的业务。缺失不能证明已删除，只按明确的归档状态停用。
    missing = (
        Project.objects.filter(from_cmdb=True, tenant_id=tenant_id, is_disable=False)
        .exclude(bk_biz_id__in=all_biz_cc_ids)
        .count()
    )
    if missing:
        logger.warning("CMDB omitted %s active projects for tenant %s, keeping their status", missing, tenant_id)

    Project.objects.update_business_project_status(archived_cc_ids=archived_biz_cc_ids, active_cc_ids=active_biz_cc_ids)


def get_default_project_for_user(username, tenant_id):
    if not username:
        return None

    projects = get_user_projects(username, tenant_id).filter(is_disable=False)

    try:
        default_project_id = UserDefaultProject.objects.get(username=username).default_project_id
    except UserDefaultProject.DoesNotExist:
        return projects.first()

    return projects.filter(id=default_project_id).first() or projects.first()
