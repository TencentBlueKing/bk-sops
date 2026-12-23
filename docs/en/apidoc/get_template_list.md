### Functional description

Query flow templates list of the business

Only common templates available to this project or all projects are listed. Permissions to create tasks and periodic tasks are evaluated for the common template and the current project together.

When a tenant reads another tenant's shared template, notification recipients include only business roles. Fixed groups and named recipients are omitted.

For templates shared from another tenant, auth_actions excludes common_flow_edit and common_flow_delete.

### Request Parameters

#### Interface Parameters

| Field          |  Type       | Required   |  Description             |
|---------------|------------|--------|-------------------|
| bk_biz_id     |  string    | YES     | the business ID     |
| template_source | string   | NO    | source of flow template, optional values: business (business flow, default), project (project flow), common (common flow) |
| id_in         |  string    | NO     | Comma-separated integer template IDs. Spaces are allowed. Empty items and trailing commas are invalid. |
| name_keyword  |  string    | NO     | keyword of template name, ignore case |
| include_executor_proxy | bool | NO | whether to include executor proxy information, default false |
| include_subprocess | bool | NO | whether to include subprocess information, default false |
| include_constants | bool | NO | whether to include constants information, default false |
| include_notify | bool | NO | whether to include notify information, default false |
| include_labels | bool | NO | whether to include labels information (only valid for business flow and project flow), default false |
| expected_timezone | string | NO | expected timezone of time related field in response, e.g. Asia/Shanghai |
| scope | string | NO | bk_biz_id scope. default value is 'cmdb_biz' and bk_sops will find a project which relate cmdb business id equal to bk_biz_id. otherwise, bk_sops will find a project which id equal to bk_biz_id when scope value is 'project'|

### Request Parameters Example

```
{
    "bk_app_code": "esb_test",
    "bk_app_secret": "xxx",
    "bk_token": "xxx",
    "bk_username": "xxx",
    "bk_biz_id": "2",
    "id_in": "1, 2, 3"
    "template_source": "business",
    "scope": "cmdb_biz",
    "name_keyword": "xxx"
}
```

### Return Result Example

```
{
    "result": true,
    "data": [
        {
            "category": "Other",
            "edit_time": "2018-04-23 17:30:48 +0800",
            "create_time": "2018-04-23 17:26:40 +0800",
            "name": "new111",
            "bk_biz_id": "2",
            "creator": "admin",
            "bk_biz_name": "blueking",
            "project_id": 3,
            "project_name": "蓝鲸",
            "id": 32,
            "editor": "admin",
            "creator":"admin",
            "auth_actions": [
                "flow_create",
                "flow_view",
                "flow_edit",
                "flow_delete",
                "flow_create_task",
                "flow_create_mini_app",
                "flow_create_periodic_task",
                "flow_create_clocked_task"
            ]
        },
        {
            "category": "Other",
            "edit_time": "2018-04-19 12:04:42 +0800",
            "create_time": "2018-04-19 12:04:42 +0800",
            "name": "new201804191218",
            "bk_biz_id": "2",
            "creator": "admin",
            "bk_biz_name": "blueking",
            "project_id": 3,
            "project_name": "蓝鲸",
            "id": 31,
            "editor": null,
            "creator":"admin",
            "auth_actions": [
                "flow_create",
                "flow_view",
                "flow_edit",
                "flow_delete",
                "flow_create_task",
                "flow_create_mini_app",
                "flow_create_periodic_task",
                "flow_create_clocked_task"
            ]
        },
        {
            "category": "Other",
            "edit_time": "2018-04-18 17:09:39 +0800",
            "create_time": "2018-04-16 21:43:15 +0800",
            "name": "new20180416213944",
            "bk_biz_id": "2",
            "creator": "admin",
            "bk_biz_name": "blueking",
            "project_id": 3,
            "project_name": "蓝鲸",
            "id": 30,
            "editor": "admin",
            "creator":"admin",
            "auth_actions": [
                "flow_create",
                "flow_view",
                "flow_edit",
                "flow_delete",
                "flow_create_task",
                "flow_create_mini_app",
                "flow_create_periodic_task",
                "flow_create_clocked_task"
            ]
        },
    ],
    "trace_id": "xxx"
}
```

### Return Result Description

| Field      | Type      | Description      |
|-----------|----------|-----------|
|  result   |    bool    |      true or false, indicate success or failure                      |
|  data     |    dict    |      data returned when result is true, details are described below  |
|  message  |    string  |      error message returned when result is false                     |
|  trace_id     |    string  | open telemetry trace_id       |

#### data

| Field        | Type      | Description                                      |
|--------------|----------|--------------------------------------------------|
| bk_biz_id    |    string    | the business ID                                  |
| bk_biz_name  |    string    | the business name                                |
| project_id   |    string    | the project ID                                   |
| project_name |    string    | the project name                                 |
| id           |    int       | flow template ID                                 |
| name         |    string    | flow template name                               |
| category     |    string    | flow template type, the value is described below |
| creator      |    string    | person who created this flow template            |
| create_time  |    string    | datetime when this flow template created         |
| editor       |    string or null | person who edited this flow template last        |
| edit_time    |    string    | datetime when this flow template edited          |
| auth_actions | array | Actions available to the user. For common flows, V3 checks task and periodic task creation against the current project. V4 lists template permissions and checks project permissions separately at creation. |

#### data.category

| Value        | Description     |
|--------------|----------|
| OpsTools     | operation tools  |
| MonitorAlarm | monitor alarm  |
| ConfManage   | configuration management  |
| DevTools     | development tools  |
| EnterpriseIT | enterprise IT   |
| OfficeApp    | official APPs  |
| Other        | other     |

### MCP Request Notice

When the request comes from gateway MCP, the following fields will be filtered from the response and will not be returned:

- `data.[].auth_actions` - Permission actions list for each template item in the array
