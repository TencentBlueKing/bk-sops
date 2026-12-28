"""V3 resource protocol. Reuse tenant-scoped resource definitions, never V4 tokens."""

import base64
import hmac
import json
import logging

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db.models import Q
from django.views.decorators.csrf import csrf_exempt
from iam import DjangoQuerySetConverter
from iam.contrib.django.dispatcher import DjangoBasicResourceApiDispatcher, InvalidPageException
from iam.contrib.django.dispatcher.dispatchers import fail_response
from iam.contrib.django.dispatcher.exceptions import KeywordTooShortException
from iam.resource.provider import ListResult, ResourceProvider

from gcloud.iam_auth.exceptions import IAMV4ProtocolError
from gcloud.iam_auth.repository import local_resource_queryset
from gcloud.iam_auth.resource_api_v4.providers import PROVIDERS
from gcloud.iam_auth.v3 import client_for, policy_queryset, valid_tenant


class Provider(ResourceProvider):
    def __init__(self, provider):
        self.provider = provider
        self.spec = provider.spec

    def list_attr(self, **options):
        english = options["language"] == "en"
        rows = []
        if self.spec.resource_type == "task":
            rows.append({"id": "type", "display_name": "Task type" if english else "任务类型"})
        if self.spec.resource_type in {"task", "clocked_task"}:
            owner = "Resource owner" if self.spec.resource_type == "task" else "Resource Owner"
            rows.append({"id": "iam_resource_owner", "display_name": owner if english else "资源创建者"})
        return ListResult(rows, len(rows))

    def list_attr_value(self, filter, page, **options):
        if filter.attr == "type" and self.spec.resource_type == "task":
            english = options["language"] == "en"
            return ListResult(
                [
                    {"id": "common", "display_name": "Normal task" if english else "普通任务"},
                    {"id": "common_func", "display_name": "Functional task" if english else "职能化任务"},
                ],
                2,
            )
        if filter.attr != "iam_resource_owner" or self.spec.resource_type not in {"task", "clocked_task"}:
            return ListResult([], 0)
        users = get_user_model().objects.filter(tenant_id=options["bk_tenant_id"]).order_by("username")
        if filter.keyword:
            users = users.filter(username__icontains=filter.keyword)
        if filter.ids:
            users = users.filter(username__in=filter.ids)
        rows = [{"id": name, "display_name": name} for name in users.values_list("username", flat=True)]
        return ListResult(rows, len(rows))

    # As in 7.2, only searches and task listings require a bounded page.
    def pre_search_instance(self, filter, page, **options):
        if not 0 < page.limit <= 1000:
            raise InvalidPageException("invalid page limit")

    def pre_list_instance(self, filter, page, **options):
        if self.spec.resource_type == "task":
            self.pre_search_instance(filter, page, **options)

    pre_list_instance_by_policy = pre_list_instance

    def _page(self, qs, page, path_tenant=None, search=False):
        objects = qs.order_by("id")
        if page is not None:
            objects = objects[page.slice_from : page.slice_to]
        rows = [
            {
                "id": str(obj.id),
                "display_name": self.provider._display_name(obj),
                **({"project_id": obj.project_id} if path_tenant else {}),
            }
            for obj in objects
        ]
        if path_tenant:
            projects = local_resource_queryset("project", path_tenant).in_bulk([r["project_id"] for r in rows])
            for row in rows:
                project_id = row.pop("project_id")
                if project_id in projects:
                    row["path"] = [
                        [{"type": "project", "id": str(project_id), "display_name": projects[project_id].name}]
                    ]
        return ListResult(rows, len(rows) if search else qs.count())

    def _queryset(self, tenant, parent, keyword=""):
        # 7.2 may send just the project ID. Keep the shared type and tenant checks.
        if parent:
            if not isinstance(parent, dict) or "id" not in parent or parent.get("type", "project") != "project":
                raise ValueError("invalid parent")
            parent = {"type": "project", "id": parent["id"]} if parent["id"] else None
        return self.provider.build_queryset(tenant, parent, keyword)

    def list_instance(self, filter, page, **options):
        tenant = options["bk_tenant_id"]
        qs = self._queryset(tenant, filter.parent)
        search = filter.search or {}
        for resource_type, keywords in search.items():
            condition = Q()
            for keyword in keywords:
                condition |= (
                    Q(**{self.spec.name_lookup + "__icontains": keyword})
                    if resource_type == self.spec.resource_type
                    else Q(name__icontains=keyword)
                )
            if resource_type == self.spec.resource_type:
                qs = qs.filter(condition)
            elif resource_type == "project" and self.spec.parent_field:
                qs = qs.filter(project_id__in=local_resource_queryset("project", tenant).filter(condition).values("id"))
        with_path = self.spec.parent_field and filter.resource_type_chain
        result = self._page(qs, page, path_tenant=tenant if with_path else None)
        if self.spec.resource_type == "common_flow" and search and filter.resource_type_chain:
            # V3 represents a root resource with one empty ancestor chain.
            for row in result.results:
                row["path"] = [[]]
        return result

    def search_instance(self, filter, page, **options):
        return self._page(self._queryset(options["bk_tenant_id"], filter.parent, filter.keyword), page, search=True)

    def list_instance_by_policy(self, filter, page, **options):
        if not filter.expression:
            return ListResult([], 0)
        qs, keys = policy_queryset(self.spec.resource_type, options["bk_tenant_id"])
        # The V3 project provider returns all matches for a policy, regardless of page.
        return self._page(
            qs.filter(DjangoQuerySetConverter(keys).convert(filter.expression)),
            None if self.spec.resource_type == "project" else page,
        )

    def fetch_instance_info(self, filter, **options):
        kind = self.spec.resource_type
        qs = local_resource_queryset(kind, options["bk_tenant_id"]).filter(id__in=filter.ids or [])
        rows = []
        for obj in qs.order_by("id"):
            row = {"id": str(obj.id), "display_name": self.provider._display_name(obj)}
            # V3 expects a single creator on tasks, no approver on projects,
            # and the creator/editor list on the other resource types.
            if kind == "task":
                row["_bk_iam_approver_"] = obj.creator
            elif kind == "common_flow" and not obj.owned_by_tenant(options["bk_tenant_id"]):
                row["_bk_iam_approver_"] = []
            elif kind != "project":
                users = (self.provider._value(obj, lookup) for lookup in self.spec.approver_lookups)
                row["_bk_iam_approver_"] = list(dict.fromkeys(user for user in users if user))
            rows.append(row)
        return ListResult(rows, len(rows))


