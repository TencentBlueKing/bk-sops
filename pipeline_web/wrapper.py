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
import datetime
import hashlib
import logging
from typing import Dict, Set, Tuple

import ujson as json
from django.apps import apps
from django.conf import settings
from django.db.models import Q
from django.utils.translation import gettext_lazy
from pipeline.exceptions import PipelineException
from pipeline.models import PipelineTemplate, Snapshot, TemplateScheme
from pipeline.parser.utils import replace_all_id
from pipeline.utils.uniqid import uniqid

from gcloud.constants import TENANT_MODE_GLOBAL
from gcloud.template_base.utils import replace_template_id
from gcloud.utils.algorithms import topology_sort
from pipeline_web.constants import PWE
from pipeline_web.core.abstract import NodeAttr
from pipeline_web.core.models import NodeInTemplate
from pipeline_web.drawing_new.drawing import draw_pipeline
from pipeline_web.parser.clean import PipelineWebTreeCleaner
from pipeline_web.preview_base import PipelineTemplateWebPreviewer
from pipeline_web.scheme_import import SchemeImportError, resolve_scheme, scheme_nodes

WEB_TREE_FIELDS = {"location", "line"}

logger = logging.getLogger("root")


class _ExportKeys(object):
    """管理一次流程导出中「模板 + 版本」到「导出键」的映射

    同一个子流程模板可能被不同的父流程引用到不同版本，导出时需要把这些版本当作互不相同的子流程分别导出，
    否则内容会相互覆盖导致版本丢失。为保证与历史导出数据的兼容，模板首次出现的版本沿用模板 ID 作为导出键，
    其余版本使用新生成的唯一键，导入时会被当作一个新的子流程处理。

    @note 导出键会作为导入时的 template_id 使用，长度不能超过 PipelineTemplate.template_id 的 32 个字符限制
    """

    def __init__(self):
        self._version__key: Dict[Tuple[str, str], str] = {}
        self._used_keys: Set[str] = set()

    def get(self, template_id: str, version: str) -> str:
        """
        获取模板指定版本在本次导出中的唯一键
        @param template_id: 模板 ID
        @param version: 需要导出的模板版本
        @return: 导出键
        """
        version_key = (template_id, version)
        if version_key in self._version__key:
            return self._version__key[version_key]

        export_key = template_id
        # 模板 ID 已被同模板的其他版本占用时，生成新的唯一键
        while export_key in self._used_keys:
            export_key = uniqid()

        self._version__key[version_key] = export_key
        self._used_keys.add(export_key)
        return export_key


