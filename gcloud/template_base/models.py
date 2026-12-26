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
import copy
import json
import logging
from collections import defaultdict

from django.apps import apps
from django.contrib.auth import get_user_model
from django.db import models, transaction
from django.utils.translation import gettext_lazy as _
from pipeline.exceptions import SubprocessExpiredError
from pipeline.models import PipelineTemplate, TemplateCurrentVersion, TemplateRelationship

from gcloud import err_code
from gcloud.clocked_task.models import ClockedTask
from gcloud.conf import settings
from gcloud.constants import CLOCKED_TASK_NOT_STARTED, COMMON, PROJECT, TASK_CATEGORY, TEMPLATE_EXPORTER_VERSION
from gcloud.core.utils import convert_readable_username
from gcloud.exceptions import FlowExportError
from gcloud.iam_auth.backends import backend_class
from gcloud.iam_auth.resource_creator_action.signals import batch_create
from gcloud.template_base.utils import fetch_templates_info, filter_shared_notifications, replace_template_id
from gcloud.utils import managermixins
from pipeline_web.core.abstract import NodeAttr
from pipeline_web.core.models import NodeInTemplate
from pipeline_web.parser.clean import PipelineWebTreeCleaner
from pipeline_web.scheme_import import SchemeImportError
from pipeline_web.wrapper import PipelineTemplateWebWrapper

logger = logging.getLogger("root")


