<template>
    <section class="info-section outputs-section" data-test-id="taskExecute_form_outputParams">
        <div class="section-title-wrap">
            <i
                class="trigger common-icon-next-triangle-shape"
                :class="{ 'is-expand': isExpand }"
                @click="isExpand = !isExpand"></i>
            {{ $t('输出参数') }}
            <div class="origin-value" v-if="isReadyStatus && !adminView">
                <bk-switcher size="small" @change="outputSwitcher" v-model="isShowOutputOrigin"></bk-switcher>
                {{ 'Code' }}
            </div>
        </div>
        <NoData v-if="!isReadyStatus && isExpand" :message="$t('暂无输出')"></NoData>
        <template v-else-if="!adminView && isExpand">
            <template v-if="!isShowOutputOrigin">
                <LongTextViewer
                    v-for="output in longTextOutputs"
                    :key="output.key"
                    ref="viewers"
                    :text="getOutputText(output)"
                    :events="getOutputEvents(output)"
                    :format="getTextFormat(output)"
                    :follow="!!output.streaming">
                    <template #title>
                        <span class="output-title" v-bk-overflow-tips>
                            {{ output.name && output.name !== output.key ? output.name : defaultOutputTitle }}
                        </span>
                        <span class="output-label" v-bk-overflow-tips>{{ output.key }}</span>
                        <span
                            v-if="output.streaming && !isThinking"
                            :class="['streaming-status', streamingOutput.status]"
                            :title="streamingStatusText">
                            <i v-if="streamingOutput.status === 'reconnecting'" class="common-icon-loading"></i>
                            {{ streamingOutput.status === 'streaming' ? $t('生成中') : streamingStatusText }}
                        </span>
                    </template>
                </LongTextViewer>
                <table class="operation-table outputs-table" v-if="plainOutputs.length || !longTextOutputs.length">
                    <thead>
                        <tr>
                            <th class="output-name">{{ $t('参数名') }}</th>
                            <th class="output-key">{{ $t('参数Key') }}</th>
                            <th class="output-value">{{ $t('参数值') }}</th>
                        </tr>
                    </thead>
                    <tbody>
                        <tr v-for="(output, index) in plainOutputs" :key="index">
                            <td class="output-name">{{ getOutputName(output) }}</td>
                            <td class="output-key">{{ output.key }}</td>
                            <td
                                v-if="isUrl(output.value) || Array.isArray(output.value)"
                                class="output-value"
                                v-bk-overflow-tips
                                v-html="getOutputValue(output)">
                            </td>
                            <td v-else class="output-value" v-bk-overflow-tips>{{ getOutputValue(output) }}</td>
                        </tr>
                        <tr v-if="!plainOutputs.length">
                            <td colspan="3"><no-data></no-data></td>
                        </tr>
                    </tbody>
                </table>
            </template>
            <full-code-editor v-else :value="outputsInfo"></full-code-editor>
        </template>
        <div class="code-block-wrap" v-else-if="isExpand">
            <VueJsonPretty :data="outputsInfo" v-if="outputsInfo"></VueJsonPretty>
            <NoData v-else></NoData>
        </div>
    </section>
</template>

<script>
    import VueJsonPretty from 'vue-json-pretty'
    import NoData from '@/components/common/base/NoData.vue'
    import FullCodeEditor from '@/components/common/FullCodeEditor.vue'
    import { URL_REG } from '@/constants/index.js'
    import tools from '@/utils/tools.js'
    import longTextOutputs from '@/mixins/longTextOutputs.js'
    export default {
        components: {
            VueJsonPretty,
            NoData,
            FullCodeEditor
        },
        mixins: [longTextOutputs],
        props: {
            adminView: {
                type: Boolean,
                default: false
            },
            outputs: {
                type: Array,
                default: () => ([])
            },
            nodeDetailConfig: {
                type: Object,
                default: () => ({})
            },
            isReadyStatus: {
                type: Boolean,
                default: false
            }
        },
        data () {
            return {
                isShowOutputOrigin: false,
                outputsInfo: null,
                isExpand: true
            }
        },
        watch: {
            outputs: {
                handler (val) {
                    this.outputsInfo = this.isShowOutputOrigin ? JSON.stringify(val, null, 4) : tools.deepClone(val)
                },
                immediate: true
            }
        },
        methods: {
            outputSwitcher () {
                this.outputsInfo = this.isShowOutputOrigin ? JSON.stringify(this.outputs, null, 4) : tools.deepClone(this.outputs)
            },
            getOutputName (output) {
                if (this.nodeDetailConfig.component_code === 'job_execute_task' && output.perset) {
                    return output.key
                }
                return output.name
            },
            isUrl (val) {
                return typeof val === 'string' && URL_REG.test(val)
            },
            getOutputValue (output) {
                if (output.value === 'undefined' || output.value === '') {
                    return '--'
                } else if (!output.preset && this.nodeDetailConfig.component_code === 'job_execute_task') {
                    return this.filterXSS(JSON.stringify(output.value))
                } else if (Array.isArray(output.value)) {
                    if (!output.value.length) return '--'
                    return output.value.reduce((acc, cur) => {
                        let str = this.filterXSS(cur)
                        if (this.isUrl(cur)) {
                            str = `<a style="color: #3a84ff; word-break: break-all;" target="_blank" href="${cur}">${cur}</a>`
                        }
                        acc = acc ? acc + '</br>' + str : str
                        return acc
                    }, '')
                } else {
                    if (this.isUrl(output.value)) {
                        return `<a style="color: #3a84ff; word-break: break-all;" target="_blank" href="${output.value}">${output.value}</a>`
                    }
                    return this.filterXSS(JSON.stringify(output.value))
                }
            }
        }
    }
</script>

<style lang="scss" scoped>
    .outputs-section .long-text-viewer:not(.full-status),
    .outputs-section .operation-table {
        width: calc(100% - 24px);
        margin: 13px 12px 0;
    }
    .outputs-section .operation-table {
        flex: 1;
        table-layout: fixed;
        th, td {
            width: 30%;
            padding: 16px 13px;
            font-weight: normal;
            color: #313238;
            background: #f5f7fa;
            border: none;
            border-bottom: 1px solid #dcdee5;
        }
        td {
            color: #63656e;
            background: #fff;
        }
        .output-value {
            width: 50%;
            overflow: hidden;
            text-overflow: ellipsis;
            white-space: nowrap;
            word-break: break-all;
        }
    }
    .outputs-section .full-code-editor {
        height: 400px;
        margin: 13px 12px 0;
    }
    .no-data-wrapper {
        margin-top: 32px;
    }
    .output-title,
    .output-label {
        overflow: hidden;
        text-overflow: ellipsis;
        white-space: nowrap;
    }
    .output-title {
        color: #1c2942;
        font-size: 14px;
        font-weight: 600;
    }
    .output-label {
        color: #8190aa;
        font-size: 12px;
    }
    .streaming-status {
        flex-shrink: 0;
        max-width: 60%;
        overflow: hidden;
        text-overflow: ellipsis;
        white-space: nowrap;
        color: #63656e;
        &.streaming {
            padding-left: 4px;
            font-size: 12px;
            color: #3567f5;
            &::before {
                content: '';
                display: inline-block;
                width: 7px;
                height: 7px;
                margin: 0 8px 1px 4px;
                border-radius: 50%;
                background: currentColor;
                box-shadow: 0 0 0 3px #e4edff;
            }
        }
        &.reconnecting,
        &.broken {
            color: #ff9c01;
        }
        .common-icon-loading {
            display: inline-block;
            animation: loading 1.4s infinite linear;
        }
    }
</style>
