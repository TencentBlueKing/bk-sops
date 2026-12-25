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

import json
from types import SimpleNamespace
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from pipeline.models import PipelineTemplate, Snapshot

from gcloud.common_template.models import CommonTemplate
from gcloud.core.models import Project
from gcloud.iam_auth.view_interceptors import common_template, template
from gcloud.tasktmpl3.models import TaskTemplate
from gcloud.template_base.apis.django.api import base_check_before_import, base_export_templates, base_import_templates


def tree(val, ref=None):
    a = dict(
        id="node",
        type="ServiceActivity",
        name=val,
        component={"code": "example", "data": {}, "version": "legacy"},
        optional=True,
        incoming="f1",
        outgoing="f2",
        error_ignorable=False,
    )
    if ref:
        a = dict(
            id="node",
            type="SubProcess",
            name=val,
            template_id="child",
            version=ref,
            always_use_latest=False,
            constants={},
            scheme_id_list=[],
            optional=False,
            incoming="f1",
            outgoing="f2",
        )
    return dict(
        activities={"node": a},
        constants={},
        outputs=[],
        gateways={},
        start_event={"id": "start", "type": "EmptyStartEvent", "incoming": "", "outgoing": "f1"},
        end_event={"id": "end", "type": "EmptyEndEvent", "outgoing": "", "incoming": "f2"},
        flows={
            "f1": {"id": "f1", "source": "start", "target": "node"},
            "f2": {"id": "f2", "source": "node", "target": "end"},
        },
        location=[],
        line=[],
    )


