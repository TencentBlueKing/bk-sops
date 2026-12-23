/**
* Tencent is pleased to support the open source community by making 蓝鲸智云PaaS平台社区版 (BlueKing PaaS Community
* Edition) available.
* Copyright (C) 2017 THL A29 Limited, a Tencent company. All rights reserved.
* Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
* You may obtain a copy of the License at
* http://opensource.org/licenses/MIT
* Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
* an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
* specific language governing permissions and limitations under the License.
*/

// 从当前路由取项目。公共流程管理没有项目，上一次访问的业务可能仍留在 Vuex 中。
export function subflowPreviewScope (route, isCommon) {
    const scope = isCommon ? { template_source: 'common' } : {}
    if (route.params.project_id) {
        scope.project_id = route.params.project_id
    }
    return scope
}

// 同一数字 ID 可能同时对应项目流程和公共流程，同一流程也可以使用不同执行方案。
export function selectSubflowForms (forms, tpl) {
    const schemes = tpl.scheme_id_list.join(',')
    const selected = forms.filter(item => {
        return item.template_source === tpl.template_source && item.scheme_id_list.join(',') === schemes
    })
    const latest = selected.find(item => item.is_current)
    const current = tpl.version ? selected.find(item => item.version === tpl.version) : latest
    return { latest, current }
}
