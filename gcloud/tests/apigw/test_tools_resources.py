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

import re
from pathlib import Path

from apigw_manager.apigw.helper import Definition
from django.test import SimpleTestCase
from django.urls import resolve

from gcloud.apigw import urls


class ToolsResourcesTest(SimpleTestCase):
    def test_tools_forward_to_existing_views_with_compact_header(self):
        resources = Path(__file__).resolve().parents[2] / "apigw/management/commands/data/api-resources.yml"
        paths = Definition.load_from(resources, {}).loaded["paths"]
        names = set()
        for path, methods in paths.items():
            for method, operation in methods.items():
                resource = operation["x-bk-apigateway-resource"]
                backend = resource["backend"]
                headers = backend.get("transformHeaders", {}).get("set", {})
                if not path.startswith("/tools/"):
                    self.assertNotIn("X-BK-SOPS-Compact", headers, path)
                    continue

                with self.subTest(path=path, method=method):
                    name = path.split("/")[2]
                    self.assertNotIn(name, names)
                    names.add(name)
                    self.assertEqual(operation["operationId"], "tools_" + name)
                    self.assertEqual(backend["method"], method)
                    self.assertEqual(backend["path"], "/{env.api_sub_path}apigw/" + path.removeprefix("/tools/"))
                    target = re.sub(r"\{\w+\}", "123", backend["path"].replace("{env.api_sub_path}", ""))
                    self.assertEqual(resolve(target).func, getattr(urls, name))
                    self.assertEqual(headers, {"X-BK-SOPS-Compact": "true"})
                    self.assertFalse(backend["transformHeaders"].get("delete"))
                    self.assertTrue(resource["isPublic"])
                    self.assertFalse(resource["allowApplyPermission"])
                    self.assertEqual(
                        resource["authConfig"],
                        {
                            "userVerifiedRequired": True,
                            "appVerifiedRequired": True,
                            "resourcePermissionRequired": True,
                            "oauth2PublicClientEnabled": False,
                            "oauth2PersonalClientEnabled": True,
                        },
                    )
        self.assertEqual(len(names), 36)
