### 功能描述

`POST /system/import_common_template/` 将导出的公共流程导入当前租户。调用应用须获得网关资源授权，并在标准运维的应用白名单内。使用网关认证头 `X-Bkapi-Authorization` 传递应用身份和操作用户。

租户由网关认证信息确定。多租户模式下，全局应用没有用户租户信息时，须获得指定租户的授权并传入 `X-Bk-Tenant-Id`。请求体不能指定租户。

### 请求参数

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| template_data | string | 是 | 公共流程导出文件的完整内容，无需再次编码 |
| override | bool | 否 | 默认 false，分配新 ID。true 时按 ID 创建或覆盖，若涉及其他租户的公共流程（含已删除流程），整批拒绝 |

### 请求示例

```json
{"template_data": "<导出文件内容>", "override": true}
```

### 返回示例

```json
{
  "result": true,
  "code": 0,
  "message": "Successfully imported 2 flows",
  "data": {"count": 2, "flows": {"10": "流程 A", "11": "流程 B"}},
  "trace_id": "example"
}
```

### 返回说明

`result` 表示是否成功，`code` 为业务状态码，`message` 为结果说明，`trace_id` 为可选追踪标识。成功时 `data.count` 为导入数量，`data.flows` 为流程 ID 与名称的映射。失败时 data 可能缺省或为 0。
