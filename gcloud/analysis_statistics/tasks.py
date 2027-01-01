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
import random
import time
from copy import deepcopy
from datetime import datetime
from threading import BoundedSemaphore

import ujson as json
from bamboo_engine import api as bamboo_engine_api
from blueapps.contrib.celery_tools.periodic import periodic_task
from celery import current_app
from celery.schedules import crontab
from django.conf import settings
from django.core.paginator import Paginator
from django.db import OperationalError, transaction
from pipeline.component_framework.constants import LEGACY_PLUGINS_VERSION
from pipeline.contrib.statistics.utils import count_pipeline_tree_nodes
from pipeline.core.constants import PE
from pipeline.engine import api as pipeline_api
from pipeline.engine import states
from pipeline.engine.utils import calculate_elapsed_time
from pipeline.eri.runtime import BambooDjangoRuntime
from pipeline.models import PipelineTemplate

from gcloud.analysis_statistics import variable
from gcloud.analysis_statistics.models import (
    TaskflowExecutedNodeStatistics,
    TaskflowStatistics,
    TemplateCustomVariableSummary,
    TemplateNodeStatistics,
    TemplateStatistics,
    TemplateVariableStatistics,
)
from gcloud.analysis_statistics.trace_context import eligible
from gcloud.common_template.models import CommonTemplate
from gcloud.constants import ONETIME
from gcloud.taskflow3.domains.dispatchers.task import TaskCommandDispatcher
from gcloud.taskflow3.models import TaskFlowInstance
from gcloud.tasktmpl3.models import TaskTemplate

logger = logging.getLogger("celery")


def format_date_time(time_str, time_format="%Y-%m-%d %H:%M:%S"):
    format_time_str = time_str.split("+")[0].strip()
    date_time = datetime.strptime(format_time_str, time_format)
    return date_time.replace(tzinfo=None)


def recursive_collect_components_execution(activities, status_tree, task_instance, engine_ver=1, stack=None):
    """
    @summary 递归流程树，获取所有执行结束的插件TaskflowExecutedNodeStatistics对象列表（成功/失败）
    @param activities: 当前流程树的任务节点信息
    @param status_tree: 当前流程树的任务节点状态
    @param task_instance: 根流程实例TaskFlowInstance
    @param stack: 子流程堆栈
    @param engine_ver: 流程引擎版本
    """
    instance = task_instance.pipeline_instance
    trigger_template_id = task_instance.template_id
    task_instance_id = task_instance.id
    task_template = (
        TaskTemplate.objects.filter(pipeline_template=instance.template).first()
        or CommonTemplate.objects.filter(pipeline_template=instance.template).first()
    )
    if not task_template:
        raise Exception(f"task_template with template_id {instance.template.template_id} not found")
    if stack is None:
        stack = []
        is_sub = False
    else:
        is_sub = True
    component_list = []
    for act_id, act in activities.items():
        if act_id in status_tree:
            exec_act = status_tree[act_id]
            # 标准插件节点
            if act[PE.type] == PE.ServiceActivity:
                # 结束、失败、撤销
                if exec_act["state"] in states.ARCHIVED_STATES:
                    component_code = act["component"]["code"]
                    component_version = act["component"].get("version", LEGACY_PLUGINS_VERSION)
                    is_remote = False
                    if component_code == "remote_plugin":
                        component_code = act["component"]["data"]["plugin_code"]["value"]
                        component_version = act["component"]["data"]["plugin_version"]["value"]
                        is_remote = True
                    component_kwargs = {
                        "component_code": component_code,
                        "instance_id": instance.id,
                        "task_instance_id": task_instance_id,
                        "is_sub": is_sub,
                        "template_node_id": act.get("template_node_id") or "",
                        "node_id": act_id,
                        "subprocess_stack": json.dumps(stack),
                        "started_time": format_date_time(exec_act["start_time"]),
                        "archived_time": format_date_time(exec_act["finish_time"]),
                        "elapsed_time": exec_act.get(
                            "elapsed_time",
                            calculate_elapsed_time(
                                format_date_time(exec_act["start_time"]), format_date_time(exec_act["finish_time"])
                            ),
                        ),
                        "is_skip": exec_act["skip"],
                        "is_retry": False,
                        "status": exec_act["state"] == "FINISHED",
                        "version": component_version,
                        "template_id": instance.template.id,
                        "task_template_id": task_template.id,
                        "trigger_template_id": trigger_template_id,
                        "instance_create_time": instance.create_time,
                        "instance_start_time": instance.start_time,
                        "instance_finish_time": instance.finish_time,
                        "is_remote": is_remote,
                    }
                    if getattr(task_template, "project", None):
                        component_kwargs["project_id"] = task_template.project.id
                    component_list.append(TaskflowExecutedNodeStatistics(**component_kwargs))
                    if exec_act["retry"] > 0:
                        # 有重试记录，需要从执行历史中获取数据
                        if engine_ver == 1:
                            history_list = pipeline_api.get_activity_histories(act_id)
                        else:
                            history_list_result = bamboo_engine_api.get_node_short_histories(
                                runtime=BambooDjangoRuntime(), node_id=act_id
                            )
                            history_list = history_list_result.data if history_list_result.result else []

                        for history in history_list:
                            component_kwargs.update(
                                {
                                    "started_time": history["started_time"],
                                    "archived_time": history["archived_time"],
                                    "elapsed_time": history.get(
                                        "elapsed_time",
                                        calculate_elapsed_time(history["started_time"], history["archived_time"]),
                                    ),
                                    "is_retry": True,
                                    "is_skip": False,
                                    "status": False,
                                }
                            )
                            component_list.append(TaskflowExecutedNodeStatistics(**component_kwargs))
            # 子流程的执行堆栈（子流程的执行过程）
            elif act[PE.type] == PE.SubProcess:
                sub_activities = act[PE.pipeline][PE.activities]
                # 防止stack共用
                copied_stack = deepcopy(stack)
                copied_stack.insert(0, act_id)
                component_list += recursive_collect_components_execution(
                    activities=sub_activities,
                    status_tree=exec_act["children"],
                    task_instance=task_instance,
                    stack=copied_stack,
                    engine_ver=engine_ver,
                )
    return component_list


