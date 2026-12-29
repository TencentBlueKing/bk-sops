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
from django.core.cache import cache
from django.db import IntegrityError
from django.test import TestCase, override_settings

from gcloud import exceptions
from gcloud.core import project
from gcloud.core.api_adapter.user_info import get_bk_username_by_tenant
from gcloud.core.models import Business, EnvironmentVariables, Project
from gcloud.tests.mock import *  # noqa
from gcloud.tests.mock_settings import *  # noqa


class CaseData(object):
    @staticmethod
    def sync_projects_from_cmdb_business_data():
        return {
            "biz_list": [
                {
                    "bk_biz_name": "name_1",
                    "bk_supplier_account": 0,
                    "bk_supplier_id": 0,
                    "time_zone": "time_zone",
                    "life_cycle": "life_cycle",
                    "bk_data_status": "enable",
                    "bk_biz_id": 1,
                    "bk_biz_maintainer": "m1,m2,m3",
                    "tenant_id": "system",
                },
                {
                    "bk_biz_name": "name_4",
                    "bk_supplier_account": 0,
                    "bk_supplier_id": 0,
                    "time_zone": "time_zone",
                    "life_cycle": "life_cycle",
                    "bk_data_status": "enable",
                    "bk_biz_id": 4,
                    "bk_biz_maintainer": "m2,m3",
                    "tenant_id": "system",
                },
                {
                    "bk_biz_name": "name_5",
                    "bk_supplier_account": 0,
                    "bk_supplier_id": 0,
                    "time_zone": "time_zone",
                    "life_cycle": "life_cycle",
                    "bk_data_status": "enable",
                    "bk_biz_id": 5,
                    "bk_biz_maintainer": "m3",
                    "tenant_id": "system",
                },
            ]
        }


