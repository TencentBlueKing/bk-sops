"""Map business operations to the checks appropriate for the selected IAM model."""

from gcloud.iam_auth import IAMMeta, PermissionCheck, PermissionService, res_factory
from gcloud.iam_auth.backends import backend_class
from gcloud.iam_auth.exceptions import IAMPermissionDenied


def require_project_detail(username, tenant_id, resource, reexecute_task_id):
    if not backend_class().project_detail_alternatives:
        return PermissionService().require(username, tenant_id, PermissionCheck(IAMMeta.PROJECT_VIEW_ACTION, resource))
    project_id = int(resource.id)
    action_ids = [IAMMeta.PROJECT_VIEW_ACTION, IAMMeta.PROJECT_COMMON_CREATE_TASK_ACTION]
    decisions = PermissionService().allowed_actions(username, tenant_id, action_ids, resource)
    if any(decisions.values()):
        return

    if reexecute_task_id:
        # “再次执行”需要项目基础上下文，但不应把 project_view 作为额外前置权限。
        # 必须先确认原任务属于当前租户和项目，再复用 task_view（含创建人兼容）校验。
        from gcloud.taskflow3.models import TaskFlowInstance

        task_exists = TaskFlowInstance.objects.filter(
            id=reexecute_task_id,
            project_id=project_id,
            project__tenant_id=tenant_id,
            is_deleted=False,
        ).exists()
        if task_exists:
            task_resources = res_factory.resources_for_task(reexecute_task_id, tenant_id)
            if task_resources and PermissionService().is_allowed(
                username,
                tenant_id,
                PermissionCheck(IAMMeta.TASK_VIEW_ACTION, task_resources[0]),
            ):
                return

    # 保持原有无权限提示：普通项目详情仍申请 project_view，不向用户展示二选一权限。
    raise IAMPermissionDenied([PermissionCheck(IAMMeta.PROJECT_VIEW_ACTION, resource)])


def require_task_status(username, tenant_id, tasks):
    # The caller already checked project_view and verified the project of each task.
    if backend_class().task_status_requires_task_view:
        resources = [res_factory.resources_for_task_obj(task)[0] for task in tasks]
        PermissionService().require_resources(username, tenant_id, IAMMeta.TASK_VIEW_ACTION, resources)


def operation_record_permission(resource_type):
    if backend_class().project_level_records:
        return IAMMeta.PROJECT_VIEW_ACTION, res_factory.resources_for_project, "project_id"
    if resource_type == IAMMeta.FLOW_RESOURCE:
        return IAMMeta.FLOW_VIEW_ACTION, res_factory.resources_for_flow, "instance_id"
    return IAMMeta.TASK_VIEW_ACTION, res_factory.resources_for_task, "instance_id"
