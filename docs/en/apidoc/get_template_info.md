### Functional description

Query individual flow template details of the business

The common template must also be visible to your tenant and available to the target project.

Viewing a common template requires permission to view both the template and the current project.

When a tenant reads another tenant's shared template, notification recipients include only business roles. Fixed groups and named recipients are omitted.

When exporting a project template as YAML, project subprocesses must belong to the current project and common subprocesses must be available to it. The export keeps both templates and their references even when a project template and a common template have the same numeric ID.

### Request Parameters

#### Interface Parameters

| Field                    | Type    | Required | Description                                                                                                                                                                                                                                                                                                                                                                                          |
|--------------------------|---------|----------|------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| bk_biz_id                | string  | YES      | the business ID                                                                                                                                                                                                                                                                                                                                                                                      |
| template_id              | string  | YES      | the template ID                                                                                                                                                                                                                                                                                                                                                                                      |
| template_source          | string  | NO       | source of flow template, optional values: business (business flow, default), project (project flow), common (common flow)                                                                                                                                                                                                                                                                            |
| include_executor_proxy   | bool    | NO       | whether to include executor proxy information, default false                                                                                                                                                                                                                                                                                                                                         |
| include_subprocess       | bool    | NO       | whether to include subprocess information, default false                                                                                                                                                                                                                                                                                                                                             |
| include_constants        | bool    | NO       | whether to include constants information, default false                                                                                                                                                                                                                                                                                                                                              |
| include_notify           | bool    | NO       | whether to include notify information, default false                                                                                                                                                                                                                                                                                                                                                 |
| include_webhook          | bool    | NO       | Whether to include webhook configuration, defaults to false                                                                                                                                                                                                                                                                                                                                          |
| unfold_subprocess        | bool    | NO       | whether to expand subprocess configurations recursively, default false. When set to true, each SubProcess node in pipeline_tree will include a pipeline field containing the complete pipeline_tree of that subprocess (recursively expanded at all levels). Returns result=false on failure.                                                                                                        |
| format                   | string  | NO       | Return format for pipeline_tree field. Accepted values: json (default), yaml. When set to yaml, pipeline_tree returns a YAML schema string (with schema_version/meta/spec structure, same as page export). Note: when format=yaml with include_constants=true, template_constants remains a JSON object (extracted from the original pipeline_tree), independent of the YAML-formatted pipeline_tree |
| scope                    | string  | NO       | bk_biz_id scope. default value is 'cmdb_biz' and bk_sops will find a project which relate cmdb business id equal to bk_biz_id. otherwise, bk_sops will find a project which id equal to bk_biz_id when scope value is 'project'                                                                                                                                                                      |
| include_pipeline_tree | bool | NO | Include a trimmed tree in compact responses. Defaults to false. Ignored for regular responses. |

### Request Parameters Example

```
{
    "bk_app_code": "esb_test",
    "bk_app_secret": "xxx",
    "bk_token": "xxx",
    "bk_username": "xxx",
    "bk_biz_id": "1",
    "template_id": "30",
    "template_source": "business",
    "scope": "cmdb_biz"
}
```

### Return Result Example

