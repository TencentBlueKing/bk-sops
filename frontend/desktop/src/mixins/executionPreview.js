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
import axios from 'axios'
import { mapState } from 'vuex'
import OutputStream, { OUTPUT_STREAM_PROTOCOL, RETRY_DELAYS, RETRYABLE_END_REASONS } from '@/utils/outputStream.js'

function executionPreviewUrl (kind, projectId, { instanceId, nodeId, subprocessStack, loop, version }) {
    const params = new URLSearchParams({ instance_id: instanceId, node_id: nodeId, loop, version })
    if (subprocessStack) params.set('subprocess_stack', subprocessStack)
    const endpoint = kind === 'stream' ? 'output_stream' : 'reasoning'
    return `taskflow/api/nodes/${endpoint}/${projectId}/?${params}`
}

export default {
    props: {
        previewEnabled: {
            type: Boolean,
            default: true
        }
    },
    data () {
        return {
            outputStream: null,
            reasoningRequest: null,
            streamingOutput: null,
            executionReasoning: null
        }
    },
    computed: {
        ...mapState('project', {
            executionPreviewProjectId: state => state.project_id
        }),
        executionPreviewTarget () {
            const { state, loop, version, output_stream_enabled: enabled, outputStreamCapability } = this.executeInfo
            const { component_code, instance_id, node_id, subprocess_stack } = this.nodeDetailConfig
            if (!this.previewEnabled || !enabled || !version || this.adminView || component_code !== 'remote_plugin'
                || outputStreamCapability?.protocol !== OUTPUT_STREAM_PROTOCOL) return null

            const kind = state === 'RUNNING' ? 'stream' : 'reasoning'
            if (!['RUNNING', 'FINISHED', 'FAILED', 'SKIP'].includes(state)) return null
            return executionPreviewUrl(kind, this.executionPreviewProjectId, {
                instanceId: instance_id,
                nodeId: node_id,
                subprocessStack: subprocess_stack,
                loop,
                version
            })
        }
    },
    watch: {
        executionPreviewTarget: {
            immediate: true,
            handler (url) {
                this.closeExecutionPreview()
                if (!url) return
                if (this.executeInfo.state === 'RUNNING') {
                    this.outputStream = new OutputStream({
                        url,
                        outputAliases: this.executeInfo.outputAliases,
                        onChange: state => {
                            this.streamingOutput = state.key && state.status !== 'unsupported' ? state : null
                        }
                    })
                    this.outputStream.open()
                    return
                }
                this.loadExecutionReasoning(url)
            }
        }
    },
    beforeDestroy () {
        this.closeExecutionPreview()
    },
    methods: {
        async loadExecutionReasoning (url) {
            const request = new AbortController()
            this.reasoningRequest = request
            for (const delay of [0, ...RETRY_DELAYS]) {
                if (delay) await new Promise(resolve => setTimeout(resolve, delay))
                if (request !== this.reasoningRequest) return
                try {
                    const response = await axios.get(url, { signal: request.signal, showErrorMessage: false })
                    if (request !== this.reasoningRequest) return
                    const { result, data, reason } = response.data
                    if (!result && RETRYABLE_END_REASONS.includes(reason)) continue
                    if (result && Array.isArray(data?.messages) && data.messages.length) {
                        const key = this.executeInfo.outputStreamCapability?.output_key || 'output'
                        this.executionReasoning = {
                            key: this.executeInfo.outputAliases?.[key] || key,
                            messages: data.messages
                        }
                    }
                    return
                } catch (error) {
                    if (axios.isCancel(error)) return
                    const status = error.response?.status ?? error.status
                    if (status && status !== 429 && status < 500) return
                }
            }
        },
        closeExecutionPreview () {
            if (this.outputStream) this.outputStream.close()
            if (this.reasoningRequest) this.reasoningRequest.abort()
            this.outputStream = null
            this.reasoningRequest = null
            this.streamingOutput = null
            this.executionReasoning = null
        }
    }
}