class BaseTemplateManager(models.Manager, managermixins.ClassificationCountMixin):
    def fetch_values(self, id, *values):
        qs = self.filter(id=id).values(*values)

        if not qs:
            raise self.model.DoesNotExist("{}(id={}) does not exist.".format(self.model.__name__, id))

        return qs.first()

    def creator_for(self, id):
        qs = self.filter(id=id).values("pipeline_template__creator")

        if not qs:
            raise self.model.DoesNotExist("{}(id={}) does not exist.".format(self.model.__name__, id))

        return qs.first()["pipeline_template__creator"]

    def create_pipeline_template(self, **kwargs):
        pipeline_tree = kwargs["pipeline_tree"]
        replace_template_id(self.model, pipeline_tree)
        pipeline_template_data = {
            "name": kwargs["name"],
            "creator": kwargs["creator"],
            "description": kwargs["description"],
        }

        pipeline_web_tree = PipelineWebTreeCleaner(pipeline_tree)
        pipeline_web_tree.clean()

        pipeline_template = PipelineTemplate.objects.create_model(pipeline_tree, **pipeline_template_data)

        # create node in template
        NodeInTemplate.objects.create_nodes_in_template(pipeline_template, pipeline_web_tree.origin_data)
        return pipeline_template

    def export_templates(self, template_id_list, **kwargs):
        template_source_type = PROJECT if self.model.__name__ == "TaskTemplate" else COMMON
        templates = list(self.filter(id__in=template_id_list).select_related("pipeline_template").values())
        pipeline_template_id_list = []
        # YAML 的引用使用流程定义 ID；DAT 的导入协议仍使用业务表主键。
        key = "pipeline_template_id" if kwargs.get("for_yaml") else "id"
        template = {}
        for tmpl in templates:
            if tmpl["pipeline_template_id"] is None:
                raise FlowExportError(_("流程导出失败: 流程 [{}] 缺少关联的流程定义, 请先修复该流程").format(tmpl["id"]))
            pipeline_template_id_list.append(tmpl["pipeline_template_id"])
            tmpl["pipeline_template_str_id"] = tmpl["pipeline_template_id"]
            template[tmpl[key]] = tmpl

        try:
            pipeline_temp_data = PipelineTemplateWebWrapper.export_templates(pipeline_template_id_list)
        except SubprocessExpiredError as e:
            raise FlowExportError(str(e))

        # 同一流程模板可能因为引用了多个版本而以不同的导出键存在，这里需要取回其原始模板 ID
        all_template_ids = {template_info["template_id"] for template_info in pipeline_temp_data["template"].values()}
        additional_template_id = all_template_ids - set(pipeline_template_id_list)
        subprocesses = self.filter(pipeline_template_id__in=additional_template_id)
        if template_source_type == PROJECT:
            subprocesses = subprocesses.filter(project_id=kwargs["project_id"], is_deleted=False)
        subprocess_temp_list = list(subprocesses.values())

        # 项目流程下导出才会处理项目流程中引用了公共流程的情况
        if template_source_type == PROJECT and len(subprocess_temp_list) < len(additional_template_id):
            common_template_model = apps.get_model("template", "CommonTemplate")
            project = apps.get_model("core", "Project").objects.get(pk=kwargs["project_id"])
            common_children = common_template_model.objects.visible_to(project.tenant_id).filter(
                pipeline_template_id__in=additional_template_id
            )
            for child in common_children:
                if not common_template_model.objects.check_template_project_scope(str(project.pk), child)["result"]:
                    raise FlowExportError(_("公共子流程不在当前项目使用范围内"))
            # DAT 按数字 ID 关联业务记录，子流程引用另用流程定义 ID。冲突时仅给公共子流程
            # 分配包内负数 ID，保留项目流程原 ID 及轻应用、计划任务的关联。
            project_ids = set(template) | {row["id"] for row in subprocess_temp_list}
            for row in common_children.values():
                if key == "id" and row["id"] in project_ids:
                    row["id"] = -row["id"]
                subprocess_temp_list.append(row)
            if {row["pipeline_template_id"] for row in subprocess_temp_list} != additional_template_id:
                raise FlowExportError(_("流程包含不存在或当前项目不可用的子流程"))

        for sub_temp in subprocess_temp_list:
            sub_temp["pipeline_template_str_id"] = sub_temp["pipeline_template_id"]
            template[sub_temp[key]] = sub_temp

        result = {
            # 项目流程也可能携带全租户公共子流程。无租户上下文时不导出固定通知配置。
            "template": {pk: filter_shared_notifications(row, kwargs.get("tenant_id")) for pk, row in template.items()},
            "pipeline_template_data": pipeline_temp_data,
            "exporter_version": TEMPLATE_EXPORTER_VERSION,
            "template_source": template_source_type,
        }

        if kwargs.get("export_clocked_task"):
            # 导出计划任务
            clocked_task_cls = apps.get_model("clocked_task", "ClockedTask")
            clocked_tasks = []
            for clocked_task_obj in clocked_task_cls.objects.filter(
                template_source=template_source_type, template_id__in=template_id_list
            ):
                clocked_tasks.append(
                    {
                        "id": clocked_task_obj.id,
                        "project_id": clocked_task_obj.project_id,
                        "template_id": clocked_task_obj.template_id,
                        "template_name": clocked_task_obj.template_name,
                        "template_source": clocked_task_obj.template_source,
                        "task_name": clocked_task_obj.task_name,
                        "task_params": json.loads(clocked_task_obj.task_params),
                        "plan_start_time": clocked_task_obj.plan_start_time.strftime(
                            PipelineTemplateWebWrapper.SERIALIZE_DATE_FORMAT
                        ),
                        "edit_time": clocked_task_obj.edit_time.strftime(
                            PipelineTemplateWebWrapper.SERIALIZE_DATE_FORMAT
                        ),
                        "create_time": clocked_task_obj.create_time.strftime(
                            PipelineTemplateWebWrapper.SERIALIZE_DATE_FORMAT
                        ),
                        "editor": clocked_task_obj.editor,
                        "creator": clocked_task_obj.creator,
                    }
                )
            result["clocked_task"] = clocked_tasks

        if not kwargs.get("export_template_scheme"):
            # 子流程选中的方案是执行依赖。默认只保留这些方案，避免复制无关方案。
            definitions = pipeline_temp_data["template"]
            required = self._subprocess_scheme_ids(definitions)
            for tid, definition in definitions.items():
                schemes = definition.pop("schemes", [])
                if tid in required:
                    definition["schemes"] = [s for s in schemes if str(s["id"]) in required[tid]]

        return result

    @staticmethod
    def _subprocess_scheme_ids(definitions):
        required = defaultdict(set)
        for definition in definitions.values():
            for node in definition["tree"]["activities"].values():
                if node["type"] == "SubProcess" and node.get("scheme_id_list"):
                    selected = {str(pk) for pk in node["scheme_id_list"]} - {"0"}
                    if selected:
                        required[node["template_id"]].update(selected)
        return required

    @staticmethod
    def _extra_version_keys(template_data):
        # DAT 业务记录按流程去重，同一子流程的其他版本只在流程定义里有独立的导出键。
        business_keys = {row["pipeline_template_str_id"] for row in template_data["template"].values()}
        return sorted(set(template_data["pipeline_template_data"]["template"]) - business_keys)

    def _version_targets(self, keys, scope, lock=False):
        # 只有版本导出键唯一对应当前范围内的业务记录时才能复用。
        definitions = PipelineTemplate.objects.filter(template_id__in=keys)
        rows = self.filter(pipeline_template_id__in=keys, **scope)
        if lock:
            definitions = definitions.select_for_update()
            rows = rows.select_for_update()
        else:
            rows = rows.select_related("pipeline_template")
        occupied = set(definitions.values_list("template_id", flat=True))
        targets = {row.pipeline_template_id: row for row in rows}
        return targets, occupied == set(targets) and len(targets) == len(rows)

    def import_operation_check(self, template_data, extra_filters=None, version_scope=None):
        template = template_data["template"]
        pipeline_template = template_data["pipeline_template_data"]["template"]

        new_template = []
        for tmpl in list(template.values()):
            str_id = tmpl["pipeline_template_str_id"]
            pipeline = pipeline_template[str_id]
            new_template.append({"id": tmpl["id"], "name": pipeline["name"]})

        override_template = []
        existed_filters = {"pk__in": list(template.keys()), "is_deleted": False}
        if extra_filters:
            existed_filters.update(extra_filters)
        existed_templates = self.filter(**existed_filters).select_related("pipeline_template")
        for tmpl in existed_templates:
            override_template.append(
                {"id": tmpl.id, "name": tmpl.pipeline_template.name, "template_id": tmpl.pipeline_template.template_id}
            )

        can_override = True
        keys = self._extra_version_keys(template_data)
        if keys:
            targets, can_override = self._version_targets(keys, version_scope or {})
            # 同一记录不能既作为普通流程又作为额外版本被覆盖。
            if {str(row.pk) for row in targets.values()}.intersection(str(pk) for pk in template):
                can_override = False
            for key in keys:
                target = targets.get(key)
                # 首次覆盖需新建；重复覆盖按真实业务 ID 请求编辑权限。软删除按新建处理。
                tid = key
                if can_override and target and not target.is_deleted:
                    tid = target.pk
                    override_template.append({"id": tid, "name": target.name, "template_id": key})
                new_template.append({"id": tid, "name": pipeline_template[key]["name"]})

        return {
            "can_override": can_override,
            "new_template": new_template,
            "override_template": override_template if can_override else [],
        }

    @transaction.atomic
    def _perform_import(self, template_data, check_info, override, defaults_getter, operator, version_scope=None):
        template = template_data["template"]
        tid_to_reuse = {}

        if not override:
            # 旧 DAT 可能只保存了方案 ID。新建流程不能沿用源环境的 ID，也不能静默取消选择。
            definitions = template_data["pipeline_template_data"].get("template", {})
            for tid, selected in self._subprocess_scheme_ids(definitions).items():
                if tid in definitions and not selected.issubset(
                    str(s["id"]) for s in definitions[tid].get("schemes", [])
                ):
                    return {
                        "result": False,
                        "message": _("子流程「{}」缺少引用的执行方案，请在源流程确认方案后重新导出").format(definitions[tid]["name"]),
                        "data": 0,
                        "code": err_code.INVALID_OPERATION.code,
                    }

        version_targets = {}
        version_keys = self._extra_version_keys(template_data)
        if override:
            # 普通流程按业务 ID 复用；额外版本的导出键本身就是目标流程定义 ID。
            by_id = {int(pk): row["pipeline_template_str_id"] for pk, row in template.items()}
            approved_versions = {}
            for row in check_info["override_template"]:
                if row["id"] in by_id:
                    tid_to_reuse[by_id[row["id"]]] = row["template_id"]
                else:
                    approved_versions[row["template_id"]] = row["id"]
            if version_keys:
                version_targets, valid = self._version_targets(version_keys, version_scope or {}, lock=True)
                current = {key: obj.pk for key, obj in version_targets.items() if not obj.is_deleted}
                if not valid or current != approved_versions:
                    return {
                        "result": False,
                        "message": _("子流程版本已被占用或发生变化，请重新检查后导入"),
                        "data": None,
                        "code": err_code.INVALID_OPERATION.code,
                    }

        if version_keys:
            source_by_original_id = {}
            for td in template.values():
                source_by_original_id.setdefault(td["pipeline_template_id"], td)
            for version_key in version_keys:
                pipeline_info = template_data["pipeline_template_data"]["template"][version_key]
                source = source_by_original_id.get(pipeline_info["template_id"])
                if source is None or str(version_key).isdigit() or version_key in tid_to_reuse.values():
                    # 正常情况下孤儿导出键必然能通过 template_id 找到同源的兄弟业务记录；找不到说明导出数据
                    # 不完整或已损坏。此处不做静默跳过（会得到不完整的导入结果，后续展示/执行时再报 500），
                    # 直接返回明确错误给前端，便于定位问题。
                    message = _(
                        "流程导入失败: 导出数据中的子流程(export_key={export_key}, template_id={template_id})"
                        "找不到对应的原始业务记录, 导出文件可能已损坏或不完整 | _perform_import"
                    ).format(export_key=version_key, template_id=pipeline_info["template_id"])
                    logger.error(message)
                    return {
                        "result": False,
                        "message": message,
                        "data": None,
                        "code": err_code.UNKNOWN_ERROR.code,
                    }
                version_dict = copy.deepcopy(source)
                version_dict["pipeline_template_str_id"] = version_key
                template[version_key] = version_dict

        create_only = set(version_keys) - set(version_targets) if override else set()
        # import pipeline template first
        try:
            with transaction.atomic():
                id_map = PipelineTemplateWebWrapper.import_templates(
                    template_data["pipeline_template_data"],
                    override=override,
                    tid_to_reuse=tid_to_reuse,
                    create_only=create_only,
                )
        except SchemeImportError as exc:
            return {"result": False, "message": str(exc), "data": 0, "code": err_code.INVALID_OPERATION.code}
        old_id_to_new_id = id_map[PipelineTemplateWebWrapper.ID_MAP_KEY]

        new_objects = []
        new_objects_template_ids = set()

        # A restored row keeps its ID, but may point to a different pipeline template.
        restored = []
        deleted_ids = set()
        if override:
            numeric_keys = [key for key in template if str(key).isdigit()]
            numeric_keys.extend(obj.pk for obj in version_targets.values())
            deleted = self.model.objects.filter(id__in=numeric_keys, is_deleted=True)
            deleted_ids = set(deleted.select_for_update().values_list("id", flat=True))

        new_pipeline_template_id__old_tid_map = {}
        for tid, template_dict in list(template.items()):
            new_pipeline_template_id = old_id_to_new_id[template_dict["pipeline_template_str_id"]]
            new_pipeline_template_id__old_tid_map[new_pipeline_template_id] = tid
            template_dict["pipeline_template_id"] = new_pipeline_template_id
            defaults = defaults_getter(template_dict)
            # use update or create to avoid id conflict
            if override and tid in create_only:
                self.create(**defaults)
                new_objects_template_ids.add(new_pipeline_template_id)
            elif override:
                target_id = version_targets[tid].pk if tid in version_targets else tid
                obj, created = self.update_or_create(id=target_id, defaults=defaults)
                if created:
                    new_objects_template_ids.add(new_pipeline_template_id)
                elif obj.pk in deleted_ids and not obj.is_deleted:
                    restored.append(obj)
                    new_objects_template_ids.add(new_pipeline_template_id)
            else:
                new_objects.append(self.model(**defaults))
                new_objects_template_ids.add(new_pipeline_template_id)

        # update creator when templates are created
        PipelineTemplate.objects.filter(template_id__in=new_objects_template_ids).update(creator=operator)

        if restored and not backend_class().local_creator:
            # update_or_create emits created=False, so the ordinary creation signal skips these rows.
            batch_create.send(self.model, instance=restored, creator=operator)

        # update flows map
        flows = {info["id"]: info["name"] for info in check_info["new_template"]}

        if not override:
            self.model.objects.bulk_create(new_objects)

            create_templates = list(self.model.objects.filter(pipeline_template_id__in=new_objects_template_ids))

            # create flows map
            flows = {tmp.id: tmp.name for tmp in create_templates}

            # send_signal
            if create_templates:
                batch_create.send(self.model, instance=create_templates, creator=operator)

        template_recreated_info = defaultdict(dict)
        template_source_type = PROJECT if self.model.__name__ == "TaskTemplate" else COMMON
        created_template_objs = self.model.objects.filter(
            pipeline_template_id__in=new_pipeline_template_id__old_tid_map.keys()
        )

        # 建立新老流程模板的映射关系
        # 保留 template_source_type 的原因：后续导入项目流程所依赖的「公共流程」，可能不再以项目流程的方式导入，预留区分
        for created_template_obj in created_template_objs:
            new_tid = created_template_obj.id
            old_tid = new_pipeline_template_id__old_tid_map[created_template_obj.pipeline_template_id]
            template_recreated_info[template_source_type][old_tid] = {
                "id": new_tid,
                "export_data": template[old_tid],
                "import_data": {
                    "id": new_tid,
                    "name": created_template_obj.name,
                    "pipeline_template_id": created_template_obj.pipeline_template_id,
                },
            }

        id_map["template_recreated_info"] = template_recreated_info

        if override:
            # 审计只接受真实业务 ID。首次覆盖或恢复时，用写入结果替换预检中的临时版本键。
            for old_tid, recreated_info in template_recreated_info.get(template_source_type, {}).items():
                if not str(old_tid).isdigit():
                    flows.pop(old_tid, None)
                    flows[recreated_info["id"]] = recreated_info["import_data"]["name"]

        return {
            "result": True,
            "data": {"count": len(template), "flows": flows},
            "id_map": id_map,
            "message": "Successfully imported %s flows" % len(template),
            "code": err_code.SUCCESS.code,
        }

    def check_templates_subprocess_expired(self, tmpl_and_pipeline_id):
        # fetch all template relationship in template_ids
        pipeline_tmpl_ids = [item["pipeline_template_id"] for item in tmpl_and_pipeline_id]
        subproc_infos = TemplateRelationship.objects.filter(ancestor_template_id__in=pipeline_tmpl_ids)

        # get all subprocess reference template's version
        subproc_templ = [info.descendant_template_id for info in subproc_infos]
        tmpl_versions = TemplateCurrentVersion.objects.filter(template_id__in=subproc_templ)

        # comparison data prepare
        tmpl_version_map = {ver.template_id: ver.current_version for ver in tmpl_versions}
        tmpl_id_map = {item["pipeline_template_id"]: item["id"] for item in tmpl_and_pipeline_id}

        # compare
        subproc_expired_templ = set()
        for info in subproc_infos:
            if info.descendant_template_id not in tmpl_version_map or info.always_use_latest:
                continue
            if info.version != tmpl_version_map.get(info.descendant_template_id):
                subproc_expired_templ.add(info.ancestor_template_id)

        return [tmpl_id_map[pid] for pid in subproc_expired_templ]