def _save_task_statistics(task, archive=False, created=False):
    instance = task.pipeline_instance
    stats = TaskflowStatistics.objects.filter(task_instance_id=task.id)
    times = {
        "start_time": instance.start_time,
        "finish_time": instance.finish_time,
        "elapsed_time": calculate_elapsed_time(instance.start_time, instance.finish_time),
    }
    # 常规归档只需更新耗时。归档早于创建消息时，按同一规则补建汇总。
    if archive and instance.finish_time and stats.update(**times):
        return
    template = TaskTemplate.objects.get(id=task.template_id)
    atoms, subprocesses, gateways = count_pipeline_tree_nodes(instance.execution_data)
    values = {
        "instance_id": instance.id,
        "project_id": task.project.id,
        "category": template.category,
        "template_id": template.pipeline_template.id,
        "task_template_id": template.id,
        "creator": instance.creator,
        "create_time": instance.create_time,
        "create_method": task.create_method,
        "atom_total": atoms,
        "subprocess_total": subprocesses,
        "gateways_total": gateways,
    }
    # 更新消息不能以早期状态覆盖已归档的耗时；常规更新不锁业务表。
    if not created and not archive:
        targets = stats if instance.finish_time else stats.filter(finish_time=None)
        if targets.update(**values, **times):
            return
    # 历史表没有唯一约束。仅在快照解析后短暂锁定同一任务，串行化首次插入。
    with transaction.atomic():
        TaskFlowInstance.objects.select_for_update().only("id").get(pk=task.id)
        current = stats.select_for_update().only("finish_time").first()
        if current is None:
            TaskflowStatistics.objects.create(task_instance_id=task.id, **values, **times)
        else:
            if not current.finish_time or instance.finish_time:
                values.update(times)
            stats.update(**values)


@current_app.task
def taskflowinstance_post_save_statistics_task(task_instance_id, created):
    try:
        task = TaskFlowInstance.objects.get(id=task_instance_id)
        if settings.TASK_EXECUTION_TRACE_ENABLED and task.template_source == ONETIME and not task.template_id:
            return True
        _save_task_statistics(task, created=created)
        return True
    except Exception:
        logger.exception("Failed to save task statistics for %s", task_instance_id)
        return False


