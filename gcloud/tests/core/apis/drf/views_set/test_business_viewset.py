# -*- coding: utf-8 -*-
from json import loads
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import resolve, reverse
from rest_framework import status
from rest_framework.test import APIRequestFactory, force_authenticate

from gcloud.core.models import Business, Project


@override_settings(ENABLE_MULTI_TENANT_MODE=True)
class TestBusinessTenantIsolation(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.business_a = Business.objects.create(
            cc_id=1001, cc_name="Business A", cc_owner="0", cc_company="0", tenant_id="tenant-a"
        )
        cls.business_b = Business.objects.create(
            cc_id=1002, cc_name="Business B", cc_owner="0", cc_company="0", tenant_id="tenant-b"
        )

    def setUp(self):
        self.factory = APIRequestFactory()

    def request_as_tenant(self, tenant_id, url_name, **kwargs):
        url = reverse(url_name, kwargs=kwargs)
        match = resolve(url)
        request = self.factory.get(url)
        force_authenticate(request, user=SimpleNamespace(is_authenticated=True, tenant_id=tenant_id))
        return match.func(request, **match.kwargs)

    def test_list_only_returns_current_tenant_businesses(self):
        for business in (self.business_a, self.business_b):
            with self.subTest(tenant=business.tenant_id):
                response = self.request_as_tenant(business.tenant_id, "business-list")

                self.assertEqual(response.status_code, status.HTTP_200_OK)
                data = response.data["data"]
                self.assertEqual(data["count"], 1)
                self.assertEqual([item["cc_id"] for item in data["results"]], [business.cc_id])

    def test_detail_only_returns_current_tenant_business(self):
        for own, other in ((self.business_a, self.business_b), (self.business_b, self.business_a)):
            with self.subTest(tenant=own.tenant_id):
                own_response = self.request_as_tenant(own.tenant_id, "business-detail", pk=own.pk)
                other_response = self.request_as_tenant(own.tenant_id, "business-detail", pk=other.pk)

                self.assertEqual(own_response.status_code, status.HTTP_200_OK)
                self.assertEqual(own_response.data["data"]["cc_id"], own.cc_id)
                self.assertEqual(other_response.status_code, status.HTTP_403_FORBIDDEN)

    @override_settings(BK_APIGW_REQUIRE_EXEMPT=True)
    @patch("gcloud.apigw.decorators.check_white_apps", return_value=True)
    @patch("gcloud.apigw.views.register_project.get_bk_username_by_tenant", return_value="tenant-admin")
    @patch("gcloud.apigw.views.register_project.get_client_by_username")
    @patch("gcloud.apigw.views.register_project.bk_audit_add_event_on_commit")
    def test_registered_business_is_immediately_visible(self, _audit, get_client, _get_username, _check_app):
        tenant_id = self.business_a.tenant_id
        user = get_user_model().objects.create(username="register-user", tenant_id=tenant_id)
        legacy_business = Business.objects.create(cc_id=1003, cc_name="Legacy Business", cc_owner="0", cc_company="0")
        search_business = get_client.return_value.api.search_business

        for biz_id in (1004, legacy_business.cc_id):
            with self.subTest(biz_id=biz_id):
                search_business.return_value = {
                    "result": True,
                    "data": {"info": [{"bk_biz_name": "Registered Business", "time_zone": "Asia/Shanghai"}]},
                }
                url = "/apigw/register_project/"
                request = self.factory.post(url, {"bk_biz_id": biz_id}, format="json")
                request.user = user
                response = resolve(url).func(request)
                payload = loads(response.content)
                self.assertTrue(payload["result"], payload)
                self.assertEqual(search_business.call_args.kwargs["headers"]["X-Bk-Tenant-Id"], tenant_id)

                business = Business.objects.get(cc_id=biz_id)
                self.assertEqual(business.tenant_id, tenant_id)
                self.assertEqual(Project.objects.get(pk=payload["data"]["project_id"]).tenant_id, tenant_id)

                listing = self.request_as_tenant(tenant_id, "business-list")
                self.assertEqual(listing.status_code, status.HTTP_200_OK)
                self.assertIn(biz_id, [item["cc_id"] for item in listing.data["data"]["results"]])

                detail = self.request_as_tenant(tenant_id, "business-detail", pk=business.pk)
                self.assertEqual(detail.status_code, status.HTTP_200_OK)
                self.assertEqual(detail.data["data"]["cc_id"], biz_id)

    @override_settings(ENABLE_MULTI_TENANT_MODE=False)
    def test_single_tenant_mode_keeps_legacy_business_visible(self):
        legacy_business = Business.objects.create(cc_id=1003, cc_name="Legacy Business", cc_owner="0", cc_company="0")
        tenant_id = self.business_a.tenant_id

        listing = self.request_as_tenant(tenant_id, "business-list")
        self.assertEqual(listing.status_code, status.HTTP_200_OK)
        self.assertCountEqual(
            [item["cc_id"] for item in listing.data["data"]["results"]],
            [self.business_a.cc_id, self.business_b.cc_id, legacy_business.cc_id],
        )

        detail = self.request_as_tenant(tenant_id, "business-detail", pk=legacy_business.pk)
        self.assertEqual(detail.status_code, status.HTTP_200_OK)
        self.assertEqual(detail.data["data"]["cc_id"], legacy_business.cc_id)