class BaseTemplate(models.Model):
    """
    @summary: base abstract template，without containing business info
    """

    category = models.CharField(_("模板类型"), choices=TASK_CATEGORY, max_length=255, default="Default")
    pipeline_template = models.ForeignKey(
        PipelineTemplate, blank=True, null=True, on_delete=models.SET_NULL, to_field="template_id"
    )
    collector = models.ManyToManyField(settings.AUTH_USER_MODEL, verbose_name=_("收藏模板的人"), blank=True)
    notify_type = models.CharField(_("流程事件通知方式"), max_length=128, default="[]")
    # 形如 json.dumps({'receiver_group': ['Maintainers'], 'more_receiver': 'username1,username2'})
    notify_receivers = models.TextField(_("流程事件通知人"), default="{}")
    time_out = models.IntegerField(_("流程超时时间(分钟)"), default=20)
    is_deleted = models.BooleanField(_("是否删除"), default=False)
    ai_notify_type = models.JSONField(_("AI分析个人通知方式"), default=dict)
    ai_notify_group = models.JSONField(_("AI分析群聊通知配置"), default=dict)

    class Meta:
        # abstract would not be inherited automatically
        abstract = True
        ordering = ["-id"]

    def delete(self, real_delete=False):
        if real_delete:
            return super().delete()
        setattr(self, "is_deleted", True)
        self.save()

    @property
    def category_name(self):
        return self.get_category_display()

    @property
    def creator(self):
        return self.pipeline_template.creator

    @property
    def creator_name(self):
        return convert_readable_username(self.pipeline_template.creator)

    @property
    def editor_name(self):
        if self.pipeline_template and self.pipeline_template.editor:
            return convert_readable_username(self.pipeline_template.editor)
        else:
            return ""

    @property
    def name(self):
        return self.pipeline_template.name if self.pipeline_template else ""

    @property
    def create_time(self):
        return self.pipeline_template.create_time

    @property
    def edit_time(self):
        return self.pipeline_template.edit_time or self.create_time

    @property
    def pipeline_tree(self):
        tree = self.pipeline_template.data
        replace_template_id(self.__class__, tree, reverse=True)
        # add nodes attr
        pipeline_web_clean = PipelineWebTreeCleaner(tree)
        nodes = NodeInTemplate.objects.filter(template_id=self.pipeline_template.template_id, version=self.version)
        nodes_attr = NodeAttr.get_nodes_attr(nodes, "template")
        pipeline_web_clean.to_web(nodes_attr)
        return tree

    @property
    def template_id(self):
        return self.id

    @property
    def subprocess_info(self):
        info = self.pipeline_template.subprocess_version_info
        pipeline_temp_ids = [item["descendant_template_id"] for item in info["details"]]
        templates = fetch_templates_info(
            pipeline_temp_ids,
            fetch_fields=("id", "pipeline_template_id"),
            appointed_template_type=COMMON if self.__class__.__name__ == "CommonTemplate" else None,
        )
        pid_to_tid = {item["pipeline_template_id"]: item["id"] for item in templates}
        for subprocess_info in info["details"]:
            subprocess_info["template_id"] = pid_to_tid[subprocess_info.pop("descendant_template_id")]

        return info

    @property
    def version(self):
        return self.pipeline_template.version

    @property
    def subprocess_has_update(self):
        return self.pipeline_template.subprocess_has_update

    @property
    def template_wrapper(self):
        return PipelineTemplateWebWrapper(self.pipeline_template)

    @property
    def has_subprocess(self):
        return self.pipeline_template.has_subprocess

    def _reference(self, tenant_id, **fields):
        # 删除检查必须看到全部引用，但只能向流程所属租户返回本租户的详情。
        if hasattr(self, "owner_tenant_id") and tenant_id != self.owner_tenant_id:
            return {"id": None, "name": str(_("该流程已被其他租户引用"))}
        return fields

    def referencer(self):
        pipeline_template_referencer = self.pipeline_template.referencer()
        if not pipeline_template_referencer:
            return []

        task_template_cls = apps.get_model("tasktmpl3", "TaskTemplate")
        task_template_qs = task_template_cls.objects.filter(
            pipeline_template_id__in=pipeline_template_referencer, is_deleted=False
        ).values("id", "pipeline_template__name", "project__id", "project__name", "project__tenant_id")
        result = [
            self._reference(
                template_info["project__tenant_id"],
                template_type=PROJECT,
                id=template_info["id"],
                name=template_info["pipeline_template__name"],
                project_id=template_info["project__id"],
                project_name=template_info["project__name"],
            )
            for template_info in task_template_qs
        ]

        if self.__class__.__name__ == "CommonTemplate":
            common_template_qs = self.__class__.objects.filter(
                pipeline_template_id__in=pipeline_template_referencer, is_deleted=False
            ).select_related("pipeline_template")
            result.extend(
                self._reference(
                    parent.owner_tenant_id,
                    template_type=COMMON,
                    id=parent.pk,
                    name=parent.name,
                    project_scope=parent.extra_info["project_scope"],
                )
                for parent in common_template_qs
            )
        return result

    def referencer_appmaker(self):
        if not hasattr(self, "appmaker_set"):
            return []

        appmaker_referencer = self.appmaker_set.filter(is_deleted=False).values("id", "name")
        if not appmaker_referencer.exists():
            return []

        return appmaker_referencer

    def referencer_clocked_task(self):
        clocked_task_referencer = ClockedTask.objects.filter(
            template_id=self.id,
            template_source=COMMON if self.__class__.__name__ == "CommonTemplate" else PROJECT,
            state=CLOCKED_TASK_NOT_STARTED,
        ).values("id", "task_name", "project_id")
        projects = {row["project_id"] for row in clocked_task_referencer}
        tenants = {}
        if projects and hasattr(self, "owner_tenant_id"):
            project_cls = apps.get_model("core", "Project")
            tenants = dict(project_cls.objects.filter(pk__in=projects).values_list("pk", "tenant_id"))
        return [
            self._reference(tenants.get(row["project_id"]), id=row["id"], name=row["task_name"])
            for row in clocked_task_referencer
        ]

    def referencer_periodic_task(self):
        periodic_task_cls = apps.get_model("periodictask", "PeriodicTask")
        periodic_task_referencer = periodic_task_cls.objects.filter(
            template_id=self.id, template_source=COMMON if self.__class__.__name__ == "CommonTemplate" else PROJECT
        ).values("id", "task__name", "project__tenant_id")
        return [
            self._reference(row["project__tenant_id"], id=row["id"], name=row["task__name"])
            for row in periodic_task_referencer
        ]

    def get_clone_pipeline_tree(self):
        clone_tree = self.pipeline_template.clone_data()
        replace_template_id(self.__class__, clone_tree, reverse=True)
        return clone_tree

    def get_form(self, version=None):
        return self.template_wrapper.get_form(version)

    def get_outputs(self, version=None):
        return self.template_wrapper.get_outputs(version)

    def user_collect(self, username, method):
        user_model = get_user_model()
        user = user_model.objects.get(username=username)
        if method == "add":
            self.collector.add(user)
        else:
            self.collector.remove(user)
        self.save()
        return {"result": True, "data": ""}

    def get_pipeline_tree_by_version(self, version=None):
        tree = self.pipeline_template.data_for_version(version)
        replace_template_id(self.__class__, tree, reverse=True)
        # add nodes attr
        pipeline_web_clean = PipelineWebTreeCleaner(tree)
        nodes = NodeInTemplate.objects.filter(template_id=self.pipeline_template.template_id, version=self.version)
        nodes_attr = NodeAttr.get_nodes_attr(nodes, "template")
        pipeline_web_clean.to_web(nodes_attr)
        return tree


class DefaultTemplateScheme(models.Model):
    project_id = models.IntegerField(default=-1, help_text="项目ID，-1代表公共流程")
    template_id = models.IntegerField(help_text="流程ID")
    default_scheme_ids = models.TextField(help_text="默认执行方案组合ID拼接结果，用`,`分隔", null=True, blank=True)

    class Meta:
        verbose_name = "默认执行方案"
        unique_together = ("project_id", "template_id")