@current_app.task
def tasktemplate_post_save_statistics_task(template_id):
    template = TaskTemplate.objects.get(id=template_id)
    task_template_id = template.id
    # 删除原有数据
    try:
        TemplateNodeStatistics.objects.filter(task_template_id=task_template_id).delete()
    except Exception:
        logger.exception("保存运营数据template={template}时发生未知错误,".format(template=template_id))
        return False
    data = template.pipeline_template.data
    component_list = []
    # 任务节点引用标准插件统计（包含间接通过子流程引用）
    for act_id, act in data[PE.activities].items():
        # 标准插件节点
        if act["type"] == PE.ServiceActivity:
            # 判断是否第三方插件
            component_code = act["component"]["code"]
            component_version = act["component"].get("version", LEGACY_PLUGINS_VERSION)
            is_remote = False
            if component_code == "remote_plugin":
                component_code = act["component"]["data"]["plugin_code"]["value"]
                component_version = act["component"]["data"]["plugin_version"]["value"]
                is_remote = True
            component = TemplateNodeStatistics(
                component_code=component_code,
                template_id=template.pipeline_template.id,
                task_template_id=task_template_id,
                project_id=template.project.id,
                category=template.category,
                node_id=act_id,
                version=component_version,
                template_creator=template.pipeline_template.creator,
                template_create_time=template.pipeline_template.create_time,
                template_edit_time=template.pipeline_template.edit_time,
                is_remote=is_remote,
            )
            component_list.append(component)
        # 子流程节点
        else:
            try:
                template_id = PipelineTemplate.objects.filter(template_id=act["template_id"]).values("id")[0]["id"]
            except Exception:
                logger.exception(
                    "[tasktemplate_post_save_statistics_task]template_id={}的流程保存运营数据失败".format(template.id)
                )
                return False
            components = TemplateNodeStatistics.objects.filter(template_id=template_id).values(
                "subprocess_stack", "component_code", "node_id", "version"
            )
            for component_sub in components:
                # 子流程执行堆栈信息(执行过程)
                stack = json.loads(component_sub["subprocess_stack"])
                # 添加节点id
                stack.insert(0, act_id)
                component = TemplateNodeStatistics(
                    component_code=component_sub["component_code"],
                    template_id=template.pipeline_template.id,
                    task_template_id=task_template_id,
                    project_id=template.project.id,
                    category=template.category,
                    node_id=component_sub["node_id"],
                    is_sub=True,
                    version=component_sub["version"],
                    subprocess_stack=json.dumps(stack),
                    template_creator=template.pipeline_template.creator,
                    template_create_time=template.pipeline_template.create_time,
                    template_edit_time=template.pipeline_template.edit_time,
                )
                component_list.append(component)
    TemplateNodeStatistics.objects.bulk_create(component_list)

    # 统计流程标准插件个数，子流程个数，网关个数
    atom_total, subprocess_total, gateways_total = count_pipeline_tree_nodes(data)
    # 统计流程数据中全局变量输入和输出个数
    input_count = 0
    output_count = 0
    for constant in data[PE.constants].values():
        if constant["source_type"] == "component_outputs":
            output_count += 1
        else:
            input_count += 1
    # 更新TemplateStatistics
    TemplateStatistics.objects.update_or_create(
        task_template_id=task_template_id,
        defaults={
            "template_id": template.pipeline_template.id,
            "atom_total": atom_total,
            "subprocess_total": subprocess_total,
            "gateways_total": gateways_total,
            "project_id": template.project.id,
            "category": template.category,
            "template_creator": template.pipeline_template.creator,
            "template_create_time": template.pipeline_template.create_time,
            "template_edit_time": template.pipeline_template.edit_time,
            "output_count": output_count,
            "input_count": input_count,
        },
    )
    return True


# 每个 stats-worker 只允许两个并行导出，避免慢 OTLP 或大任务占满统计线程。
_trace_slots = BoundedSemaphore(2)


@current_app.task(bind=True)
def report_execution_trace(self, task_id):
    if not settings.TASK_EXECUTION_TRACE_ENABLED:
        return
    from gcloud.analysis_statistics.execution_trace import breaker, report

    # 只允许同步压测等待。队列消息遇忙或熔断直接丢弃，不挤占统计线程。
    if breaker.is_open():
        logger.warning("Dropped task trace during circuit break task=%s", task_id)
        return
    if not _trace_slots.acquire(blocking=self.request.called_directly):
        logger.warning("Dropped task trace while busy task=%s", task_id)
        return
    try:
        task = (
            TaskFlowInstance.objects.select_related("pipeline_instance__template", "project").filter(pk=task_id).first()
        )
        if task is not None:
            report(task)
    finally:
        _trace_slots.release()


def _replace_node_statistics(task, components):
    delays = (1, 3, 10)
    for attempt in range(len(delays) + 1):
        try:
            with transaction.atomic():
                # 任务统计可能尚未创建，锁定已有的任务行，串行处理同一任务的重复归档。
                TaskFlowInstance.objects.select_for_update().only("id").get(pk=task.id)
                nodes = TaskflowExecutedNodeStatistics.objects.filter(instance_id=task.pipeline_instance.id)
                # 首次归档不执行空 DELETE，避免并发插入时竞争同一索引间隙。
                if nodes.exists():
                    nodes.delete()
                TaskflowExecutedNodeStatistics.objects.bulk_create(components)
            return
        except OperationalError as exc:
            if not exc.args or exc.args[0] not in (1205, 1213) or attempt == len(delays):
                raise
            # 回滚后仅重试明细事务，不重复投递工时上报。
            delay = delays[attempt] + random.uniform(0, 1)
            logger.warning("Retrying node statistics task=%s errno=%s delay=%.2f", task.id, exc.args[0], delay)
            time.sleep(delay)


