### 功能描述

获取任务节点的JOB平台执行日志

使用当前用户的身份向作业平台查询日志，用户需具备项目、任务和相应的作业日志查看权限。

文件分发节点可能生成多个作业实例，接口按实例顺序汇总日志。传入 `target_ip` 时，仅返回匹配该 IP 的步骤日志。如果所有实例均未匹配，或任一实例查询失败，接口返回失败，`logs` 为空。

如果查询业务集时 CMDB 请求超时或返回错误，接口返回 `result=false` 和空字符串 `logs`，不会继续向作业平台查询日志。

JOB 请求超时或响应缺少必要字段时，接口返回 `result=false` 和 `logs=""`，不返回其他实例的部分日志。明确返回空字符串或空文件日志列表表示查询成功但没有日志内容。当 JOB 标明是脚本日志（`log_type=1`）且未返回 `log_content` 或该字段为 `null` 时，也按空日志处理。按 `target_ip` 过滤时，跳过有主机 ID 但没有 IP 的记录。主机 ID 和 IP 都缺失时，查询失败。

#### 接口参数

| 字段          |  类型       | 必选   |  描述             |
|-----------------|-------------|---------|------------------|
|   bk_biz_id    |   string     |   是   |  所属业务ID |
|   task_id      |   string     |   是   |  任务ID |
|   node_id      |   string     |   是   |  节点ID |
|   component_code | string | 否 | 兼容历史调用，可省略。接口根据节点执行时的输入识别业务或业务集，从节点输出获取作业实例 ID。 |
|   target_ip    |   string     |   否   |  目标IP，用于过滤指定机器的日志 |
|   scope        |   string     |   否   |  bk_biz_id 检索的作用域。默认为 cmdb_biz，此时检索的是绑定的 CMDB 业务 ID 为 bk_biz_id 的项目；当值为 project 时则检索项目 ID 为 bk_biz_id 的项目 |

### 请求参数示例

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

### 返回结果示例

```
{
    "result": true,
    "message": "success",
    "logs": "[127.0.0.1] GSE AGENT 正常\n[127.0.0.1] 开始执行脚本...\n[127.0.0.1] 脚本执行完成，返回码: 0"
}
```

### 返回结果说明

| 字段      | 类型      | 描述      |
|-----------|----------|-----------|
|  result   |    bool    |      true/false 查询成功与否     |
|  logs     |    string  |      JOB平台执行日志内容     |
|  message  |    string  |      result=false 时错误信息     |
