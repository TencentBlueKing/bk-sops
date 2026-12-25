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
    <button
        type="button"
        class="preview-guide"
        @click="scrollToOutput">
        <img src="@/assets/images/output-spark.svg" alt="">
        <span>{{ $t('生成中') }}</span>
        <span class="excerpt">{{ excerpt }}</span>
        <span>{{ $t('查看输出') }}</span>
        <i class="bk-icon" :class="guide.above ? 'icon-arrows-up' : 'icon-arrows-down'" aria-hidden="true"></i>
    </button>
</template>

<script>
    import { latestOutputLine } from '@/utils/outputStream.js'

    export default {
        name: 'OutputPreviewGuide',
        props: {
            guide: {
                type: Object,
                required: true
            }
        },
        computed: {
            excerpt () {
                return latestOutputLine(this.guide.getExcerpt())
            }
        },
        methods: {
            scrollToOutput () {
                this.guide.target.scrollIntoView({ block: 'start', behavior: 'smooth' })
            }
        }
    }
</script>

<style lang="scss" scoped>
    .preview-guide {
        display: flex;
        flex-shrink: 0;
        align-items: center;
        gap: 8px;
        margin: 10px 16px 0;
        padding: 0 12px;
        height: 40px;
        border: none;
        border-radius: 6px;
        background: #f4f7fe;
        color: #3567f5;
        font: inherit;
        font-size: 13px;
        font-weight: 600;
        white-space: nowrap;
        cursor: pointer;
        &:hover {
            background: #eaf1ff;
        }
        .excerpt {
            flex: 1;
            min-width: 0;
            margin: 0 4px;
            padding-left: 14px;
            border-left: 1px solid #cdd9ef;
            color: #42526d;
            font-size: 12px;
            font-weight: normal;
            line-height: 16px;
            text-align: left;
            overflow: hidden;
            text-overflow: ellipsis;
        }
        .bk-icon {
            font-size: 16px;
        }
    }
</style>