@current_app.task
def pipeline_archive_statistics_task(instance_id):
    taskflow_instance = TaskFlowInstance.objects.get(pipeline_instance__instance_id=instance_id)
    try:
        if eligible(taskflow_instance):
            report_execution_trace.apply_async(
                args=[taskflow_instance.pk],
                queue=settings.TASK_TRACE_QUEUE,
                routing_key=settings.TASK_TRACE_QUEUE,
                retry=False,
            )
    except Exception:
        logger.exception("Failed to enqueue task trace for %s", instance_id)
    if (
        settings.TASK_EXECUTION_TRACE_ENABLED
        and taskflow_instance.template_source == ONETIME
        and not taskflow_instance.template_id
    ):
        return True
    if taskflow_instance.template_id:
        try:
            _save_task_statistics(taskflow_instance, archive=True)
        except Exception:
            # 模板已删除等异常不影响可恢复的节点明细。
            logger.exception("Failed to archive task statistics for %s", instance_id)
    engine_ver = taskflow_instance.engine_ver
    # 获取任务实例执行树
    cmd_dispatcher = TaskCommandDispatcher(
        engine_ver, taskflow_instance.id, taskflow_instance.pipeline_instance, taskflow_instance.project.id
    )
    status_tree_result = cmd_dispatcher.get_task_status()
    if not status_tree_result["result"]:
        logger.exception("get task_status_result fail, taskflow_instace = {id}.".format(id=taskflow_instance.id))
        return False
    data = taskflow_instance.pipeline_instance.execution_data
    try:
        component_list = recursive_collect_components_execution(
            activities=data[PE.activities],
            status_tree=status_tree_result["data"]["children"],
            task_instance=taskflow_instance,
            engine_ver=engine_ver,
        )
        _replace_node_statistics(taskflow_instance, component_list)
    except Exception:
        logger.exception(
            (
                "pipeline_instance_handler save TaskflowExecuteNodeStatistics[instance_id={instance_id}] raise error"
            ).format(instance_id=instance_id)
        )
        return False
    return True


@periodic_task(run_every=crontab(minute="0", hour="1"))
def backfill_template_variable_statistics_task():
    """
    补充流程模板变量统计数据（每天凌晨1点业务低峰期执行）
    """
    custom_variables_records = {}

    # process common template
    common_templates = CommonTemplate.objects.all()
    common_templates_counts = CommonTemplate.objects.all().count()
    for i, template in enumerate(common_templates, 1):
        logger.info(
            "[backfill_template_variable_statistics_task] process {}/{} common template".format(
                i, common_templates_counts
            )
        )
        if template.is_deleted:
            TemplateVariableStatistics.objects.filter(project_id=-1, template_id=template.id).delete()
        else:
            try:
                custom_constants_types = variable.update_statistics(
                    project_id=-1, template_id=template.id, pipeline_tree=template.pipeline_tree
                )
            except Exception:
                logger.exception(
                    "[backfill_template_variable_statistics_task]backfill common template {} failed".format(template.id)
                )
            else:
                for t in custom_constants_types:
                    custom_variables_records.setdefault(t, {"common": 0, "project": 0})["common"] += 1

    # process task template
    # 分页拉取，防止内存溢出
    paginator = Paginator(TaskTemplate.objects.all().order_by("id"), 500)
    processed_count = 0
    task_templates_counts = TaskTemplate.objects.all().count()
    for page_number in paginator.page_range:
        page = paginator.page(page_number)
        task_templates = page.object_list

        for template in task_templates:
            processed_count += 1
            logger.info(
                "[backfill_template_variable_statistics_task] process {}/{} task template".format(
                    processed_count, task_templates_counts
                )
            )
            if template.is_deleted:
                TemplateVariableStatistics.objects.filter(
                    project_id=template.project_id, template_id=template.id
                ).delete()
            else:
                try:
                    custom_constants_types = variable.update_statistics(
                        project_id=template.project_id, template_id=template.id, pipeline_tree=template.pipeline_tree
                    )
                except Exception:
                    logger.info(
                        "[backfill_template_variable_statistics_task]backfill task template {} failed".format(
                            template.id
                        )
                    )
                else:
                    for t in custom_constants_types:
                        custom_variables_records.setdefault(t, {"common": 0, "project": 0})["project"] += 1

    # save summary
    TemplateCustomVariableSummary.objects.all().delete()
    summarys = [
        TemplateCustomVariableSummary(
            variable_type=t, task_template_refs=counts["project"], common_template_refs=counts["common"]
        )
        for t, counts in custom_variables_records.items()
    ]
    if summarys:
        TemplateCustomVariableSummary.objects.bulk_create(summarys, batch_size=100)
