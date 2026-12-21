### Description

`POST /system/import_common_template/` imports common flows into the current tenant. The caller needs gateway resource permission and must be on the Standard OPS application allowlist. Send application credentials and the operator identity via `X-Bkapi-Authorization`.

The gateway determines the tenant. In multi-tenant mode, a global application without a user tenant needs permission to specify a tenant and must send `X-Bk-Tenant-Id`. The request body cannot select a tenant.

### Parameters

| Field | Type | Required | Description |
| --- | --- | --- | --- |
| template_data | string | Yes | Complete contents of the common flow export file. Do not encode it again. |
| override | bool | No | Defaults to false and assigns new IDs. Set to true to create or replace flows by ID. A conflict with another tenant's common flows, including deleted flows, rejects the entire batch. |

### Request

```json
{"template_data": "<export file contents>", "override": true}
```

### Response

```json
{
  "result": true,
  "code": 0,
  "message": "Successfully imported 2 flows",
  "data": {"count": 2, "flows": {"10": "Flow A", "11": "Flow B"}},
  "trace_id": "example"
}
```

### Response fields

`result` indicates success, `code` is the application status code, `message` describes the outcome, and `trace_id` is optional. On success, `data.count` reports the number of imported flows and `data.flows` maps IDs to names. On failure, data may be absent or zero.
