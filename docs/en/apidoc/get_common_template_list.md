### Functional description

Query common flow templates list

You can query private templates in your tenant and shared templates across tenants. View permission is required.

When a tenant reads another tenant's shared template, notification recipients include only business roles. Fixed groups and named recipients are omitted.

For templates shared from another tenant, auth_actions excludes common_flow_edit and common_flow_delete.

### Request Parameters

#### Interface Parameters

|   Field         |  Type       | Required | Description                                                             |
|-----------------|-------------|----|-------------------------------------------------------------------------|
| include_executor_proxy | bool | NO | whether to include executor proxy information, default false |
| include_subprocess | bool | NO | whether to include subprocess information, default false |
| include_constants | bool | NO | whether to include constants information, default false |
| include_notify | bool | NO | whether to include notify information, default false |
| include_labels | bool | NO | whether to include labels information, default false |
| expected_timezone | string | NO | expected timezone of time related field in response, e.g. Asia/Shanghai |

### Request Parameters Example

```
{
    "bk_app_code": "esb_test",
    "bk_app_secret": "xxx",
    "bk_token": "xxx",
    "bk_username": "xxx",
}
```

### Return Result Example

```
{
    "data": [
        {
            "category": "Other",
            "name": "flow2",
            "creator": "admin",
            "edit_time": "2019-07-15 15:13:22 +0800",
            "create_time": "2019-07-15 15:13:22 +0800",
            "editor": "admin",
            "id": 10014,
            "auth_actions": [
                "common_flow_create_task",
                "common_flow_edit",
                "common_flow_delete",
                "common_flow_view",
                "common_flow_create",
                "common_flow_create_periodic_task"
            ]
        },
        {
            "category": "Other",
            "name": "flow1",
            "creator": "admin",
            "edit_time": "2019-07-15 15:13:22 +0800",
            "create_time": "2019-07-15 15:13:22 +0800",
            "editor": "admin",
            "id": 10013,
            "auth_actions": [
                "common_flow_create_task",
                "common_flow_edit",
                "common_flow_delete",
                "common_flow_view",
                "common_flow_create",
                "common_flow_create_periodic_task"
            ]
        },
    ],
    "result": true,
    "trace_id": "xxx"
}
```

### Return Result Description

| Field      | Type      | Description      |
|-----------|----------|-----------|
|  result   |    bool    |      true or false, indicate success or failure                      |
|  data     |    dict    |      data returned when result is true, details are described below  |
|  message  |    string  |      error message returned when result is false                     |
|  trace_id     |    string  | open telemetry trace_id        |
| auth_actions | array | Actions available to the user. V3 can include common_flow_create. This list has no target project. Creating a task or periodic task also requires authorization for the target project. |

#### data

| Field      | Type      | Description      |
|-----------|----------|-----------|
|  id            |    int       |      flow template ID             |
|  name          |    string    |      flow template name            |
|  category      |    string    |      flow template type，the value is described below    |
|  creator       |    string    |      person who created this flow template      |
|  create_time   |    string    |      datetime when this flow template created   |
|  editor        |    string or null | person who edited this flow template last |
|  edit_time     |    string    |      datetime when this flow template edited          |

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
