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
export const OUTPUT_STREAM_PROTOCOL = 'agui-sse-v1'
export const RETRY_DELAYS = [1000, 2000, 4000]
export const RETRYABLE_END_REASONS = ['not_ready', 'busy', 'upstream_error']

// 快速循环或重试可能在两次轮询间完成，前后状态相同也要跟进新的执行记录。
export function previewExecutionChanged (current, previous) {
    return current.loop !== previous.loop || current.retry !== previous.retry
        || current.skip !== previous.skip || current.error_ignored !== previous.error_ignored
        || (current.state !== previous.state && [current.state, previous.state].includes('RUNNING'))
}

// 与节点详情的 _format_outputs 一致，勾选为全局变量的输出使用变量名展示。
export function previewOutputConfig (outputs, constants, nodeId) {
    const outputAliases = Object.create(null)
    const outputMediaTypes = {}
    for (const [name, variable] of Object.entries(constants || {})) {
        if (variable?.source_type !== 'component_outputs') continue
        const key = variable.source_info?.[nodeId]?.[0]
        if (key) outputAliases[key] = name.slice(2, -1)
    }
    for (const { key, mediaType } of outputs) {
        if (mediaType) outputMediaTypes[outputAliases[key] || key] = mediaType
    }
    return { outputAliases, outputMediaTypes }
}

// 仅在实时状态已结束、同一节点的详情仍在运行时补查，避免重复拉取正式输出。
export function previewRefreshDelay (detail, current, retry) {
    if (detail.id !== current.id || detail.state !== 'RUNNING') return
    if (current.state === 'SKIP' && !detail.output_stream_enabled) return
    if (['FINISHED', 'FAILED', 'SKIP'].includes(current.state)) return RETRY_DELAYS[retry]
}

// 顶部空间有限，优先展示最新一行，长行保留末尾，避免一直看到同一段开头。
export function latestOutputLine (text = '') {
    const tail = text.slice(-96).trimEnd()
    const line = tail.slice(tail.lastIndexOf('\n') + 1).trim().replace(/^#{1,6}\s+/, '')
    const chars = Array.from(line)
    return chars.length > 32 ? '…' + chars.slice(-32).join('') : line
}

export default class OutputStream {
    constructor ({ url, onChange, outputAliases }) {
        this.outputAliases = outputAliases
        this.url = url
        this.onChange = onChange
        this.source = null
        this.retryTimer = null
        this.retries = 0
        this.lastSequence = ''
        this.highestSequence = 0
        this.closed = false
        this.replay = null
        this.state = { key: '', events: [], text: '', status: 'connecting' }
    }

    open () {
        if (this.closed) return
        const streamUrl = this.lastSequence
            ? `${this.url}${this.url.includes('?') ? '&' : '?'}after_sequence=${encodeURIComponent(this.lastSequence)}`
            : this.url
        const source = new EventSource(`${window.SITE_URL}${streamUrl}`)
        this.source = source
        const on = (name, handler) => {
            source.addEventListener(name, (event) => {
                // 旧连接的迟到事件直接丢弃
                if (this.source !== source) return
                try {
                    handler(event.data ? JSON.parse(event.data) : {}, event)
                } catch {
                    this.finish('broken')
                }
            })
        }
        on('ready', ({ output_key: key, resumed }) => {
            if (!resumed) this.lastSequence = ''
            // 续传退回全量回放时，追上已显示的内容后再切换。
            this.replay = !resumed && this.state.events.length ? { events: [], text: '' } : null
            const outputKey = key || 'output'
            this.update({ key: this.outputAliases?.[outputKey] || outputKey, status: 'streaming' })
        })
        // 新一轮开始（RUN_STARTED）：同样等第一段内容到达再清空，避免画面闪空
        on('reset', () => {
            this.lastSequence = ''
            this.replay = { events: [], text: '', newTurn: true }
        })
        on('agui', (data, event) => {
            this.append(data)
            // 回放中途断开时，不能拿尚未展示的游标续接旧正文。
            if (!this.replay && event.lastEventId && /^\d+$/.test(event.lastEventId)) {
                const sequence = Number(event.lastEventId)
                // 全量回放和旧插件的无序号事件不能刷新重试次数。
                if (sequence > this.highestSequence) {
                    this.highestSequence = sequence
                    this.retries = 0
                }
                this.lastSequence = event.lastEventId
            }
        })
        on('end', ({ reason }) => {
            if (RETRYABLE_END_REASONS.includes(reason)) {
                this.reconnect()
                return
            }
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
            this.finish('broken')
            return
        }
        this.update({ status: 'reconnecting' })
        this.retryTimer = setTimeout(() => this.open(), RETRY_DELAYS[this.retries++])
    }

    append (event) {
        const target = this.replay || this.state
        const { events } = target
        // 冻结后 Vue 不再深度监听每个事件
        events.push(Object.freeze(event))
        const isText = ['TEXT_MESSAGE_CONTENT', 'TEXT_MESSAGE_CHUNK'].includes(event.type)
        const text = target.text + (isText ? event.delta || '' : '')
        // 引导只保留最近一小段，重放追平前不覆盖当前摘录，正文不拼接思考内容。
        let { thinking, excerpt = '' } = target
        const isThought = event.type === 'THINKING_TEXT_MESSAGE_CONTENT'
        if ((isThought || isText) && event.delta) {
            excerpt = ((thinking === isThought ? excerpt : '') + event.delta).slice(-96)
            thinking = isThought
        }
        if (this.replay) {
            Object.assign(this.replay, { text, thinking, excerpt })
            if (this.replay.newTurn) {
                if (!text && !(event.type === 'THINKING_TEXT_MESSAGE_CONTENT' && event.delta)) return
            } else if (this.state.text ? text.length < this.state.text.length : events.length < this.state.events.length) {
                return
            }
            this.replay = null
        }
        this.update({ events, text, thinking, excerpt })
    }

    update (patch) {
        this.state = { ...this.state, ...patch }
        if (!this.closed) this.onChange(this.state)
    }

    finish (status) {
        this.closeSource()
        // 重连尚未收到新内容时，保留上一条连接已经展示的内容。
        this.replay = null
        if (status !== 'unsupported' && this.state.events.length) this.append({ type: 'RUN_FINISHED' })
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
        this.replay = null
        clearTimeout(this.retryTimer)
        this.closeSource()
    }
}