class Dispatcher(DjangoBasicResourceApiDispatcher):
    def __init__(self, tenant_id):
        super().__init__(client_for(tenant_id), settings.BK_IAM_SYSTEM_ID)
        self.tenant_id = tenant_id

    def _get_options(self, request):
        return {**super()._get_options(request), "bk_tenant_id": self.tenant_id}

    def is_basic_auth_allowed(self, system, authorization):
        # The upstream SDK logs parts of credentials on malformed Basic headers.
        try:
            scheme, encoded = authorization.split()
            username, password = base64.b64decode(encoded, validate=True).decode().split(":", 1)
        except ValueError:
            return False
        if scheme.lower() != "basic" or username != "bk_iam" or not password:
            return False
        ok, _, token = self.iam.get_token(system)
        return bool(ok and token and hmac.compare_digest(password.encode(), token.encode()))


@csrf_exempt
def resource_callback(request):
    request_id = request.META.get("HTTP_X_REQUEST_ID", "")
    tenant_id = request.META.get("HTTP_X_BK_TENANT_ID", "" if settings.ENABLE_MULTI_TENANT_MODE else "default")
    if request.method != "POST" or not valid_tenant(tenant_id):
        return fail_response(400, "invalid V3 request", request_id)
    dispatcher = Dispatcher(tenant_id)
    # Authenticate before invoking the SDK, which logs rejected Authorization headers.
    if not dispatcher.is_basic_auth_allowed(dispatcher.system, request.META.get("HTTP_AUTHORIZATION", "")):
        return fail_response(401, "basic auth failed", request_id)
    methods = {
        "list_attr",
        "list_attr_value",
        "list_instance",
        "list_instance_by_policy",
        "fetch_instance_info",
        "search_instance",
    }
    try:
        data = json.loads(request.body)
        if not isinstance(data, dict) or data.get("method") not in methods or data.get("type") not in PROVIDERS:
            return fail_response(400, "unsupported IAM request", request_id)
        dispatcher.register(data["type"], Provider(PROVIDERS[data["type"]]))
        return getattr(dispatcher, "_dispatch_" + data["method"])(request, data, request_id)
    except InvalidPageException:
        return fail_response(422, "invalid page", request_id)
    except KeywordTooShortException:
        return fail_response(406, "keyword too short", request_id)
    except (ValueError, TypeError, KeyError, IAMV4ProtocolError):
        return fail_response(400, "invalid IAM request", request_id)
    except Exception:
        logging.getLogger(__name__).exception("IAM V3 callback failed")
        return fail_response(500, "resource callback failed", request_id)
