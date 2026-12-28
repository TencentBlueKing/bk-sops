### 功能描述

查询业务下的模板列表

公共流程仅列出适用于当前项目或所有项目的模板。创建任务、创建周期任务的授权结果同时考虑公共流程和当前项目。

跨租户查询共享流程时，通知信息只保留当前业务可解析的角色，不返回原租户的固定群和指定接收人。

跨租户使用共享流程时，auth_actions 不包含编辑（common_flow_edit）和删除（common_flow_delete）。

### 请求参数

#### 接口参数

| 字段          |  类型       | 必选   |  描述             |
|---------------|------------|--------|-------------------|
| bk_biz_id     |  string    | 是     | 模板所属业务ID     |
| template_source | string   | 否     | 流程模板来源，可选值：business（业务流程，默认值）、project（项目流程）、common（公共流程） |
| id_in         |  string    | 否     | 用英文逗号分隔的整数 ID，允许空格，不允许空项或尾随逗号。 |
| name_keyword  |  string    | 否     | 流程模板名称关键词，英文不区分大小写 |
| include_executor_proxy | bool | 否 | 是否包含执行人代理信息，默认 false |
| include_subprocess | bool | 否 | 是否包含子流程信息，默认 false |
| include_constants | bool | 否 | 是否包含全局变量信息，默认 false |
| include_notify | bool | 否 | 是否包含通知信息，默认 false |
| include_labels | bool | 否 | 是否包含标签信息（仅对业务流程和项目流程有效），默认 false |
| expected_timezone | string |   否   |  任务时间相关字段期望返回的时区，形如Asia/Shanghai |
| scope | string | 否 | bk_biz_id 检索的作用域。默认为 cmdb_biz，此时检索的是绑定的 CMDB 业务 ID 为 bk_biz_id 的项目；当值为 project 时则检索项目 ID 为 bk_biz_id 的项目|

### 请求参数示例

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

### 返回结果示例

```
{
    "result": true,
    "data": [
        {
            "category": "Other",
            "edit_time": "2018-04-23 17:30:48 +0800",
            "create_time": "2018-04-23 17:26:40 +0800",
            "name": "快速执行脚本",
            "bk_biz_id": "2",
            "creator": "admin",
            "bk_biz_name": "蓝鲸",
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
            "bk_biz_name": "蓝鲸",
            "project_id": 3,
            "project_name": "蓝鲸",
            "id": 31,
            "editor": null,
            "creator": "admin",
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
            "bk_biz_name": "蓝鲸",
            "project_id": 3,
            "project_name": "蓝鲸",
            "id": 30,
            "editor": "admin",
            "creator": "admin",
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

### 返回结果参数说明

| 字段      | 类型      | 描述      |
|-----------|----------|-----------|
| result    | bool     | true/false 查询成功与否 |
| data      | list     | result=true时模板列表，item 信息见下面说明 |
| message   | string   | result=false时错误信息 |
|  trace_id     |    string  |      open telemetry trace_id     |

#### data

| 字段           | 类型      | 描述             |
|--------------|----------|----------------|
| bk_biz_id    |    string    | 模板所属业务ID       |
| bk_biz_name  |    string    | 模板所属业务名称       |
| project_id   |    string    | 模板所属项目ID       |
| project_name |    string    | 模板所属项目名称       |
| id           |    int    | 模板ID           |
| name         |    string    | 模板名称           |
| category     |    string    | 模板分类，分类信息见下面说明 |
| creator      |    string    | 模板创建人          |
| create_time  |    string    | 模板创建时间         |
| editor       |    string 或者 null    | 模板编辑人          |
| edit_time    |    string   | 模板最新编辑时间       |
| auth_actions | array | 当前用户可用的操作。查询公共流程时，V3 结合当前项目判断新建任务和周期任务的权限。V4 列出模板权限，创建时另行校验项目权限。 |

#### data.category

| 返回值        | 描述     |
|--------------|----------|
| OpsTools     | 运维工具  |
| MonitorAlarm | 监控告警  |
| ConfManage   | 配置管理  |
| DevTools     | 开发工具  |
| EnterpriseIT | 企业IT   |
| OfficeApp    | 办公应用  |
| Other        | 其它     |

### 精简响应

MCP 请求默认使用精简响应。其他请求仅在携带 `X-BK-SOPS-Compact: true` 请求头时启用精简响应。

精简响应从每个模板中移除 `auth_actions`。
