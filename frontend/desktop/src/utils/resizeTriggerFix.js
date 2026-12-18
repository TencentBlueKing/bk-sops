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
 * 绕过 bk-magic-vue resize 监听的缺陷
 *
 * bk-magic-vue 添加 resize 监听时用 addEventListener('scroll', handler, true)，移除时漏了 capture 参数，
 * 监听器实际没被移除，只把元素的 __resizeTrigger__ 置为 false。之后该元素内任何滚动都会报
 * "Cannot read properties of undefined (reading 'firstElementChild')"（如 bk-resize-layout 销毁后、DOM 还在时）。
 *
 * 在捕获阶段先修复滚动区域及其祖先上残留的监听器所需的结构。
 * 预览销毁时解除监听，并回收仍未被 resize 组件接管的结构。
 */
function restoreTrigger (el) {
    const trigger = document.createElement('div')
    trigger.className = 'resize-triggers'
    trigger.innerHTML = '<div class="expand-trigger"><div></div></div><div class="contract-trigger"></div>'
    el.appendChild(trigger)
    el.__resizeTrigger__ = trigger
    return trigger
}

export default function installResizeTriggerFix (scrollContainer) {
    const restored = new Map()
    const onScroll = (event) => {
        if (!scrollContainer || !(event.target instanceof Node) || !scrollContainer.contains(event.target)) return
        event.composedPath().forEach(el => {
            if (el.__resizeTrigger__ === false) restored.set(el, restoreTrigger(el))
        })
    }
    document.addEventListener('scroll', onScroll, true)
    return () => {
        document.removeEventListener('scroll', onScroll, true)
        restored.forEach((trigger, el) => {
            if (el.__resizeTrigger__ === trigger && !el.__resizeListeners__?.length) {
                trigger.remove()
                el.__resizeTrigger__ = false
            }
        })
    }
}