class DatImportMixin:
    model = TaskTemplate
    interceptor = template

    def setUp(self):
        for module in ("flow", "common_flow"):
            grant = patch(
                "gcloud.iam_auth.resource_creator_action.{}.register_grant_resource_creator_actions".format(module)
            )
            grant.start()
            self.addCleanup(grant.stop)
        grants = patch("gcloud.template_base.models.batch_create.send")
        grants.start()
        self.addCleanup(grants.stop)
        client = patch.object(self.interceptor, "get_iam_client")
        self.iam = client.start().return_value
        self.addCleanup(client.stop)
        self.iam.batch_is_allowed.side_effect = lambda req, groups: {g[0].id: True for g in groups}
        if self.model is TaskTemplate:
            project = Project.objects.create(name="test", creator="tester", bk_biz_id=1, tenant_id="default")
            self.scope = {"project_id": project.pk}
            fields = self.scope
        else:
            self.scope = {}
            fields = {"tenant_id": "default"}
        self.initial_count = self.model.objects.count()
        old = Snapshot.objects.create_snapshot(tree("old"))
        latest = Snapshot.objects.create_snapshot(tree("new"))
        self.ids = set()
        for key, snapshot in [
            ("child", latest),
            ("a", Snapshot.objects.create_snapshot(tree("a", old.md5sum))),
            ("b", Snapshot.objects.create_snapshot(tree("b", latest.md5sum))),
        ]:
            pt = PipelineTemplate.objects.create(template_id=key, creator="tester", name=key, snapshot=snapshot)
            self.ids.add(self.model.objects.create(pipeline_template=pt, category="Default", **fields).pk)

    def export(self, multi=True):
        ids = (
            list(self.ids)
            if multi
            else list(
                self.model.objects.filter(pk__in=self.ids)
                .exclude(pipeline_template_id="a")
                .values_list("pk", flat=True)
            )
        )
        response = base_export_templates(
            SimpleNamespace(data={"template_id_list": ids}), self.model, "test", **self.scope
        )
        self.assertIn("Content-Disposition", response, response.content[:200])
        self.dat = response.content
        return set(ids)

    def request(self, override):
        return SimpleNamespace(
            FILES={"data_file": SimpleUploadedFile("test.dat", self.dat)},
            POST={"override": str(override).lower()},
            user=SimpleNamespace(username="tester", tenant_id="default"),
        )

    def preview(self):
        response = base_check_before_import(self.request(True), self.model, list(self.scope.values()))
        return json.loads(response.content)["data"]

    def authorize(self, override=True):
        request = self.request(override)
        self.iam.reset_mock()
        self.interceptor.ImportInterceptor().process(request, **self.scope)
        return request

    def write(self, request):
        response = base_import_templates(request, self.model, self.scope)
        return json.loads(response.content)

    def run_import(self, override, count, edits, create):
        plan = self.preview()
        self.assertEqual(len(plan["new_template"]), count)
        self.assertTrue(plan["can_override"])
        request = self.authorize(override)
        self.assertEqual(self.iam.is_allowed.called, create)
        if edits:
            self.assertEqual({row["id"] for row in plan["override_template"]}, edits)
            groups = self.iam.batch_is_allowed.call_args[0][1]
            self.assertEqual({int(g[0].id) for g in groups}, edits)
        else:
            self.iam.batch_is_allowed.assert_not_called()
        result = self.write(request)
        self.assertTrue(result["result"], result)
        self.assertEqual(result["data"]["count"], count)
        ids = {int(pk) for pk in result["data"]["flows"]}
        self.assertEqual(len(ids), count)
        rows = self.model.objects.filter(pk__in=ids)
        self.assertEqual(rows.count(), count)
        children = {row.pipeline_template_id for row in rows if row.name == "child"}
        refs = {
            node["template_id"]
            for row in rows
            for node in row.pipeline_template.data["activities"].values()
            if node["type"] == "SubProcess"
        }
        self.assertEqual(refs, children)
        self.assertEqual(len(children), count // 2)
        versions = {
            next(iter(row.pipeline_template.data["activities"].values()))["name"] for row in rows if row.name == "child"
        }
        self.assertEqual(versions, {"old", "new"} if count == 4 else {"new"})
        return ids

    def test_single_version_create(self):
        self.export(False)
        self.assertFalse(self.ids & self.run_import(False, 2, set(), True))

    def test_single_version_override(self):
        ids = self.export(False)
        self.assertEqual(self.run_import(True, 2, ids, False), ids)

    def test_multi_version_create(self):
        self.export()
        self.assertFalse(self.ids & self.run_import(False, 4, set(), True))

    def test_multi_version_override_and_repeat(self):
        self.export()
        self.iam.is_allowed.return_value = False
        with self.assertRaises(self.interceptor.AuthFailedException):
            self.authorize()
        self.iam.is_allowed.return_value = True
        ids = self.run_import(True, 4, self.ids, True)
        self.assertTrue(self.ids < ids)
        self.assertEqual(self.run_import(True, 4, ids, False), ids)
        self.assertEqual(self.model.objects.count(), self.initial_count + 4)

    def test_repeat_requires_edit_on_extra_version(self):
        self.export()
        ids = self.run_import(True, 4, self.ids, True)
        decisions = {str(pk): True for pk in self.ids}
        self.iam.batch_is_allowed.side_effect = None
        self.iam.batch_is_allowed.return_value = decisions
        with self.assertRaises(self.interceptor.MultiAuthFailedException):
            self.authorize()
        decisions[str((ids - self.ids).pop())] = False
        with self.assertRaises(self.interceptor.MultiAuthFailedException):
            self.authorize()

    def test_repeat_rejects_incomplete_iam_resources(self):
        self.export()
        self.run_import(True, 4, self.ids, True)
        method = "resources_list_for_flows" if self.model is TaskTemplate else "resources_list_for_common_flows"
        factory = getattr(self.interceptor.res_factory, method)
        with patch.object(
            self.interceptor.res_factory, method, side_effect=lambda ids, *args: factory(self.ids, *args)
        ):
            with self.assertRaises(self.interceptor.MultiAuthFailedException):
                self.authorize()
        self.iam.batch_is_allowed.assert_not_called()

    def test_restore_deleted_version_requires_create(self):
        self.export()
        ids = self.run_import(True, 4, self.ids, True)
        self.model.objects.filter(pk__in=ids - self.ids).update(is_deleted=True)
        self.assertEqual(self.run_import(True, 4, self.ids, True), ids)
        self.assertFalse(self.model.objects.filter(pk__in=ids, is_deleted=True).exists())

    def test_target_appeared_after_authorization(self):
        self.export()
        pending = self.authorize()
        self.run_import(True, 4, self.ids, True)
        self.assertFalse(self.write(pending)["result"])
        self.assertEqual(self.model.objects.count(), self.initial_count + 4)


class ProjectDatImportTest(DatImportMixin, TestCase):
    def test_version_outside_scope_cannot_be_overwritten(self):
        self.export()
        ids = self.run_import(True, 4, self.ids, True)
        other = Project.objects.create(name="other", creator="tester", bk_biz_id=2, tenant_id="default")
        self.model.objects.filter(pk__in=ids - self.ids).update(project=other)
        self.assertFalse(self.preview()["can_override"])
        self.assertFalse(self.write(self.authorize())["result"])


class CommonDatImportTest(DatImportMixin, TestCase):
    model = CommonTemplate
    interceptor = common_template

    def test_version_outside_tenant_cannot_be_overwritten(self):
        self.export()
        ids = self.run_import(True, 4, self.ids, True)
        self.model.objects.filter(pk__in=ids - self.ids).update(tenant_id="other")
        self.assertFalse(self.preview()["can_override"])
        self.assertFalse(self.write(self.authorize())["result"])
