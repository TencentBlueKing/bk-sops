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
import AnswerStream, { answerUrl, RETRY_DELAYS, RETRYABLE_END_REASONS } from '@/utils/answerStream.js'

export default {
    data () {
        return {
            answerStream: null,
            answerHistoryRequest: null,
            streamingOutput: null,
            finishedStream: null
        }
    },
    computed: {
        ...mapState('project', {
            answerStreamProjectId: state => state.project_id
        }),
        answerStreamTarget () {
            const { state, loop, version, output_stream_enabled: enabled, answerStreamCapability } = this.executeInfo
            const { component_code, instance_id, node_id, subprocess_stack } = this.nodeDetailConfig
            if (!enabled || !version || this.adminView || component_code !== 'remote_plugin'
                || answerStreamCapability?.protocol !== 'agui-sse-v1') return null

            const kind = state === 'RUNNING' ? 'stream' : 'history'
            if (!['RUNNING', 'FINISHED', 'FAILED'].includes(state)) return null
            return answerUrl(kind, this.answerStreamProjectId, {
                instanceId: instance_id,
                nodeId: node_id,
                subprocessStack: subprocess_stack,
                loop,
                version
            })
        }
    },
    watch: {
        answerStreamTarget: {
            immediate: true,
            handler (url) {
                this.closeAnswerStream()
                if (!url) return
                if (this.executeInfo.state === 'RUNNING') {
                    this.answerStream = new AnswerStream({
                        url,
                        onChange: state => {
                            this.streamingOutput = state.key && state.status !== 'unsupported' ? state : null
                        }
                    })
                    this.answerStream.open()
                    return
                }
                this.loadAnswerHistory(url)
            }
        }
    },
    beforeDestroy () {
        this.closeAnswerStream()
    },
    methods: {
        async loadAnswerHistory (url) {
            const request = new AbortController()
            this.answerHistoryRequest = request
            for (const delay of [0, ...RETRY_DELAYS]) {
                if (delay) await new Promise(resolve => setTimeout(resolve, delay))
                if (request !== this.answerHistoryRequest) return
                try {
                    const response = await axios.get(url, { signal: request.signal, showErrorMessage: false })
                    if (request !== this.answerHistoryRequest) return
                    const { result, data, reason } = response.data
                    if (!result && RETRYABLE_END_REASONS.includes(reason)) continue
                    if (result && Array.isArray(data?.messages) && data.messages.length) {
                        this.finishedStream = {
                            key: this.executeInfo.answerStreamCapability.output_key,
                            events: [{ type: 'MESSAGES_SNAPSHOT', messages: data.messages }]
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
        closeAnswerStream () {
            if (this.answerStream) this.answerStream.close()
            if (this.answerHistoryRequest) this.answerHistoryRequest.abort()
            this.answerStream = null
            this.answerHistoryRequest = null
            this.streamingOutput = null
            this.finishedStream = null
        }
    }
}
