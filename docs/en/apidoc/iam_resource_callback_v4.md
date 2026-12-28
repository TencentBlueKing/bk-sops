### Description

IAM V4 and Audit use `POST /iam/resource/api/v4/` on the bk-sops gateway to search resources or fetch details within a tenant. Only authorized applications `bk_iam_v4` and `bk_audit` can call this endpoint. Use gateway application authentication. No user login or Basic credentials are required.

### Request parameters

| Field | Type | Required | Description |
| --- | --- | --- | --- |
| X-Bk-Tenant-Id | string | Yes | Target tenant header. Must match the signed user tenant and the tenant of a single-tenant app when present |
| type | string | Yes | project, flow, task, common_flow, mini_app, periodic_task or clocked_task |
| method | string | Yes | list_instance for search or fetch_instance_info for details |
| page | object | Search only | page starts at 1, page_size ranges from 1 to 1000. Omit for details |
| filter.keyword | string | No | Search by name or ID, up to 128 characters |
| filter.parent | object | No | Parent project with type project and project id |
| ancestors | array | No | Search uses the last project if parent is omitted |
| filter.ids | array | Details only | 1 to 1000 resource IDs |
| requires | array | No | Detail fields. Defaults to all applicable fields |

### Request examples

```json
{"type":"project","method":"list_instance","filter":{"keyword":"BlueKing"},"page":{"page":1,"page_size":20}}
```

```json
{"type":"project","method":"fetch_instance_info","filter":{"ids":["1"]},"requires":["display_name"]}
```

### Response examples

```json
{"data":{"count":1,"results":[{"id":"1","display_name":"BlueKing"}]}}
```

```json
{"data":[{"id":"1","display_name":"BlueKing"}]}
```

### Response fields

Search returns the total count and the current page of results. Details return visible instances with id and optional display_name, project path _bk_iam_path_ and approver list _bk_iam_approvers_. Callback errors contain error.code and error.message.
