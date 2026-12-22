### Functional description

Get the JOB platform execution log of a task node

Logs are requested from JOB as the current user. The user needs permission to view the project, the task and the corresponding JOB logs.

File distribution nodes may create several JOB instances. Logs are combined in instance order. When `target_ip` is provided, only matching steps are included. If no instance matches the IP or any query fails, the request fails and `logs` is empty.

If the CMDB business set lookup times out or fails, the API returns `result=false` and an empty `logs` string without querying JOB.

If a JOB request times out or required response fields are missing, the API returns `result=false` and `logs=""` without partial logs from other instances. An explicit empty log string or empty file log list is a successful response with no log content. For script logs (`log_type=1`), a missing or null `log_content` also means the script produced no output. Filtering by `target_ip` skips records with a host ID but no IP address. If both identifiers are missing, the query fails.

#### Interface Parameters

| Field          | Type       | Required | Description             |
|----------------|------------|----------|-------------------------|
| bk_biz_id      | string     | YES      | the business ID |
| task_id        | string     | YES      | the task ID |
| node_id        | string     | YES      | the node ID |
| component_code | string | NO | Optional for backward compatibility. The API determines the business or business set from the node inputs at execution time and reads JOB instance IDs from the node outputs. |
| target_ip      | string     | NO       | target IP, used to filter logs of a specific host |
| scope          | string     | NO       | bk_biz_id scope. default is cmdb_biz, and bk_biz_id means bindded CMDB business ID of a project; when set to project, bk_biz_id means the project ID |

### Request Parameters Example

```
{
    "bk_app_code": "esb_test",
    "bk_app_secret": "xxx",
    "bk_token": "xxx",
    "bk_username": "xxx",
    "bk_biz_id": "2",
    "task_id": "10",
    "node_id": "node0df0431f8f553925af01a94854bd",
    "component_code": "job_fast_execute_script",
    "target_ip": "127.0.0.1",
    "scope": "cmdb_biz"
}
```

### Return Result Example

```
{
    "result": true,
    "message": "success",
    "logs": "[127.0.0.1] GSE AGENT is normal\n[127.0.0.1] Start executing script...\n[127.0.0.1] Script execution completed, return code: 0"
}
```

### Return Result Description

| Field      | Type      | Description      |
|-----------|----------|-----------|
|  result   |    bool    |      true or false, indicate success or failure     |
|  logs     |    string  |      JOB platform execution log content     |
|  message  |    string  |      error message returned when result is false     |
