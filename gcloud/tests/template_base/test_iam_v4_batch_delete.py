from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase
from pipeline.models import PipelineTemplate
from rest_framework.exceptions import PermissionDenied

from gcloud.common_template.models import CommonTemplate
from gcloud.tasktmpl3.models import TaskTemplate
from gcloud.template_base.apis.drf.permission import CommonTemplatePermission, ProjectTemplatePermission
from gcloud.template_base.apis.drf.serilaziers.template import TemplateIdsSerializer
from gcloud.template_base.domains.template_manager import TemplateManager


class TemplateBatchDeletePermissionTestCase(SimpleTestCase):
    def request(self, template_ids):
        return SimpleNamespace(
            data={"template_ids": template_ids},
            user=SimpleNamespace(username="alice", tenant_id="tenant-a"),
        )

    def view(self):
        return SimpleNamespace(action="batch_delete", template_ids_serializer=TemplateIdsSerializer)

    def test_duplicate_ids_are_rejected(self):
        serializer = TemplateIdsSerializer(data={"template_ids": [1, 1]})
        self.assertFalse(serializer.is_valid())

    @patch("gcloud.template_base.apis.drf.permission.PermissionService")
    @patch("gcloud.template_base.apis.drf.permission.TaskTemplate.objects.select_related")
    def test_missing_or_cross_tenant_id_stops_before_iam(self, select_related, permission_service):
        select_related.return_value.filter.return_value = []

        with self.assertRaises(PermissionDenied):
            ProjectTemplatePermission().has_permission(self.request([1]), self.view())

        select_related.return_value.filter.assert_called_once_with(
            id__in=[1], is_deleted=False, project__tenant_id="tenant-a"
        )
        permission_service.assert_not_called()

    @patch("gcloud.template_base.apis.drf.permission.PermissionService")
    @patch("gcloud.template_base.apis.drf.permission.TaskTemplate.objects.select_related")
    def test_mixed_valid_and_invalid_ids_stop_before_iam(self, select_related, permission_service):
        select_related.return_value.filter.return_value = [SimpleNamespace(id=1)]

        with self.assertRaises(PermissionDenied):
            ProjectTemplatePermission().has_permission(self.request([1, 2]), self.view())

        permission_service.assert_not_called()

    @patch("gcloud.template_base.apis.drf.permission.PermissionService")
    @patch("gcloud.template_base.apis.drf.permission.TaskTemplate.objects.select_related")
    def test_verified_ids_are_bound_to_request_and_authorized(self, select_related, permission_service):
        template = SimpleNamespace(id=1, creator="alice", name="flow", project_id=10)
        select_related.return_value.filter.return_value = [template]
        request = self.request([1])

        self.assertTrue(ProjectTemplatePermission().has_permission(request, self.view()))

        self.assertEqual(request._authorized_batch_delete_template_ids, [1])
        permission_service.return_value.require_resources.assert_called_once()
        resource = permission_service.return_value.require_resources.call_args.args[3][0]
        self.assertEqual(resource.id, "1")
        self.assertEqual(resource.attribute["_bk_iam_path_"], "/project,10/")


class TemplateManagerTenantBoundaryTestCase(SimpleTestCase):
    @patch("gcloud.template_base.domains.template_manager.TemplateRelationship.objects.filter")
    @patch.object(TaskTemplate.objects, "filter")
    @patch.object(TaskTemplate.objects, "select_related")
    def test_project_template_batch_delete_filters_through_project_tenant(self, select_related, update, unused):
        select_related.return_value.filter.return_value = []
        TemplateManager(TaskTemplate).batch_delete([1], "tenant-a")
        select_related.return_value.filter.assert_called_once_with(
            id__in=[1], is_deleted=False, project__tenant_id="tenant-a"
        )
        update.assert_called_once_with(id__in=[])


class CommonTemplateBatchDeleteTest(TestCase):
    def setUp(self):
        self.local = self.create_template("tenant-a")
        self.foreign = self.create_template("tenant-b")
        self.shared = self.create_template("", "global")

    def create_template(self, tenant, mode="single"):
        pipeline = PipelineTemplate.objects.create_model(
            {"activities": {}, "gateways": {}, "flows": {}, "events": {}, "constants": {}},
            name="common",
            creator="alice",
        )
        return CommonTemplate.objects.create(pipeline_template=pipeline, tenant_id=tenant, tenant_mode=mode)

    def authorize(self, tenant, ids):
        request = SimpleNamespace(data={"template_ids": ids}, user=SimpleNamespace(username="alice", tenant_id=tenant))
        view = SimpleNamespace(action="batch_delete", template_ids_serializer=TemplateIdsSerializer)
        CommonTemplatePermission().has_permission(request, view)
        return request._authorized_batch_delete_template_ids

    @patch("gcloud.template_base.apis.drf.permission.PermissionService")
    def test_invalid_mixed_batch_stops_before_iam(self, service):
        for tenant, ids in [
            ("tenant-a", [self.local.id, self.shared.id]),
            ("tenant-a", [self.foreign.id]),
            ("tenant-a", [self.foreign.id + 100]),
            ("system", [self.shared.id, self.local.id]),
        ]:
            with self.subTest(tenant=tenant, ids=ids), self.assertRaises(PermissionDenied):
                self.authorize(tenant, ids)
        service.assert_not_called()

    @patch("gcloud.template_base.apis.drf.permission.PermissionService")
    def test_system_tenant_still_needs_iam_permission(self, service):
        service.return_value.require_resources.side_effect = PermissionDenied("IAM denied")
        with self.assertRaisesMessage(PermissionDenied, "IAM denied"):
            self.authorize("system", [self.shared.id])
        self.shared.refresh_from_db()
        self.assertFalse(self.shared.is_deleted)

    @patch("gcloud.template_base.apis.drf.permission.PermissionService")
    def test_only_system_can_delete_global_and_iam_is_required(self, service):
        manager = TemplateManager(CommonTemplate)
        self.assertTrue(CommonTemplate.objects.tenant_filter("tenant-a").filter(pk=self.shared.pk).exists())
        self.assertEqual(manager.batch_delete([self.shared.id, self.foreign.id], "tenant-a")["data"]["success"], [])
        for tenant, template in [("tenant-a", self.local), ("system", self.shared)]:
            ids = self.authorize(tenant, [template.id])
            self.assertEqual(service.return_value.require_resources.call_args.args[1], tenant)
            self.assertEqual(manager.batch_delete(ids, tenant)["data"]["success"], ids)
            template.refresh_from_db()
            self.assertTrue(template.is_deleted)
            with self.assertRaises(PermissionDenied):
                self.authorize(tenant, ids)
        self.foreign.refresh_from_db()
        self.assertFalse(self.foreign.is_deleted)
