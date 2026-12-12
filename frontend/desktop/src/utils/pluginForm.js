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

/**
 * 执行内置插件或白名单插件的传统自定义表单注册脚本（将表单配置挂载到 $.atoms）
 * 第三方插件默认由后端返回声明式 inputs 渲染，无需执行自定义表单脚本。
 *
 * @param {String} code 表单定义脚本文本
 * @param {String} pluginCode 插件编码，用于日志定位
 * @param {Object} context 执行上下文，默认绑定 window
 */
export function executePluginForm (code, pluginCode = '', context) {
    if (typeof code !== 'string' || !code.trim()) {
        return
    }
    try {
        // 兼容传统内置插件与白名单插件通过脚本向 $.atoms 注册表单项的协议
        // eslint-disable-next-line no-new-func
        const runner = new Function(code)
        runner.call(context || window)
    } catch (error) {
        console.error(`[pluginForm] failed to load form definition for "${pluginCode || 'unknown'}":`, error)
    }
}

export default executePluginForm
