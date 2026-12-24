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
<template>
    <div :class="['long-text-viewer', { 'full-status': isFullScreen }]">
        <div class="text-toolbar">
            <div class="text-title"><slot name="title"></slot></div>
            <div class="text-actions">
                <div v-if="isMarkdown && !previewUnavailable" class="bk-button-group">
                    <bk-button size="small" :class="{ 'is-selected': !showRaw }" @click="showRaw = false">{{ $t('预览') }}</bk-button>
                    <bk-button size="small" :class="{ 'is-selected': showRaw }" @click="showRaw = true">{{ $t('原文') }}</bk-button>
                </div>
                <i
                    class="bk-icon icon-copy tool-icon"
                    v-bk-tooltips="{ boundary: 'window', content: $t('复制原文') }"
                    @click="onCopy">
                </i>
                <i
                    :class="['bk-icon', 'tool-icon', isFullScreen ? 'icon-un-full-screen' : 'icon-full-screen']"
                    v-bk-tooltips="{ boundary: 'window', content: isFullScreen ? $t('退出') : $t('全屏') }"
                    @click="toggleFullScreen">
                </i>
            </div>
        </div>
        <div v-if="showPreview" ref="box" class="text-box agent-text" v-on="scrollListeners">
            <AgentMessages
                :key="format"
                :events="previewEvents"
                :has-output="!!text"
                :reasoning-only="!isMarkdown"
                @unavailable="previewUnavailable = true"
                @update="scrollToEnd">
            </AgentMessages>
            <pre v-if="!isMarkdown" class="plain-text">{{ text }}</pre>
        </div>
        <pre v-else ref="box" class="text-box" v-on="scrollListeners">{{ text }}</pre>
        <slot></slot>
    </div>
</template>

<script>
    import AgentMessages from '@/components/common/AgentMessages/index.vue'
    /**
     * 多行长文本展示：保留换行、限高滚动，可复制原文、全屏查看（Esc 退出）
     * format 为 markdown 时默认用小鲸的消息组件渲染（代码块高亮等与小鲸一致），可切换原文；
     * 传入 events（AG-UI 事件）时渲染其中的思考过程和正文，text 为正文原文
     * follow 为 true 时（如流式输出）内容增长自动滚到底部，用户向上滚动后暂停跟随
     */
    export default {
        name: 'LongTextViewer',
        components: {
            AgentMessages
        },
        props: {
            text: {
                type: String,
                default: ''
            },
            format: {
                type: String,
                default: 'text' // text | markdown
            },
            follow: {
                type: Boolean,
                default: false
            },
            events: {
                type: Array,
                default: null
            }
        },
        data () {
            return {
                showRaw: false,
                previewUnavailable: false,
                followBottom: true,
                isFullScreen: false
            }
        },
        computed: {
            scrollListeners () {
                if (!this.follow) return {}
                return {
                    scroll: this.onScroll,
                    wheel: this.onScrollInput,
                    touchmove: this.onScrollInput,
                    mousedown: this.onScrollInput,
                    keydown: this.onScrollInput
                }
            },
            isMarkdown () {
                return this.format === 'markdown'
            },
            showPreview () {
                return !this.showRaw && !this.previewUnavailable && (this.isMarkdown || this.events?.length > 0)
            },
            previewEvents () {
                if (this.events) return this.events
                return [
                    { type: 'TEXT_MESSAGE_START', messageId: 'text', role: 'assistant' },
                    { type: 'TEXT_MESSAGE_CONTENT', messageId: 'text', delta: this.text },
                    { type: 'TEXT_MESSAGE_END', messageId: 'text' }
                ]
            }
        },
        watch: {
            follow (val) {
                if (val) {
                    this.followBottom = true
                    this.scrollToEnd()
                }
            },
            text: 'scrollToEnd',
            showRaw: 'scrollToEnd',
            previewUnavailable: 'scrollToEnd',
            isFullScreen: 'scrollToEnd'
        },
        created () {
            this.scrollFrame = null
        },
        beforeDestroy () {
            if (this.scrollFrame && typeof cancelAnimationFrame === 'function') {
                cancelAnimationFrame(this.scrollFrame)
                this.scrollFrame = null
            }
            document.removeEventListener('keydown', this.onKeydown)
        },
        methods: {
            // 与 FullCodeEditor 一致：铺满窗口查看，Esc 或再次点击图标退出
            toggleFullScreen () {
                this.isFullScreen = !this.isFullScreen
                document[this.isFullScreen ? 'addEventListener' : 'removeEventListener']('keydown', this.onKeydown)
            },
            onKeydown (e) {
                if (e.key === 'Escape') this.toggleFullScreen()
            },
            onCopy () {
                document.addEventListener('copy', this.copyHandler)
                document.execCommand('copy')
                document.removeEventListener('copy', this.copyHandler)
            },
            copyHandler (e) {
                e.preventDefault()
                e.clipboardData.setData('text/plain', this.text)
                this.$bkMessage({
                    message: this.$t('已复制'),
                    theme: 'success'
                })
            },
            scrollToEnd () {
                if (!this.follow || !this.followBottom || this.scrollFrame) return
                const run = () => {
                    this.scrollFrame = null
                    if (!this.follow || !this.followBottom) return
                    const el = this.$refs.box
                    if (!el) return
                    el.scrollTop = el.scrollHeight
                }
                if (typeof requestAnimationFrame === 'function') {
                    this.scrollFrame = requestAnimationFrame(run)
                } else {
                    this.$nextTick(run)
                }
            },
            // 异步排版也会改变 scrollTop。只有用户上翻、触摸滚动或拖动滚动条时才暂停跟随。
            onScrollInput (event) {
                const el = this.$refs.box
                if (!el || el.scrollHeight <= el.clientHeight) return
                if (event.type === 'wheel' && event.deltaY >= 0) return
                if (event.type === 'keydown' && !['ArrowUp', 'PageUp', 'Home'].includes(event.key)) return
                if (event.type === 'mousedown' && (event.target !== el || event.offsetX < el.clientWidth)) return
                this.followBottom = false
            },
            onScroll () {
                const el = this.$refs.box
                if (el && el.scrollHeight - el.scrollTop - el.clientHeight < 20) this.followBottom = true
            }
        }
    }
