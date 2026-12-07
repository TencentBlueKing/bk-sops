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
export const RETRY_DELAYS = [1000, 2000, 4000]
export const RETRYABLE_END_REASONS = ['not_ready', 'busy', 'upstream_error']

export function executionPreviewUrl (kind, projectId, { instanceId, nodeId, subprocessStack, loop, version }) {
    const params = new URLSearchParams({ instance_id: instanceId, node_id: nodeId, loop, version })
    if (subprocessStack) params.set('subprocess_stack', subprocessStack)
    const endpoint = kind === 'stream' ? 'output_stream' : 'reasoning'
    return `taskflow/api/nodes/${endpoint}/${projectId}/?${params}`
}

export default class AnswerStream {
    constructor ({ url, onChange }) {
        this.url = url
        this.onChange = onChange
        this.source = null
        this.retryTimer = null
        this.retries = 0
        this.closed = false
        // 新连接或新一轮回放出第一段内容前，不清空已显示的文本
        this.pendingClear = false
        this.state = { key: '', events: [], text: '', status: 'connecting' }
    }

    open () {
        if (this.closed) return
        const source = new EventSource(`${window.SITE_URL}${this.url}`)
        this.source = source
        const on = (name, handler) => {
            source.addEventListener(name, (event) => {
                // 旧连接的迟到事件直接丢弃
                if (this.source !== source) return
                try {
                    handler(event.data ? JSON.parse(event.data) : {})
                } catch {
                    this.finish('broken')
                }
            })
        }
        on('ready', ({ output_key: key }) => {
            this.pendingClear = true
            this.update({ key: key || 'output', status: 'streaming' })
        })
        // 新一轮开始（RUN_STARTED）：同样等第一段内容到达再清空，避免画面闪空
        on('reset', () => {
            this.pendingClear = true
        })
        on('agui', event => this.append(event))
        on('end', ({ reason }) => {
            if (RETRYABLE_END_REASONS.includes(reason)) {
                this.reconnect()
                return
            }
            // 回放没有新内容时保留已收到的内容；结束正在生成的消息（如思考中、正文中断开）
            this.pendingClear = false
            if (this.state.events.length) this.append({ type: 'RUN_FINISHED' })
            this.finish(['completed', 'finished'].includes(reason) ? 'done' : 'broken')
        })
        on('unsupported', () => this.finish('unsupported'))
        source.onerror = () => {
            if (this.source !== source) return
            this.reconnect()
        }
    }

    reconnect () {
        this.closeSource()
        if (this.retries >= RETRY_DELAYS.length) {
            this.update({ status: 'broken' })
            return
        }
        this.update({ status: 'reconnecting' })
        this.retryTimer = setTimeout(() => this.open(), RETRY_DELAYS[this.retries++])
    }

    append (event) {
        let { events, text } = this.state
        if (this.pendingClear) {
            this.pendingClear = false
            events = []
            text = ''
        }
        // 冻结后 Vue 不再深度监听每个事件
        events.push(Object.freeze(event))
        if (['TEXT_MESSAGE_CONTENT', 'TEXT_MESSAGE_CHUNK'].includes(event.type)) text += event.delta || ''
        this.update({ events, text })
    }

    update (patch) {
        this.state = { ...this.state, ...patch }
        if (!this.closed) this.onChange(this.state)
    }

    finish (status) {
        this.closeSource()
        this.update({ status })
    }

    closeSource () {
        if (this.source) {
            this.source.close()
            this.source = null
        }
    }

    close () {
        this.closed = true
        clearTimeout(this.retryTimer)
        this.closeSource()
    }
}
