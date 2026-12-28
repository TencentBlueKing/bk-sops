### 功能描述

IAM V4 和审计中心通过标准运维网关调用 `POST /iam/resource/api/v4/`，按租户搜索资源或查询详情。仅允许已授权的 `bk_iam_v4` 和 `bk_audit`，使用网关应用认证。无需用户登录或 Basic 认证。

### 请求参数

| 字段 | 类型 | 必选 | 说明 |
| --- | --- | --- | --- |
| X-Bk-Tenant-Id | string | 是 | 请求头，目标租户，须与已签名的用户租户、单租户应用的所属租户一致 |
| type | string | 是 | project、flow、task、common_flow、mini_app、periodic_task 或 clocked_task |
| method | string | 是 | list_instance 搜索，fetch_instance_info 查详情 |
| page | object | 搜索必填 | page 从 1 开始，page_size 为 1～1000。查详情时不传 |
| filter.keyword | string | 否 | 搜索名称或 ID，最多 128 个字符 |
| filter.parent | object | 否 | 子资源所属项目，传 type=project 和项目 id |
| ancestors | array | 否 | 搜索未传 parent 时取最后一项作为父项目 |
| filter.ids | array | 详情必填 | 1～1000 个资源 ID |
| requires | array | 否 | 详情字段，默认返回所有适用字段 |

### 请求参数示例

```json
{"type":"project","method":"list_instance","filter":{"keyword":"蓝鲸"},"page":{"page":1,"page_size":20}}
```

```json
{"type":"project","method":"fetch_instance_info","filter":{"ids":["1"]},"requires":["display_name"]}
```

### 返回结果示例

```json
{"data":{"count":1,"results":[{"id":"1","display_name":"蓝鲸"}]}}
```

```json
{"data":[{"id":"1","display_name":"蓝鲸"}]}
```

### 返回结果说明

搜索返回总数 count 和当前页 results。详情返回可见资源数组，包含 id，可按需返回 display_name、项目路径 _bk_iam_path_ 和审批人列表 _bk_iam_approvers_。回调处理失败时返回 error.code 和 error.message。