class ProjectModelTestCase(TestCase):
    def tearDown(self):
        Business.objects.all().delete()
        Project.objects.all().delete()

    @classmethod
    def generate_business_update_or_create_params_list(cls, biz_list):
        return [
            dict(
                cc_id=biz["bk_biz_id"],
                defaults={
                    "cc_name": biz["bk_biz_name"],
                    "cc_owner": biz["bk_supplier_account"],
                    "cc_company": biz["bk_supplier_id"],
                    "time_zone": biz["time_zone"],
                    "life_cycle": biz["life_cycle"],
                    "status": biz["bk_data_status"],
                    "tenant_id": biz["tenant_id"],
                },
            )
            for biz in biz_list
        ]

    @classmethod
    def generate_business_update_or_create_calls(cls, biz_list):
        return [
            mock.call(**update_or_create_params)
            for update_or_create_params in cls.generate_business_update_or_create_params_list(biz_list)
        ]

    @patch(CORE_PROJECT_GET_USER_BUSINESS_LIST)
    def test_sync_rejects_inconsistent_tenants_before_writing(self, get_businesses):
        first, second, _ = CaseData.sync_projects_from_cmdb_business_data()["biz_list"]
        with self.settings(ENABLE_MULTI_TENANT_MODE=True):
            for key in ("tenant_id", "bk_tenant_id"):
                get_businesses.return_value = [first, {**second, key: "other"}]
                with self.assertRaisesRegex(ValueError, "different tenant"):
                    project.sync_projects_from_cmdb("user", tenant_id="system")
                self.assertFalse(Business.objects.exists())
                self.assertFalse(Project.objects.exists())

    @patch(CORE_PROJECT_GET_USER_BUSINESS_LIST)
    def test_sync_preserves_missing_owner_only_within_tenant(self, get_businesses):
        biz = CaseData.sync_projects_from_cmdb_business_data()["biz_list"][0]
        biz.pop("bk_supplier_account")
        get_businesses.return_value = [biz]
        Business.objects.create(cc_id=1, tenant_id="system", cc_owner="legacy")
        EnvironmentVariables.objects.create(key="BKAPP_DEFAULT_SUPPLIER_ACCOUNT", value="42")
        project.sync_projects_from_cmdb("user", tenant_id="system")
        self.assertEqual(Business.objects.get(cc_id=1).cc_owner, "legacy")
        get_businesses.return_value = [dict(biz, tenant_id="other")]
        project.sync_projects_from_cmdb("user", tenant_id="other")
        self.assertEqual(Business.objects.get(cc_id=1).cc_owner, "42")
        get_businesses.return_value = [dict(biz, tenant_id="other", bk_supplier_account=0)]
        project.sync_projects_from_cmdb("user", tenant_id="other")
        self.assertEqual(Business.objects.get(cc_id=1).cc_owner, "0")

    @patch(CORE_PROJECT_GET_USER_BUSINESS_LIST)
    def test_empty_then_recovered_and_explicitly_archived(self, get_businesses):
        biz = CaseData.sync_projects_from_cmdb_business_data()["biz_list"][0]
        get_businesses.side_effect = [[], [biz], [dict(biz, bk_data_status="disabled")]]
        obj = Project.objects.create(name="name_1", tenant_id="system", from_cmdb=True, bk_biz_id=1, is_disable=True)
        for disabled in (True, False, True):
            project.sync_projects_from_cmdb("user", tenant_id="system")
            obj.refresh_from_db()
            self.assertEqual(obj.is_disable, disabled)

    @patch("gcloud.core.utils.sites.open.utils.get_client_by_username")
    def test_same_cmdb_account_caches_separate_businesses_per_tenant(self, get_client):
        search = get_client.return_value.api.search_business
        search.side_effect = [{"result": True, "data": {"info": [{"bk_biz_id": biz_id}]}} for biz_id in (1, 2)]
        for tenant_id, biz_id in (("first", 1), ("second", 2), ("first", 1)):
            self.assertEqual(project.get_user_business_list("admin", tenant_id), [{"bk_biz_id": biz_id}])
        self.assertEqual(search.call_count, 2)

    @patch(CORE_PROJECT_GET_USER_BUSINESS_LIST, MagicMock(return_value=[]))
    @patch(CORE_MODEL_PROJECT_SYNC_PROJECT, MagicMock(return_value=[]))
    def test_sync_projects_from_cmdb__empty_business_list(self):
        active = Project.objects.create(name="active", tenant_id="system", from_cmdb=True, bk_biz_id=1)
        archived = Project.objects.create(name="old", tenant_id="system", from_cmdb=True, bk_biz_id=2, is_disable=True)
        with self.assertLogs("root", level="WARNING"):
            project.sync_projects_from_cmdb("user", tenant_id="system")
        Project.objects.sync_project_from_cmdb_business.assert_not_called()
        active.refresh_from_db()
        archived.refresh_from_db()
        self.assertFalse(active.is_disable)
        self.assertTrue(archived.is_disable)

    @patch(CORE_PROJECT_GET_USER_BUSINESS_LIST, return_value=[{"bk_biz_name": "资源池"}])
    def test_resource_pool_alone_cannot_archive_projects(self, get_businesses):
        active = Project.objects.create(name="active", tenant_id="system", from_cmdb=True, bk_biz_id=1)
        project.sync_projects_from_cmdb("user", tenant_id="system")
        active.refresh_from_db()
        self.assertFalse(active.is_disable)

    @patch(
        CORE_PROJECT_GET_USER_BUSINESS_LIST,
        MagicMock(return_value=CaseData.sync_projects_from_cmdb_business_data()["biz_list"]),
    )
    @patch(CORE_MODEL_BUSINESS_UPDATE_OR_CREATE, MagicMock())
    @patch(CORE_MODEL_USER_DEFAULT_PROJECT_INIT_USER_DEFAULT_PROJECT, MagicMock())
    @patch(CORE_MODEL_PROJECT_UPDATE_BUSINESS_PROJECT_STATUS, MagicMock())
    def test_sync_projects_from_cmdb__project_exist(self):
        Business.objects.create(cc_id=5, cc_name="name_5", cc_owner="owner", cc_company="company")
        with patch(CORE_MODEL_PROJECT_SYNC_PROJECT, MagicMock(side_effect=IntegrityError)):
            project.sync_projects_from_cmdb("user", tenant_id="system")
            Project.objects.update_business_project_status.assert_called_once_with(
                archived_cc_ids=set(), active_cc_ids={1, 4, 5}
            )
            self.assertEqual(len(Project.objects.all()), 0)
        project.sync_projects_from_cmdb("user", tenant_id="system")
        self.assertEqual(len(Project.objects.all()), 3)

    @patch(
        CORE_PROJECT_GET_USER_BUSINESS_LIST,
        MagicMock(return_value=CaseData.sync_projects_from_cmdb_business_data()["biz_list"]),
    )
    @patch(CORE_MODEL_BUSINESS_UPDATE_OR_CREATE, MagicMock())
    @patch(CORE_MODEL_PROJECT_SYNC_PROJECT, MagicMock(return_value=["token_0", "token_1"]))
    @patch(CORE_MODEL_USER_DEFAULT_PROJECT_INIT_USER_DEFAULT_PROJECT, MagicMock())
    def test_sync_projects_from_cmdb(self):
        Business.objects.create(cc_id=5, cc_name="name_5", cc_owner="owner", cc_company="company")
        project.sync_projects_from_cmdb("user", tenant_id="system")

        Business.objects.update_or_create.assert_has_calls(
            self.generate_business_update_or_create_calls(CaseData.sync_projects_from_cmdb_business_data()["biz_list"])
        )

        Project.objects.sync_project_from_cmdb_business.assert_called_once_with(
            {
                1: {"cc_name": "name_1", "time_zone": "time_zone", "creator": "user", "tenant_id": "system"},
                4: {"cc_name": "name_4", "time_zone": "time_zone", "creator": "user", "tenant_id": "system"},
                5: {"cc_name": "name_5", "time_zone": "time_zone", "creator": "user", "tenant_id": "system"},
            }
        )

    @patch(CORE_PROJECT_GET_USER_BUSINESS_LIST)
    def test_missing_business_is_not_proof_of_deletion(self, get_businesses):
        first, second, third = CaseData.sync_projects_from_cmdb_business_data()["biz_list"]
        get_businesses.side_effect = [[first, second, third], [first, dict(second, bk_data_status="disabled")]]
        project.sync_projects_from_cmdb("user", tenant_id="system")
        with self.assertLogs("root", level="WARNING"):
            project.sync_projects_from_cmdb("user", tenant_id="system")
        self.assertEqual(dict(Project.objects.values_list("bk_biz_id", "is_disable")), {1: False, 4: True, 5: False})

    @patch("gcloud.core.utils.sites.open.utils.get_client_by_username")
    def test_read_all_pages_before_sync(self, get_client):
        search = get_client.return_value.api.search_business
        rows = CaseData.sync_projects_from_cmdb_business_data()["biz_list"]
        first = {"result": True, "data": {"count": 3, "info": rows[:2]}}
        for bad_page in ({"count": 3, "info": []}, {"count": 3, "info": rows[:1]}, {"count": 2, "info": []}):
            search.side_effect = [first, {"result": True, "data": bad_page}]
            with self.assertRaises(exceptions.APIError):
                project.sync_projects_from_cmdb("paged", "system", use_cache=False)
            self.assertFalse(Project.objects.exists())
            self.assertFalse(Business.objects.exists())
        search.side_effect = [first, {"result": True, "data": {"count": 3, "info": rows[2:]}}]
        project.sync_projects_from_cmdb("paged", "system")
        self.assertEqual(search.call_args.args[0]["page"], {"start": 2, "limit": 200, "sort": "bk_biz_id"})
        self.assertEqual(Project.objects.count(), 3)

    @patch("gcloud.core.api_adapter.user_info.get_client_by_username")
    def test_admin_cache_follows_tenant_and_login_name(self, get_client):
        EnvironmentVariables.objects.create(key="first", value="old_admin")
        lookup = get_client.return_value.api.batch_lookup_virtual_user
        lookup.side_effect = [{"data": [{"bk_username": name}]} for name in ("a", "b", "c")]
        for tenant, login, expected in (
            ("first", "admin", "a"),
            ("first", "new_admin", "b"),
            ("second", "new_admin", "c"),
            ("first", "admin", "a"),
        ):
            key = f"cmdb:virtual_admin:{len(tenant)}:{tenant}:{login}"
            self.addCleanup(cache.delete, key)
            with override_settings(SYSTEM_USE_API_ACCOUNT=login):
                self.assertEqual(get_bk_username_by_tenant(tenant), expected)
        self.assertEqual(lookup.call_count, 3)

    @patch("gcloud.core.api_adapter.user_info.get_client_by_username")
    @override_settings(SYSTEM_USE_API_ACCOUNT="login")
    def test_admin_lookup_failure_is_not_cached(self, get_client):
        lookup = get_client.return_value.api.batch_lookup_virtual_user
        lookup.side_effect = [RuntimeError("unavailable"), {"data": [{"bk_username": "recovered"}]}]
        self.addCleanup(cache.delete, "cmdb:virtual_admin:3:biz:login")
        self.assertEqual(get_bk_username_by_tenant("biz"), "login")
        self.assertEqual(get_bk_username_by_tenant("biz"), "recovered")

    @patch("gcloud.core.api_adapter.user_info.get_client_by_username")
    @override_settings(ENABLE_MULTI_TENANT_MODE=False, SYSTEM_USE_API_ACCOUNT="legacy")
    def test_legacy_admin_lookup_uses_default_tenant(self, get_client):
        self.addCleanup(cache.delete, "cmdb:virtual_admin:7:default:legacy")
        lookup = get_client.return_value.api.batch_lookup_virtual_user
        lookup.return_value = {"data": [{"bk_username": "resolved"}]}
        for tenant in (None, "", "default"):
            self.assertEqual(get_bk_username_by_tenant(tenant), "resolved")
        self.assertEqual(lookup.call_count, 1)
        self.assertEqual(lookup.call_args.kwargs["headers"], {"X-Bk-Tenant-Id": "default"})

    @patch("gcloud.core.api_adapter.user_info.get_client_by_username")
    @override_settings(ENABLE_MULTI_TENANT_MODE=True)
    def test_missing_tenant_cannot_use_default_admin_in_multi_tenant_mode(self, get_client):
        for tenant in (None, ""):
            with self.assertRaisesRegex(ValueError, "tenant"):
                get_bk_username_by_tenant(tenant)
        get_client.assert_not_called()