</script>

<style lang="scss" scoped>
    .long-text-viewer {
        min-width: 0;
        .text-toolbar {
            display: flex;
            align-items: center;
            flex-wrap: wrap;
            gap: 6px 12px;
            padding-bottom: 12px;
        }
        .text-title {
            display: flex;
            flex: 1 1 auto;
            min-width: 0;
            align-items: center;
            gap: 8px;
        }
        .text-actions {
            display: flex;
            align-items: center;
            gap: 12px;
            margin-left: auto;
            flex-shrink: 0;
            white-space: nowrap;
            .bk-button-group {
                display: flex;
                padding: 3px;
                border-radius: 6px;
                background: #eff3f9;
                .bk-button {
                    height: 26px;
                    min-width: auto;
                    padding: 0 12px;
                    line-height: 26px;
                    color: #465673;
                    background: transparent;
                    border: none;
                    border-radius: 4px;
                    margin: 0;
                    &:hover {
                        color: #3567f5;
                    }
                    &.is-selected {
                        color: #3567f5;
                        background: #fff;
                        box-shadow: 0 1px 3px #1b3c7b12;
                    }
                }
            }
            .tool-icon {
                font-size: 16px;
                color: #979ba5;
                cursor: pointer;
                &:hover {
                    color: #3a84ff;
                }
            }
        }
        .text-box {
            max-height: clamp(320px, 48vh, 560px);
            font-size: 13px;
            line-height: 22px;
            margin: 0;
            padding: 0;
            overflow: auto;
            white-space: pre-wrap;
            word-break: normal;
            overflow-wrap: anywhere;
            font-family: inherit;
            background: #fff;
        }
        .plain-text {
            margin: 0;
            font: inherit;
            white-space: pre-wrap;
            overflow-wrap: inherit;
        }
        &.full-status {
            position: fixed;
            top: 0;
            right: 0;
            bottom: 0;
            left: 0;
            z-index: 3000;
            display: flex;
            flex-direction: column;
            background: #fff;
            .text-toolbar {
                padding: 12px 24px;
            }
            .text-box {
                flex: 1;
                max-height: none;
                padding: 0 24px 16px;
            }
        }
        .agent-text {
            white-space: normal;
            ::v-deep .ai-message-container {
                height: auto;
                max-height: none;
                padding: 0;
                overflow: visible;
            }
            ::v-deep .output-reasoning {
                min-width: 0;
                width: 100%;
                .reasoning-title {
                    position: sticky;
                    top: 0;
                    z-index: 1;
                    box-shadow: 0 0 0 6px #fff;
                    display: flex;
                    align-items: center;
                    gap: 8px;
                    height: 34px;
                    width: 100%;
                    padding: 0 12px;
                    background: #f5f7fc;
                    border: none;
                    border-radius: 6px;
                    color: #465477;
                    font-size: 12px;
                    font-weight: 500;
                    white-space: nowrap;
                    cursor: pointer;
                    &::before {
                        content: '';
                        flex: 0 0 18px;
                        height: 18px;
                        background: url('~@/assets/images/output-spark.svg') center / contain no-repeat;
                    }
                    &:hover {
                        background-color: #edf2fc;
                    }
                    &.active {
                        color: #405bff;
                    }
                    .bk-icon {
                        font-size: 16px;
                    }
                }
                .reasoning-excerpt {
                    padding-left: 14px;
                    border-left: 1px solid #dce3ef;
                    text-overflow: ellipsis;
                    overflow: hidden;
                    font-weight: normal;
                    color: #627592;
                }
                .reasoning-text {
                    padding: 10px 13px 0;
                    .ai-markdown-body {
                        font-size: 13px;
                        line-height: 22px;
                        color: #42526d;
                        overflow-wrap: anywhere;
                    }
                }
            }
            ::v-deep .ai-assistant-message {
                p, li {
                    font-size: 13px;
                    line-height: 22px;
                }
                h1, h2, h3 {
                    font-size: 15px;
                    line-height: 24px;
                    border-bottom: none;
                    padding: 0;
                    margin-bottom: 8px;
                }
                h1 {
                    font-size: 16px;
                }
                li::marker {
                    color: #7797d9;
                }
                ul > li {
                    list-style: disc;
                }
                ol > li {
                    list-style: decimal;
                }
                pre, table {
                    max-width: 100%;
                    overflow-x: auto;
                }
                table {
                    display: block;
                }
            }
        }
    }
</style>
