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
 * 输出参数中的第三方插件长文本（含运行中的流式输出）：在普通参数表之前单独展示
 * 使用方需有 outputsInfo（输出数组）和 nodeDetailConfig
 * 节点结束后用历史消息展示思考过程，正文取节点正式输出
 */
import LongTextViewer from '@/components/common/LongTextViewer.vue'
import { isAgentComponent } from '@/utils/checkDataType.js'
import { URL_REG } from '@/constants/index.js'

// 插件在 Outputs schema 中用 contentMediaType 声明的长文本显示格式
const MEDIA_TYPE_FORMATS = {
    'text/markdown': 'markdown',
    'text/plain': 'text'
}

export default {
    components: {
        LongTextViewer
    },
    props: {
        pluginInputs: Object,
        // 第三方插件输出 key → 声明的 contentMediaType
        outputMediaTypes: {
            type: Object,
            default: () => ({})
        },
        // 运行中第三方插件的流式输出 { key, events, text, status }，null 表示不展示
        streamingOutput: {
            type: Object,
            default: null
        },
        // 节点执行结束后读取的思考消息 { key, messages }，null 表示没有
        executionReasoning: {
            type: Object,
            default: null
        }
    },
    computed: {
        defaultOutputTitle () {
            const { component_code: code, componentData: data } = this.nodeDetailConfig
            return isAgentComponent({ code, data }, this.pluginInputs) ? this.$t('智能体输出') : this.$t('输出预览')
        },
        isThinking () {
            return this.streamingOutput?.status === 'streaming' && this.streamingOutput.thinking
        },
        liveOutputKey () {
            if (!this.isExpand || this.isShowOutputOrigin || this.streamingOutput?.status !== 'streaming') return
            return this.streamingOutput.key
        },
        outputRows () {
            if (!Array.isArray(this.outputsInfo)) return []
            const rows = this.outputsInfo
            const preview = this.streamingOutput || this.executionReasoning
            if (!preview?.key) return rows
            const { key } = preview
            const previewRow = { name: key, value: '', ...rows.find(item => item.key === key), key, streaming: !!this.streamingOutput }
            return [previewRow, ...rows.filter(item => item.key !== key)]
        },
        longTextOutputs () {
            return this.outputRows.filter(item => this.getTextFormat(item))
        },
        // 其余输出按原样显示；Code 模式下 outputsInfo 为字符串，原样返回
        plainOutputs () {
            if (!Array.isArray(this.outputsInfo)) return this.outputsInfo
            return this.outputRows.filter(item => !this.getTextFormat(item))
        },
        // 思考过程 + 正式输出正文；没有思考过程时返回 null，按普通长文本显示
        reasoningOutputEvents () {
            if (!this.executionReasoning) return null
            const { key, messages } = this.executionReasoning
            const reasoning = { type: 'MESSAGES_SNAPSHOT', messages }
            const output = this.outputRows.find(item => item.key === key)
            if (!output || typeof output.value !== 'string' || !output.value) return [reasoning]
            return [
                reasoning,
                { type: 'TEXT_MESSAGE_START', messageId: 'output', role: 'assistant' },
                { type: 'TEXT_MESSAGE_CONTENT', messageId: 'output', delta: output.value },
                { type: 'TEXT_MESSAGE_END', messageId: 'output' }
            ]
        },
        streamingStatusText () {
            return {
                streaming: this.$t('生成中，最终结果以节点完成后的输出为准'),
                done: this.$t('生成完毕，等待节点结束'),
                reconnecting: this.$t('连接中断，正在重连'),
                broken: this.$t('连接中断，节点结束后将显示最终输出')
            }[this.streamingOutput?.status] || ''
        }
    },
    watch: {
        liveOutputKey: {
            immediate: true,
            handler (key) {
                this.stopPreviewGuide()
                if (!key) return
                this.$nextTick(() => {
                    // 流式输出始终排在首位。仅在可见性变化时更新引导，不随每个片段测量布局。
                    const target = this.$refs.viewers?.[0]?.$el
                    if (!target || this.liveOutputKey !== key) return
                    const root = target.closest('.scroll-area')
                    const observer = new IntersectionObserver(([entry]) => {
                        if (this.previewObserver !== observer) return
                        const above = entry.boundingClientRect.bottom <= entry.rootBounds?.top
                        this.$emit('preview-guide', entry.isIntersecting ? null : {
                            target,
                            above,
                            getExcerpt: () => this.streamingOutput?.excerpt
                        })
                    }, { root })
                    this.previewObserver = observer
                    observer.observe(target)
                })
            }
        }
    },
    beforeDestroy () {
        this.stopPreviewGuide()
    },
    methods: {
        stopPreviewGuide () {
            if (!this.previewObserver) return
            this.previewObserver.disconnect()
            this.previewObserver = null
            this.$emit('preview-guide', null)
        },
        getOutputText (output) {
            return output.streaming ? this.streamingOutput.text : String(output.value ?? '')
        },
        // 交给 LongTextViewer 的 AG-UI 事件：流式中用实时事件，结束后用保留的思考过程；返回同一数组，避免重画
        getOutputEvents (output) {
            if (output.streaming) return this.streamingOutput.events
            return output.key === this.executionReasoning?.key ? this.reasoningOutputEvents : null
        },
        // 长文本显示格式（markdown | text）：流式行、明确声明的 Markdown 或多行纯文本；空表示按原单元格显示
        getTextFormat (output) {
            if (this.nodeDetailConfig.component_code !== 'remote_plugin') return ''
            // 结构化输出沿用普通单元格展示，避免转换为 [object Object] 或被思考消息遮住。
            if (!output.streaming && output.value != null && typeof output.value !== 'string') return ''
            const mediaType = this.outputMediaTypes[output.key]
            const format = MEDIA_TYPE_FORMATS[mediaType] || 'text'
            if (output.streaming || this.executionReasoning?.key === output.key) return format
            const { value } = output
            if (typeof value !== 'string' || !value || URL_REG.test(value)) return ''
            return mediaType === 'text/markdown' || (mediaType === 'text/plain' && value.includes('\n')) ? format : ''
        }
    }
}