```
{
    "result": true,
    "data": {
        "category": "Other",
        "edit_time": "2018-04-27 16:24:24 +0800",
        "create_time": "2018-04-16 21:43:15 +0800",
        "name": "new20180416213944",
        "bk_biz_id": "2",
        "creator": "admin",
        "pipeline_tree": {
            "activities": {
                "631b6576cc5dfbdcaa4f510ce88a7e67": {
                    "outgoing": "44ab36ebf4cf119edaf2d20401da87e4",
                    "incoming": "fb2f3a8b533ca5c67e2440b4164f7632",
                    "name": "node_1",
                    "error_ignorable": false,
                    "component": {
                        "code": "job_fast_execute_script",
                        "data": {
                            "account": {
                                "hook": false,
                                "value": "root"
                            },
                            "ip_list": {
                                "hook": false,
                                "value": "127.0.0.1"
                            },
                            "script_timeout": {
                                "hook": true,
                                "value": "${script_timeout}"
                            },
                            "content": {
                                "hook": false,
                                "value": "${content}"
                            },
                            "script_param": {
                                "hook": false,
                                "value": "${params}"
                            },
                            "script_type": {
                                "hook": true,
                                "value": "${script_type}"
                            }
                        }
                    },
                    "optional": false,
                    "type": "ServiceActivity",
                    "id": "631b6576cc5dfbdcaa4f510ce88a7e67",
                    "loop": null
                }
            },
            "end_event": {
                "type": "EmptyEndEvent",
                "outgoing": "",
                "incoming": "44ab36ebf4cf119edaf2d20401da87e4",
                "id": "60c81e383d048d8a3c574d3436e1b82c",
                "name": ""
            },
            "outputs": [],
            "flows": {
                "fb2f3a8b533ca5c67e2440b4164f7632": {
                    "is_default": false,
                    "source": "48afea1016ab70ee37179fa0eb1e1a14",
                    "id": "fb2f3a8b533ca5c67e2440b4164f7632",
                    "target": "631b6576cc5dfbdcaa4f510ce88a7e67"
                },
                "44ab36ebf4cf119edaf2d20401da87e4": {
                    "is_default": false,
                    "source": "631b6576cc5dfbdcaa4f510ce88a7e67",
                    "id": "44ab36ebf4cf119edaf2d20401da87e4",
                    "target": "60c81e383d048d8a3c574d3436e1b82c"
                }
            },
            "start_event": {
                "type": "EmptyStartEvent",
                "outgoing": "fb2f3a8b533ca5c67e2440b4164f7632",
                "incoming": "",
                "id": "48afea1016ab70ee37179fa0eb1e1a14",
                "name": ""
            },
            "constants": {
                "${script_type}": {
                    "source_tag": "job_fast_execute_script.script_type",
                    "source_info": {
                        "631b6576cc5dfbdcaa4f510ce88a7e67": [
                            "script_type"
                        ]
                    },
                    "name": "script_type",
                    "index": 0,
                    "custom_type": "radio",
                    "value": "4",
                    "show_type": "show",
                    "source_type": "component_inputs",
                    "key": "${script_type}",
                    "validation": "^.*$",
                    "desc": ""
                },
                "${content}": {
                    "source_tag": "",
                    "source_info": {},
                    "name": "content",
                    "index": 2,
                    "custom_type": "textarea",
                    "value": "",
                    "show_type": "show",
                    "source_type": "custom",
                    "key": "${content}",
                    "desc": ""
                },
                "${script_timeout}": {
                    "source_tag": "job_fast_execute_script.script_timeout",
                    "source_info": {
                        "631b6576cc5dfbdcaa4f510ce88a7e67": [
                            "script_timeout"
                        ]
                    },
                    "name": "script_timeout",
                    "index": 1,
                    "custom_type": "input",
                    "value": "",
                    "show_type": "show",
                    "source_type": "component_inputs",
                    "key": "${script_timeout}",
                    "validation": "^.*$",
                    "desc": ""
                },
                "${params}": {
                    "source_tag": "",
                    "source_info": {},
                    "name": "params",
                    "index": 3,
                    "custom_type": "input",
                    "value": "",
                    "show_type": "show",
                    "source_type": "custom",
                    "key": "${params}",
                    "desc": ""
                }
            },
            "gateways": {}
        },
        "bk_biz_name": "blueking",
        "project_id": 3,
        "project_name": "blueking",
        "id": 30,
        "editor": "admin"
    },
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

| Field         | Type      | Description                                      |
|---------------|----------|--------------------------------------------------|
| bk_biz_id     |    string    | the business ID                                  |
| bk_biz_name   |    string    | the business name                                |
| project_id    |    string    | the project ID                                   |
| project_name  |    string    | the project name                                 |
| id            |    int       | flow template ID                                 |
| name          |    string    | flow template name                               |
| category      |    string    | flow template type, the value is described below |
| creator       |    string    | person who created this flow template            |
| create_time   |    string    | datetime when this flow template created         |
| editor        |    string or null | person who edited this flow template last        |
| edit_time     |    string    | datetime when this flow template edited          |
| pipeline_tree |    dict or string      | template tree info. When format=json, it is a dict (details below). When format=yaml, it is a YAML schema string  |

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

#### data.pipeline_tree

| Field      | Type      | Description      |
|-----------|----------|-----------|
|  start_event      |    dict    |      start node     |
|  end_event      |    dict    |      end node    |
|  activities      |    dict    |      task node（standard plugins or subprocess）info    |
|  gateways      |    dict    |      gateways（parallel gateway、exclusive gateway、exclusive gateway）info    |
|  flows      |    dict    |      sequenceFlow（the line between nodes）info    |
|  constants      |    dict    |  global variables, details are described below    |
|  outputs      |    list    |    outputs info, indicate outputs field of global variables|

#### data.pipeline_tree.constants KEY

KEY, the format is like ${key}

#### data.pipeline_tree.constants VALUE

| Field      | Type      | Description      |
|-----------|----------|-----------|
|  key      |    string    |      same with KEY     |
|  name      |    string    |     name    |
|  index      |    int    |       display order at the front end   |
|  desc      |    string    |     description   |
|  source_type  | string   |      source of variable, custom mean manual variable, component_inputs means variables comes from task node inputs parameters, component_outputs means variables comes from task node outputs parameters |
|  custom_type  | string   |      custom type, which is not empty when source_type is custom,  the value is input ,or textarea, or datetime, or int |
|  source_tag   | string   |      source tag and standard plugin info, which is not empty when source_type is  component_inputs or component_outputs  |
|  source_info | dict    |        source info about task node ID  |

### Compact responses

MCP requests always use compact responses. Other requests use compact responses only with the `X-BK-SOPS-Compact: true` header.

The response omits `data.pipeline_tree` by default. Set `include_pipeline_tree=true` to get a trimmed tree without canvas layout details.

With `format=yaml`, `data.pipeline_tree` contains the YAML export even if `include_pipeline_tree` is omitted.