class PipelineTemplateWebWrapper(object):
    SERIALIZE_DATE_FORMAT = "%Y-%m-%d %H:%M:%S %Z"
    ID_MAP_KEY = "id_to_id"

    def __init__(self, template):
        self.template = template

    def get_form(self, version=None):
        """
        获取模板中用于渲染前端表单的变量
        @param version: 模板版本
        @return: 用于渲染表单的变量信息
        """
        data = self.template.data_for_version(version)

        form = {}
        for key, var_info in list(data["constants"].items()):
            if var_info["show_type"] == "show":
                form[key] = var_info
        return form

    def get_outputs(self, version=None):
        """
        获取模板的所有输出参数
        @param version: 模板版本
        @return: 输出参数信息
        """
        data = self.template.data_for_version(version)

        if "constants" not in data:
            return {}

        outputs_key = data["outputs"]
        outputs = {}
        for key in outputs_key:
            if key in data["constants"]:
                outputs[key] = data["constants"][key]
        return outputs

    @classmethod
    def unfold_subprocess(cls, pipeline_data, template_model, project=None):
        """展开 pipeline 数据中所有的子流程

        :param pipeline_data: pipeline tree
        :type pipeline_data: dict
        :param project: 执行项目，展开公共子流程时校验使用范围并绑定业务
        :param template_model: 用于获取子流程 tree 的 Model
        :type template_model: TaskTemplate or CommonTemplate
        """

        def _unfold_subprocess(pipeline_data, template_model, recursive_limit):
            """内部递归调用函数

            :param pipeline_data: pipeline tree
            :type pipeline_data: dict
            :param template_model: 用于获取子流程 tree 的 Model
            :type template_model: TaskTemplate or CommonTemplate
            :param recursive_limit: 最大递归层数
            :type recursive_limit: int
            """
            if recursive_limit >= settings.TEMPLATE_MAX_RECURSIVE_NUMBER:
                raise PipelineException("Template recursive number exceeds limit.")

            activities = pipeline_data[PWE.activities]

            for act_id, act in list(activities.items()):
                if act[PWE.type] == PWE.SubProcess:
                    always_use_latest = act.get("always_use_latest", False)
                    if always_use_latest:
                        version = None
                    else:
                        version = act.get("version")
                    common_model = apps.get_model("template", "CommonTemplate")
                    subprocess_template_model = (
                        common_model if act.get("template_source") == "common" else template_model
                    )
                    child = None
                    if project is not None and subprocess_template_model is common_model:
                        try:
                            child = common_model.objects.usable_by(project, pipeline_id=act["template_id"])
                        except common_model.DoesNotExist as exc:
                            raise PipelineException("Common subprocess is unavailable for this project") from exc
                        template = child
                    else:
                        filters = {"pipeline_template__template_id": act["template_id"]}
                        if project is not None:
                            filters.update(project=project, is_deleted=False)
                        try:
                            template = subprocess_template_model.objects.get(**filters)
                        except subprocess_template_model.DoesNotExist as exc:
                            raise PipelineException("Subprocess is unavailable for this project") from exc
                    subproc_data = template.get_pipeline_tree_by_version(version)

                    supplied = set()
                    if "constants" in subproc_data:
                        # 处理子流程中为下拉框并且隐藏的变量:
                        for key, constant in subproc_data.get("constants", {}).items():
                            # 如果是下拉框并且设置了隐藏, 则自动获取默认值
                            if constant.get("is_meta") and constant.get("show_type") == "hide":
                                constant["value"] = constant.get("value", {}).get("default")

                        subproc_inputs = act.pop("constants")
                        # replace show constants with inputs
                        subproc_constants = {}
                        for key, info in subproc_inputs.items():
                            if child is not None and child.tenant_mode == TENANT_MODE_GLOBAL:
                                # 父流程快照可能已过期。共享子流程只接收可见输入值，参数定义以子流程为准。
                                field = subproc_data["constants"].get(key)
                                if (
                                    field
                                    and field.get("show_type") == "show"
                                    and field.get("source_type") != "component_outputs"
                                    and "value" in info
                                ):
                                    field["value"] = info["value"]
                                    supplied.add(key)
                                continue
                            # ignore expired parent constants data
                            if always_use_latest and key not in subproc_data["constants"]:
                                continue
                            if "form" in info:
                                info.pop("form")

                            # keep source_info consist with subprocess latest version
                            if always_use_latest:
                                info["source_info"] = subproc_data["constants"][key]["source_info"]

                            subproc_constants[key] = info

                        subproc_data["constants"].update(subproc_constants)

                    if child is not None:
                        child.bind_business(subproc_data, project, supplied=supplied)
                    replace_template_id(subprocess_template_model, subproc_data)

                    # 需要将父流程中修改的 constants 传到子流程的 act constants 中
                    # 根据执行方案创建子流程实例
                    scheme_id_list = act.get("scheme_id_list", [])
                    exclude_task_nodes_id = PipelineTemplateWebPreviewer.get_template_exclude_task_nodes_with_schemes(
                        subproc_data, scheme_id_list, template_id=template.pipeline_template.id
                    )
                    PipelineTemplateWebPreviewer.preview_pipeline_tree_exclude_task_nodes(
                        subproc_data, exclude_task_nodes_id, False
                    )

                    _unfold_subprocess(subproc_data, subprocess_template_model, recursive_limit=recursive_limit + 1)

                    subproc_data["id"] = act_id
                    act["pipeline"] = subproc_data

        try:
            return _unfold_subprocess(pipeline_data, template_model, recursive_limit=0)
        except Exception as e:
            logger.error(
                f"[unfold_subprocess] pipeline with start_event "
                f'{pipeline_data.get("start_event", {}).get("id")} error: {e}'
            )
            raise

    @classmethod
    def _export_template(cls, template_obj, subprocess, refs, template_versions, export_keys, version=None):
        """
        导出模板 wrapper 函数
        @param template_obj: 需要导出的模板
        @param subprocess: 子流程记录字典，键为流程在本次导出中的唯一键
        @param refs: 引用关系记录字典: 被引用模板 -> 引用模板 -> 引用节点
        @param template_versions: 导出键 -> (模板 ID, 实际导出使用的版本)，用于导出后获取对应版本的节点属性
        @param export_keys: 本次导出使用的导出键管理器
        @param version: 需要导出的模板版本，为空时导出最新版本；导出子流程时使用父流程节点中记录的版本
        @return: 该模板在本次导出中的唯一键
        """
        if version:
            snapshot = Snapshot.objects.filter(md5sum=version).order_by("-id").first()
            if snapshot is not None:
                tree = snapshot.data
            else:
                # 兼容历史脏数据：指定版本的快照不存在时回退到最新版本，避免阻塞导出
                logger.warning(
                    "[_export_template] template %s version %s snapshot not found, fallback to latest version.",
                    template_obj.template_id,
                    version,
                )
                version = None
        if not version:
            version = template_obj.version
            tree = template_obj.data

        # 同一子流程模板可能被引用到多个版本，使用不同的导出键区分，避免内容相互覆盖
        export_key = export_keys.get(template_obj.template_id, version)
        # 记录导出数据实际使用的版本，用于导出后获取对应版本的节点属性
        template_versions[export_key] = (template_obj.template_id, version)
        template = {
            "id": template_obj.id,
            "create_time": template_obj.create_time.strftime(cls.SERIALIZE_DATE_FORMAT),
            "edit_time": template_obj.edit_time.strftime(cls.SERIALIZE_DATE_FORMAT),
            "creator": template_obj.creator,
            "description": template_obj.description,
            "editor": template_obj.editor,
            "is_deleted": template_obj.is_deleted,
            "name": template_obj.name,
            "template_id": template_obj.template_id,
            # 执行方案
            "schemes": list(
                TemplateScheme.objects.filter(template_id=template_obj.id).values(
                    "id", "unique_id", "name", "data", "template_id"
                )
            ),
        }
        # 提前写入导出数据，保证导出顺序中父流程位于其子流程之前（与历史导出数据顺序保持一致）
        subprocess[export_key] = template

        for act_id, act in list(tree[PWE.activities].items()):
            if act[PWE.type] == PWE.SubProcess:
                subprocess_obj = PipelineTemplate.objects.get(template_id=act["template_id"])
                # 子流程节点勾选「总是使用最新版本」时导出最新版本，否则按父流程节点中记录的子流程版本导出
                subprocess_version = None if act.get("always_use_latest") else act.get("version")
                subprocess_key = cls._export_template(
                    subprocess_obj, subprocess, refs, template_versions, export_keys, version=subprocess_version
                )
                # record referencer id
                # referenced template -> referencer -> reference act
                refs.setdefault(subprocess_key, {}).setdefault(export_key, set()).add(act_id)
                # 父流程节点指向子流程的导出键，导入时据此还原引用关系
                act["template_id"] = subprocess_key
                # 因为只会导入同一业务下，所以导出时抹去原环境子流程的类型信息
                if "template_source" in act:
                    act.pop("template_source")

        template["tree"] = tree
        return export_key

    @classmethod
    def export_templates(cls, template_id_list):
        """
        导出模板接口
        @param template_id_list: 需要导出的模板 id 列表
        @return: 模板数据
        """
        data = {"template": {}, "refs": {}}
        template_objs = list(
            PipelineTemplate.objects.filter(template_id__in=template_id_list).select_related("snapshot")
        )
        template_versions = {}
        export_keys = _ExportKeys()

        # 为所有显式选中的流程预留「当前版本」的原模板 ID。
        # 若递归导出子流程时先一步占用了原 ID（子流程被父流程以历史版本引用），
        # 显式选中的流程（其当前版本）会被分配新 ID，覆盖导入后原 ID 对应的数据实际是历史版本，
        # 导致当前版本被当成另一条新流程，原子流程被回退到历史版本。
        for template_obj in template_objs:
            export_keys.get(template_obj.template_id, template_obj.version)

        for template_obj in template_objs:
            cls._export_template(template_obj, data["template"], data["refs"], template_versions, export_keys)

        # add nodes attr
        # 同一模板的不同版本可能保留相同的 node_id，按「模板 ID + 版本」分别查询、分别恢复节点属性，
        # 避免不同版本的节点属性（如标签）互相覆盖
        template_id_version_pairs = set(template_versions.values())
        nodes_attr_by_version = {}
        if template_id_version_pairs:
            node_conditions = Q()
            for template_id, template_version in template_id_version_pairs:
                node_conditions = node_conditions | (Q(template_id=template_id) & Q(version=template_version))
            nodes = NodeInTemplate.objects.filter(node_conditions)
            # 统一批量查询节点属性（标签等），避免逐版本重复查询
            NodeAttr.get_nodes_attr(nodes, "template")
            for node in nodes:
                nodes_attr_by_version.setdefault((node.template_id, node.version), {})[node.node_id] = node.attrs

        for export_key, template in data["template"].items():
            template_id, template_version = template_versions[export_key]
            nodes_attr = nodes_attr_by_version.get((template_id, template_version), {})
            pipeline_web_clean = PipelineWebTreeCleaner(template["tree"])
            pipeline_web_clean.to_web(nodes_attr)

        # convert set to list
        for be_ref, ref_info in list(data["refs"].items()):
            for tmp_key in ref_info:
                data["refs"][be_ref][tmp_key] = list(data["refs"][be_ref][tmp_key])

        return data

    @classmethod
    def _kwargs_for_template_dict(cls, template_dict, include_str_id):
        """
        根据模板数据字典返回创建模板所需的关键字参数
        @param template_dict: 模板数据字典
        @param include_str_id: 数据中是否包括模板 ID
        @return: 关键字参数字典
        """
        snapshot = Snapshot.objects.create_snapshot(template_dict["tree"])
        defaults = {
            "name": template_dict["name"],
            "create_time": datetime.datetime.strptime(template_dict["create_time"], cls.SERIALIZE_DATE_FORMAT),
            "description": template_dict["description"],
            "editor": template_dict["editor"],
            "edit_time": datetime.datetime.strptime(template_dict["edit_time"], cls.SERIALIZE_DATE_FORMAT),
            "snapshot": snapshot,
        }
        if include_str_id:
            defaults["template_id"] = template_dict["template_id"]

        return defaults

    @classmethod
    def _update_order_from_refs(cls, refs, id_maps=None):
        """
        根据模板间的引用关系返回模板数据的更新顺序
        @param refs: 引用关系字典
        @param id_maps: 模板 ID 映射表
        @return: 返回权重由大至小的模板 ID 序列
        """
        id_maps = id_maps or {}
        forward_refs = {}
        for be_referenced, referencers in list(refs.items()):
            for r in referencers:
                forward_refs.setdefault(id_maps.get(r, r), []).append(id_maps.get(be_referenced, be_referenced))

        return topology_sort(forward_refs)

    @staticmethod
    def _restore_schemes(node, child, definition, scheme_map):
        schemes = {int(item["id"]): item for item in definition.get("schemes", [])}
        restored = []
        for pk in node["scheme_id_list"]:
            if pk in schemes:
                scheme = schemes[pk]
                target_id = resolve_scheme(child, scheme["name"], scheme_nodes(scheme["data"]))
            else:
                # 旧版 DAT 只有方案 ID，覆盖时仅可沿用该子流程上仍然有效的方案。
                existing = TemplateScheme.objects.filter(template=child, pk=pk).first()
                if schemes or not existing or not set(scheme_nodes(existing.data)).issubset(child.data["activities"]):
                    raise SchemeImportError(gettext_lazy("子流程缺少匹配的执行方案，请在源流程确认方案后重新导出"))
                target_id = pk
            scheme_map[pk] = target_id
            restored.append(target_id)
        node["scheme_id_list"] = restored

    @classmethod
    def _update_or_create_version_single(cls, tid, tid__template_map):
        for act_id, act in list(tid__template_map[tid]["tree"][PWE.activities].items()):
            if act[PWE.type] == PWE.SubProcess:
                subprocess_data = tid__template_map[act["template_id"]]["tree"]
                h = hashlib.md5()
                h.update(json.dumps(subprocess_data).encode("utf-8"))
                md5sum = h.hexdigest()
                act["version"] = md5sum

    @classmethod
    def complete_canvas_data(cls, template_data):
        for template_dict in template_data["template"].values():
            tree = template_dict["tree"]
            # complete cavas render data
            if not WEB_TREE_FIELDS.intersection(tree.keys()):
                draw_pipeline(tree)

    @classmethod
    def import_templates(cls, template_data, override=False, tid_to_reuse=None, create_only=()):
        """
        导入模板数据
        @param template_data: 模板数据
        @param override: 是否复用数据中的模板 ID
        @param tid_to_reuse: 能够重用的模板 ID
        @param create_only: 仅校验了新建权限的版本，若被并发导入占用则回滚，不能转为更新
        @return: 模板导入后模板数据旧 ID -> 新 ID 的映射
        """
        template_data_copy = copy.deepcopy(template_data)
        cls.complete_canvas_data(template_data_copy)

        template = template_data_copy["template"]
        refs = template_data_copy["refs"]

        # 编辑器用 0 表示不选择方案。保存前移除占位值，避免创建指向方案 0 的关联。
        for definition in template.values():
            for node in definition["tree"][PWE.activities].values():
                if node[PWE.type] == PWE.SubProcess and node.get("scheme_id_list"):
                    node["scheme_id_list"] = [int(pk) for pk in node["scheme_id_list"] if pk not in (0, "0")]

        temp_id_old_to_new = {}

        if not override:
            template_id_list = list(template.keys())
            old_id_list = list(template.keys())
            template_node_id_old_to_new = {}

            # replace id
            # 1st round: replace template id
            for tid in template_id_list:
                old_template_id = tid
                new_template_id = uniqid()
                temp_id_old_to_new[old_template_id] = new_template_id

                # update subprocess template id
                for referencer_id, act_ids in list(refs.get(tid, {}).items()):
                    for act_id in act_ids:
                        template[referencer_id]["tree"][PWE.activities][act_id]["template_id"] = new_template_id

            # 2nd round: replace all node id
            for tid in template_id_list:
                temp = template[tid]
                # 模板数据的键为导出键，同一模板的不同版本导出键不同，需要按导出键取新模板 ID
                new_id = temp_id_old_to_new[tid]
                temp["template_id"] = new_id
                node_id_maps = replace_all_id(temp["tree"])
                template_node_id_old_to_new[new_id] = node_id_maps
                # replace subprocess constants field
                for referencer_id, act_ids in list(refs.get(tid, {}).items()):
                    # can not sure parent id is replaced or not
                    new_referencer_id = temp_id_old_to_new[referencer_id]
                    referencer_id = new_referencer_id if referencer_id not in template else referencer_id
                    for act_id in act_ids:
                        # can not sure parent node id is replaced or not
                        act_id = (
                            template_node_id_old_to_new.get(referencer_id, {})
                            .get(PWE.activities, {})
                            .get(act_id, act_id)
                        )
                        constant_dict = template[referencer_id]["tree"][PWE.activities][act_id].get("constants", {})
                        for _, constant in list(constant_dict.items()):
                            source_info = constant["source_info"]
                            source_id_list = list(source_info.keys())
                            for old_source_id in source_id_list:
                                new_source_id = node_id_maps[PWE.activities][old_source_id]
                                source_info[new_source_id] = source_info.pop(old_source_id)
                template[new_id] = template.pop(tid)

            # add id which do not conflict
            for old_id in old_id_list:
                if old_id not in temp_id_old_to_new:
                    temp_id_old_to_new[old_id] = old_id

            # clean pipeline tree before update version
            origin_data = {}
            for tid, template_dict in list(template.items()):
                # prepare data before create node in template
                pipeline_web_tree = PipelineWebTreeCleaner(template_dict["tree"])
                pipeline_web_tree.clean()
                origin_data[tid] = pipeline_web_tree.origin_data

            # 同一子流程模板可能按不同版本被导出为不同的导出键（tid），各版本的执行方案在导出时均复制自
            # 同一份 TemplateScheme 记录（旧方案 ID 相同）。若只按旧方案 ID 建立一份全局映射，后导入的版本会
            # 覆盖先导入版本的映射，导致引用前一版本的父节点被错误替换为后一版本新建的方案。
            # 这里改为按「子流程导出键 + 旧方案 ID」建立映射，replace 时按父节点实际引用的导出键取值。
            scheme_id_old_to_new_by_tid = {}
            scheme_id_old_to_new = {}
            tid_order = cls._update_order_from_refs(refs, temp_id_old_to_new)
            tid_order_set = set(tid_order)
            # 计算出没有（被）引用的流程 ID 集合
            single_temp_ids = set(temp_id_old_to_new.values()) - tid_order_set
            # 按照关系拓扑顺序创建 Pipeline，从而保证执行方案的再创建引用以及子流程版本更新
            for tid in list(single_temp_ids) + tid_order:
                template_dict = template[tid]

                # 替换执行方案 ID，按父节点实际引用的子流程导出键（版本）取对应映射，避免跨版本串用
                for act_id, act in list(template_dict["tree"][PWE.activities].items()):
                    # 已复用的公共流程使用目标环境方案，不参与包内 ID 替换。
                    if act[PWE.type] == PWE.SubProcess and act.get("scheme_id_list") and act["template_id"] in template:
                        subprocess_scheme_map = scheme_id_old_to_new_by_tid.get(act["template_id"], {})
                        act["scheme_id_list"] = [
                            subprocess_scheme_map.get(old_scheme_id, old_scheme_id)
                            for old_scheme_id in act["scheme_id_list"]
                        ]

                # 替换引用子流程版本，仅涉及引用/被引关系的流程需要处理
                if tid in tid_order_set:
                    cls._update_or_create_version_single(tid, template)

                defaults = cls._kwargs_for_template_dict(template_dict, include_str_id=True)
                pipeline_template = PipelineTemplate.objects.create(**defaults)

                # create node in template
                NodeInTemplate.objects.create_nodes_in_template(pipeline_template, origin_data[tid])

                # import template scheme
                scheme_objs_to_be_created = []
                unique_id__old_scheme_id_map = {}
                for scheme_data in template_dict.get("schemes", []):
                    scheme_node_data = scheme_data["data"]
                    try:
                        new_scheme_node_ids = []
                        scheme_node_ids = json.loads(scheme_data["data"])
                        # 非覆盖场景需要将执行方案中的 node_id 替换为新生成的 node_id
                        for node_id in scheme_node_ids:
                            new_scheme_node_ids.append(
                                template_node_id_old_to_new[pipeline_template.template_id]["activities"].get(
                                    node_id, node_id
                                )
                            )
                        scheme_node_data = json.dumps(new_scheme_node_ids)
                    except Exception:
                        logger.exception("scheme node id replace error for template(%s)" % pipeline_template.name)

                    unique_id = uniqid()
                    unique_id__old_scheme_id_map[unique_id] = int(scheme_data["id"])
                    scheme_objs_to_be_created.append(
                        TemplateScheme(
                            template_id=pipeline_template.id,
                            unique_id=unique_id,
                            name=scheme_data["name"],
                            data=scheme_node_data,
                        )
                    )

                if scheme_objs_to_be_created:
                    TemplateScheme.objects.bulk_create(scheme_objs_to_be_created, batch_size=5000)
                    # 反查出新创建的执行方案，并建立新老 ID 的映射关系；同时按当前导出键（tid）维护一份独立
                    # 映射，避免同一旧方案 ID 在不同版本子流程间互相覆盖
                    tid_scheme_map = scheme_id_old_to_new_by_tid.setdefault(tid, {})
                    for scheme_data in TemplateScheme.objects.filter(
                        unique_id__in=unique_id__old_scheme_id_map.keys()
                    ).values("unique_id", "id"):
                        old_scheme_id = unique_id__old_scheme_id_map[scheme_data["unique_id"]]
                        tid_scheme_map[old_scheme_id] = scheme_data["id"]
                        # 全局映射保留给外部调用方（如定时任务、轻应用）在非多版本场景下使用
                        scheme_id_old_to_new[old_scheme_id] = scheme_data["id"]
        else:
            # 1. replace subprocess template id
            tid_to_reuse = tid_to_reuse or {}
            scheme_id_old_to_new = {}
            # pipeline_template_id, template_id
            for import_id, reuse_id in list(tid_to_reuse.items()):
                # referenced template -> referencer -> reference act
                referencer_info_dict = refs.get(import_id, {})
                # 引用到公共流程的 Pipeline 模板 ID，节点
                for referencer, nodes in list(referencer_info_dict.items()):
                    for node_id in nodes:
                        template[referencer]["tree"][PWE.activities][node_id]["template_id"] = reuse_id

            # 2. replace template id
            # use new dict to prevent override in template_id exchange
            new_template = {}
            for import_id, reuse_id in list(tid_to_reuse.items()):
                temp = template.pop(import_id)
                temp["template_id"] = reuse_id
                temp["old_id"] = import_id
                new_template[reuse_id] = temp
            # add rest template
            new_template.update(template)
            template = new_template

            # clean pipeline tree before update version
            origin_data = {}
            for tid, template_dict in list(template.items()):
                # prepare data before create node in template
                pipeline_web_tree = PipelineWebTreeCleaner(template_dict["tree"])
                pipeline_web_tree.clean()
                origin_data[tid] = pipeline_web_tree.origin_data

            # 先落库子流程，再把父流程的方案指向实际目标，最后生成父流程快照。
            saved = {}
            order = cls._update_order_from_refs(refs, tid_to_reuse)
            referenced = set(order)
            for tid in order + [key for key in template if key not in referenced]:
                template_dict = template[tid]
                for node in template_dict["tree"][PWE.activities].values():
                    if node[PWE.type] != PWE.SubProcess or not node.get("scheme_id_list"):
                        continue
                    child_id = node["template_id"]
                    if child_id not in template:
                        continue  # 已绑定外部公共流程，沿用目标环境的方案。
                    if tid not in referenced or child_id not in saved:
                        raise SchemeImportError(gettext_lazy("导入文件的子流程引用关系不完整，请重新导出"))
                    cls._restore_schemes(node, saved[child_id], template[child_id], scheme_id_old_to_new)
                if tid in referenced:
                    cls._update_or_create_version_single(tid, template)
                defaults = cls._kwargs_for_template_dict(template_dict, include_str_id=False)
                if tid in create_only:
                    pipeline_template = PipelineTemplate.objects.create(template_id=tid, **defaults)
                else:
                    pipeline_template, _ = PipelineTemplate.objects.update_or_create(template_id=tid, defaults=defaults)
                saved[tid] = pipeline_template
                temp_id_old_to_new[template_dict.get("old_id", tid)] = tid

                # create node in template
                NodeInTemplate.objects.update_nodes_in_template(pipeline_template, origin_data[tid])

        return {cls.ID_MAP_KEY: temp_id_old_to_new, "scheme_id_old_to_new": scheme_id_old_to_new}


class PipelineInstanceWebWrapper(object):
    def __init__(self, instance):
        self.instance = instance
