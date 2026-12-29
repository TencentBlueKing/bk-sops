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
    <div class="param-fill-wrapper">
        <div class="form-area">
            <div :class="['task-info', { 'functor-task-info': entrance === 'function' }]" data-test-id="createTask_form_taskInfo">
                <div class="task-info-title">
                    <span>{{ $t('任务信息') }}</span>
                </div>
                <div class="task-basic-info">
                    <div class="common-form-item">
                        <label class="required">{{ $t('任务名称') }}</label>
                        <div class="common-form-content" v-bkloading="{ isLoading: taskMessageLoading, opacity: 1, zIndex: 100 }">
                            <bk-input
                                v-model="taskName"
                                v-validate="taskNameRule"
                                class="step-form-content-size"
                                data-test-id="createTask_form_taskName"
                                name="taskName"
                                :maxlength="stringLength.TASK_NAME_MAX_LENGTH"
                                :show-word-limit="true">
                            </bk-input>
                            <span v-show="veeErrors.has('taskName')" class="common-error-tip error-msg">{{ veeErrors.first('taskName') }}</span>
                        </div>
                    </div>
                    <div
                        v-if="isTaskTypeShow"
                        data-test-id="createTask_form_processType"
                        class="common-form-item">
                        <label class="required">{{ $t('任务类型') }}</label>
                        <div class="common-form-content">
                            <div class="bk-button-group">
                                <bk-button
                                    :theme="isSelectFunctionalType ? 'default' : 'primary'"
                                    @click="onSwitchTaskType(false)">
                                    {{ $t('常规') }}
                                </bk-button>
                                <bk-button
                                    v-if="viewMode !== 'appmaker' || !isCustomizeType"
                                    :theme="isSelectFunctionalType ? 'primary' : 'default'"
                                    @click="onSwitchTaskType(true)">
                                    {{ $t('task_职能化') }}
                                </bk-button>
                            </div>
                        </div>
                    </div>
                </div>
            </div>
            <div class="param-info" data-test-id="createTask_form_paramInfo">
                <div class="param-info-title">
                    <span>
                        {{ $t('参数信息') }}
                    </span>
                    <bk-button
                        v-if="isHaveLastTimeExecuteParams"
                        :text="true"
                        title="primary"
                        class="reuse-btn"
                        @click="handleUseLastParams">
                        {{ $t('使用上一次参数') }}
                    </bk-button>
                    <span v-if="reuseTaskId" class="reuse-tip">
                        <bk-popover placement="top-start" theme="light" width="350" :ext-cls="'reuse-rule-tip'">
                            <i class="bk-icon icon-question-circle"></i>
                            {{ $t('参数复用说明') }}
                            <div slot="content">
                                <p class="mb10">{{ $t('以下情况参数值无法复用，将使用全局变量的默认值：') }}</p>
                                <p>{{ '1. ' + $t('变量的类型变更') }}</p>
                                <p>{{ '2. ' + $t('变量默认值的字段增减') }}</p>
                                <p>{{ '3. ' + $t('下拉框、表格类型变量的配置变更') }}</p>
                            </div>
                        </bk-popover>
                    </span>
                </div>
                <div>
                    <ParameterInfo
                        ref="ParameterInfo"
                        :referenced-variable="pipelineData.constants"
                        :un-referenced-variable="unreferenced"
                        :task-message-loading="taskMessageLoading"
                        @paramsLoadingChange="paramsLoadingChange">
                    </ParameterInfo>
                </div>
            </div>
        </div>
        <div class="action-wrapper">
            <bk-button
                v-if="!isCustomizeType"
                class="preview-step-button"
                data-test-id="createTask_form_previousStep"
                @click="onGotoSelectNode">
                {{ $t('上一步') }}
            </bk-button>
            <bk-button
                :class="['next-step-button', {
                    'ml40': isCustomizeType,
                    'btn-permission-disable': common ? !hasCommonTplCreateTaskPerm : !hasPermission(nextStepPerm, actions)
                }]"
                theme="primary"
                :loading="isSubmit"
                :disabled="paramsLoading || commonTplCreateTaskPermLoading || nextBtnDisable"
                v-cursor="{ active: common ? !hasCommonTplCreateTaskPerm : !hasPermission(nextStepPerm, actions) }"
                data-test-id="createTask_form_createTask"
                @click="onCreateTask">
                {{ nextStepText }}
            </bk-button>
        </div>
    </div>
</template>
<script>
    import i18n from '@/config/i18n/index.js'
    // moment用于时区使用
    import moment from 'moment-timezone'
    import { mapState, mapActions, mapMutations } from 'vuex'
    import { NAME_REG, STRING_LENGTH } from '@/constants/index.js'
    import tools from '@/utils/tools.js'
    import bus from '@/utils/bus.js'
    import permission from '@/mixins/permission.js'
    import ParameterInfo from '@/pages/task/ParameterInfo.vue'
    import axios from 'axios'

    export default {
        name: 'TaskParamFill',
        components: {
            ParameterInfo
        },
        mixins: [permission],
        props: ['project_id', 'template_id', 'common', 'entrance', 'excludeNode'],
        data () {
            const btnGroup = [
                {
                    id: 'now',
                    text: i18n.t('立即执行')
                }, {
                    id: 'periodic',
                    text: i18n.t('周期任务')
                }, {
                    id: 'clocked',
                    text: i18n.t('计划任务')
                }
            ]
            return {
                bkMessageInstance: null,
                isSubmit: false,
                isSelectFunctionalType: false,
                taskName: '',
                appmakerTaskName: '',
                pipelineData: {},
                unreferenced: {},
                stringLength: STRING_LENGTH,
                taskNameRule: {
                    required: true,
                    max: STRING_LENGTH.TASK_NAME_MAX_LENGTH,
                    regex: NAME_REG
                },
                btnGroup,
                periodicCronImg: require('@/assets/images/' + i18n.t('task-zh') + '.png'),
                lastTaskName: '',
                node: {},
                templateData: {},
                taskParamEditLoading: true,
                taskMessageLoading: true,
                hasCommonTplCreateTaskPerm: false,
                commonTplCreateTaskPermLoading: false,
                paramsLoading: false,
                nextBtnDisable: false,
                disabledButton: true,
                isHaveLastTimeExecuteParams: false,
                tplActions: [],
                pickerOptions: {
                    disabledDate (date) {
                        return date.getTime() + 86400000 < Date.now()
                    }
                },
                notifyType: [[]],
                receiverGroup: [],
                remoteData: {} // 文本值下拉框变量远程数据源
            }
        },
        computed: {
            ...mapState({
                'hideHeader': state => state.hideHeader,
                'locations': state => state.template.location,
                'templateName': state => state.template.name,
                'viewMode': state => state.view_mode,
                'app_id': state => state.app_id,
                'msgInstance': state => state.msgInstance,
                'permissionMeta': state => state.permissionMeta,
                'bizId': state => state.project.bizId
            }),
            ...mapState('project', {
                'timeZone': state => state.timezone,
                'projectName': state => state.projectName
            }),
            ...mapState('appmaker', {
                'appmakerDetail': state => state.appmakerDetail
            }),
            isCommonProcess () {
                return Number(this.$route.query.common) === 1
            },
            isTaskTypeShow () {
                return this.entrance !== 'function'
            },
            isPeriodicSelectShow () {
                return this.entrance.indexOf('periodicTask') > -1
            },
            nextStepPerm () {
                if (this.viewMode === 'appmaker') {
                    return ['mini_app_create_task']
                } else {
                    return this.common ? ['common_flow_create_task'] : ['flow_create_task']
                }
            },
            actions () {
                return this.viewMode === 'appmaker' ? this.appmakerDetail.auth_actions : this.tplActions
            },
            // 不显示【执行计划】的情况
            isExecuteSchemeHide () {
                return this.common || this.viewMode === 'appmaker' || (['periodicTask', 'clockedTask', 'taskflow', 'function'].indexOf(this.entrance) > -1)
            },
            isCustomizeType () {
                return this.$route.query.type === 'customize'
            },
            reuseTaskId () {
                return this.$route.query.task_id
            },
            nextStepText () {
                return (this.isSelectFunctionalType || this.entrance === 'function')
                    ? this.$t('提交职能化')
                    : this.$t('去执行')
            }
        },
        created () {
            if (this.common) {
                this.queryCommonTplCreateTaskPerm()
            }
            bus.$on('tagRemoteLoaded', (code, data) => {
                this.remoteData[code] = data
            })
            this.loadData()
        },
        methods: {
            ...mapActions([
                'queryUserPermission'
            ]),
            ...mapActions('template/', [
                'loadTemplateData'
            ]),
            ...mapActions('appmaker/', [
                'loadAppmakerDetail'
            ]),
            ...mapActions('task/', [
                'getSchemeDetail',
                'loadPreviewNodeData',
                'createTask',
                'getLastExecutionConstants'
            ]),
            ...mapMutations([
                'setMsgInstance'
            ]),
            ...mapMutations('template/', [
                'setTemplateData'
            ]),
            async queryCommonTplCreateTaskPerm () {
                try {
                    this.commonTplCreateTaskPermLoading = true
                    const bkSops = this.permissionMeta.system.find(item => item.id === 'bk_sops')
                    const data = {
                        action: this.nextStepPerm[0],
                        resources: [
                            {
                                system: bkSops.id,
                                type: 'project',
                                id: this.project_id,
                                attributes: {}
                            },
                            {
                                system: bkSops.id,
                                type: 'common_flow',
                                id: this.template_id,
                                attributes: {}
                            }
                        ]
                    }
                    const res = await this.queryUserPermission(data)
                    this.hasCommonTplCreateTaskPerm = res.data.is_allow
                } catch (e) {
                    console.log(e)
                } finally {
                    this.commonTplCreateTaskPermLoading = false
                }
            },
            async loadData () {
                this.taskMessageLoading = true
                try {
                    const data = {
                        templateId: this.template_id,
                        common: this.common
                    }
                    const templateSource = this.common ? 'common' : 'business'
                    const templateData = await this.loadTemplateData(data)
                    if ('result' in templateData && !templateData.result) {
                        this.nextBtnDisable = true
                        return
                    }

                    this.tplActions = templateData.auth_actions
                    this.isSelectFunctionalType = templateData.default_flow_type === 'common_func'
                    this.setTemplateData(templateData)

                    let schemeId = ''
                    const excludeNodeIdList = []
                    if (this.viewMode === 'appmaker') {
                        await this.loadAppmakerDetail(this.app_id).then(res => {
                            schemeId = res.template_scheme_id
                            this.appmakerTaskName = res.name
                        })
                        if (schemeId) {
                            const schemeDetail = await this.getSchemeDetail({ id: schemeId, isCommon: this.isCommonProcess })
                            const allNodeId = JSON.parse(schemeDetail.data)
                            this.locations.filter(item => {
                                if (allNodeId.indexOf(item.id) === -1 && item.optional) {
                                    excludeNodeIdList.push(item.id)
                                }
                            })
                        }
                    }
                    const excludeTaskNodesId = this.excludeNode.length ? this.excludeNode : excludeNodeIdList
                    const params = {
                        templateId: this.template_id,
                        excludeTaskNodesId,
                        common: this.common,
                        project_id: this.project_id,
                        template_source: templateSource,
                        version: templateData.version
                    }
                    const previewData = await this.loadPreviewNodeData(params)
                    this.isHaveLastTimeExecuteParams = !!previewData.data.last_execution_id
                    if ('result' in previewData && !previewData.result) {
                        this.nextBtnDisable = true
                        return
                    }
                    this.pipelineData = previewData.data.pipeline_tree
                    this.pipelineData.template_version = templateData.version
                    this.unreferenced = previewData.data.constants_not_referred
                    this.taskName = this.getDefaultTaskName()
                } catch (e) {
                    if (e.status === 404) {
                        this.$router.push({ name: 'notFoundPage' })
                    }
                    console.log(e)
                } finally {
                    this.taskMessageLoading = false
                }
            },
            getDefaultTaskName () {
                const nowTime = moment.tz(this.timeZone).format('YYYYMMDDHHmmss')
                if (this.viewMode === 'appmaker') {
                    return this.appmakerTaskName + '_' + nowTime
                }
                return this.templateName + '_' + nowTime
            },
            onSwitchTaskType (isFunctional) {
                this.isSelectFunctionalType = isFunctional
                this.$emit('toggleFunctionalStep', isFunctional)
            },
            onGotoSelectNode () {
                const url = {
                    name: 'taskCreate',
                    params: { project_id: this.project_id, step: 'selectnode' },
                    query: {
                        'template_id': this.template_id,
                        common: this.common || undefined,
                        entrance: this.entrance || undefined,
                        task_id: this.reuseTaskId || undefined
                    }
                }
                if (this.entrance !== 'function') {
                    this.$emit('setFunctionalStep', false)
                } else {
                    url.name = 'functionTemplateStep'
                }
                if (this.viewMode === 'appmaker') {
                    url.name = 'appmakerTaskCreate'
                    url.params.app_id = this.app_id
                }
                if (this.isCustomizeType) {
                    url.query.type = 'customize'
                }
                this.$router.push(url)
            },
            async onCreateTask () {
                let hasNextPermission = false
                if (this.common) {
                    if (this.commonTplCreateTaskPermLoading) {
                        return
                    }
                    hasNextPermission = this.hasCommonTplCreateTaskPerm
                } else {
                    hasNextPermission = this.hasPermission(this.nextStepPerm, this.actions)
                }
                if (!hasNextPermission) {
                    let resourceData = {}
                    if (this.viewMode === 'appmaker') {
                        resourceData = {
                            mini_app: [{
                                id: this.app_id,
                                name: this.appmakerDetail.name
                            }],
                            project: [{
                                id: this.project_id,
                                name: this.projectName
                            }]
                        }
                    } else {
                        if (this.common) {
                            resourceData = {
                                common_flow: [{
                                    id: this.template_id,
                                    name: this.templateName
                                }],
                                project: [{
                                    id: this.project_id,
                                    name: this.projectName
                                }]
                            }
                        } else {
                            resourceData = {
                                flow: [{
                                    id: this.template_id,
                                    name: this.templateName
                                }],
                                project: [{
                                    id: this.project_id,
                                    name: this.projectName
                                }]
                            }
                        }
                    }
                    this.applyForPermission(this.nextStepPerm, this.actions, resourceData)
                    return
                }

                if (this.isSubmit) {
                    return false
                }
                this.isSubmit = true
                try {
                    // 页面中是否有 TaskParamEdit 组件
                    const paramEditComp = this.$refs.ParameterInfo.getTaskParamEdit()
                    const result = await this.$validator.validateAll()
                    let formValid = true
                    const pipelineData = tools.deepClone(this.pipelineData)
                    // 取最新参数
                    if (paramEditComp) {
                        const formData = await paramEditComp.getVariableData()
                        pipelineData.constants = formData
                        formValid = paramEditComp.validate()
                    }
                    // 远程数据源模式下，在text_value_select变量的meta.value下添加remoteData
                    if (Object.keys(this.remoteData).length) {
                        Object.values(pipelineData.constants).forEach(item => {
                            if (item.custom_type === 'text_value_select' && this.remoteData[item.key]) {
                                const metaValue = item.meta.value
                                metaValue.remote_data = this.remoteData[item.key]
                            }
                        })
                    }

                    if (!result) {
                        const $basicInfo = document.querySelector('.task-basic-info')
                        $basicInfo.scrollIntoView()
                        this.isSubmit = false
                        return
                    }

                    if (!formValid) {
                        const $renderform = document.querySelector('.render-form')
                        const $tipsEl = Array.from($renderform.querySelectorAll('.common-error-tip'))
                        let $tipInView = null
                        $tipsEl.some(item => {
                            console.log(item.style.display)
                            if (item.style.display !== 'none') {
                                $tipInView = item
                                return true
                            }
                        })
                        if ($tipInView) {
                            $tipInView.scrollIntoView()
                        }
                        this.isSubmit = false
                        return
                    }

                    let flowType
                    if ((this.$route.name === 'functionTemplateStep' && this.entrance === 'function')
                        || this.isSelectFunctionalType) {
                        // 职能化任务
                        flowType = 'common_func'
                    } else {
                        // 普通任务
                        flowType = 'common'
                    }
                    const data = {
                        'name': this.taskName,
                        'description': '',
                        'templateId': this.template_id,
                        'execData': JSON.stringify(pipelineData),
                        'flowType': flowType,
                        'common': this.common
                    }
                    const taskData = await this.createTask(data)
                    if (this.isSelectFunctionalType) {
                        const h = this.$createElement
                        const self = this
                        const functionClaimMsg = this.$bkMessage({
                            extCls: 'func-claim-message',
                            message: h('div', {
                                style: { display: 'flex' }
                            }, [
                                h('span', {
                                    style: {
                                        overflow: 'hidden',
                                        whiteSpace: 'nowrap',
                                        textOverflow: 'ellipsis'
                                    }
                                }, [
                                    this.$t('任务提交成功，请'),
                                    h('span', {
                                        style: {
                                            flexShrink: 0,
                                            margin: '0 5px',
                                            color: '#3a84ff',
                                            cursor: 'pointer'
                                        },
                                        on: {
                                            click: function () {
                                                self.cloneClaimLink(taskData.id)
                                            }
                                        }
                                    }, this.$t('tips_复制链接')),
                                    this.$t('通知职能化成员')
                                ])
                            ]),
                            theme: 'success',
                            delay: 0
                        })
                        this.setMsgInstance(functionClaimMsg)
                    }
                    let url = {}
                    if (this.viewMode === 'appmaker') {
                        const { template_id } = this.$route.query
                        if (this.isSelectFunctionalType) { // 轻应用创建职能化任务
                            url = {
                                name: 'appmakerTaskHome',
                                params: { app_id: this.app_id, project_id: this.project_id },
                                query: { template_id }
                            }
                        } else {
                            url = {
                                name: 'appmakerTaskExecute',
                                params: { app_id: this.app_id, project_id: this.project_id },
                                query: { instance_id: taskData.id, template_id }
                            }
                        }
                        if (this.isCustomizeType) {
                            url.params.is_now = true
                        }
                    } else if (this.$route.name === 'functionTemplateStep' && this.entrance === 'function') { // 职能化创建任务
                        url = {
                            name: 'functionTaskExecute',
                            params: { project_id: this.project_id },
                            query: { instance_id: taskData.id, common: this.common }
                        }
                    } else {
                        url = {
                            name: 'taskExecute',
                            params: { project_id: this.project_id },
                            query: { instance_id: taskData.id, common: this.common, from: 'create' } // 公共流程创建职能化任务
                        }
                    }
                    // 如果被嵌入了，则向父页面发送事件
                    if (this.hideHeader) {
                        window.parent.postMessage({
                            eventName: 'createTaskEvent',
                            data: {
                                cc_id: this.bizId,
                                project_id: this.project_id,
                                task_id: taskData.id,
                                task_name: taskData.name
                            }
                        }, '*')
                    }
                    this.$router.push(url).then(() => {
                        this.isSubmit = false
                    }).catch(err => {
                        console.log(err)
                        this.isSubmit = false
                    })
                } catch (e) {
                    console.log(e)
                    this.isSubmit = false
                }
            },
            cloneClaimLink (instanceId) {
                this.msgInstance.close()
                this.setMsgInstance(null)
                const { href } = this.$router.resolve({
                    name: 'functionTaskExecute',
                    params: { project: this.project_id },
                    query: { instance_id: instanceId }
                })
                const url = window.location.origin + href
                this.copyText = url
                document.addEventListener('copy', this.copyHandler)
                document.execCommand('copy')
                document.removeEventListener('copy', this.copyHandler)
                this.copyText = ''
            },
            copyHandler (e) {
                e.preventDefault()
                e.clipboardData.setData('text/html', this.copyText)
                e.clipboardData.setData('text/plain', this.copyText)
                this.$bkMessage({
                    message: i18n.t('已复制'),
                    theme: 'success'
                })
            },
            paramsLoadingChange (val) {
                this.paramsLoading = val
            },
            /**
             * 使用上一次参数
             */
            async handleUseLastParams () {
                await this.$bkInfo({
                    title: this.$t('确认使用上一次参数？'),
                    subTitle: this.$t('将会使用该流程上一次执行的参数值填充表单'),
                    confirmFn: async () => {
                        this.taskMessageLoading = true
                        try {
                            const template_source = this.common ? 'common' : 'project'
                            const response = await this.getLastExecutionConstants({
                                project_id: this.project_id,
                                template_id: this.template_id,
                                template_source
                            })
                            if (response.result) {
                                const lastConstants = response.data.constants
                                for (const key of Object.keys(this.pipelineData.constants)) {
                                    const lastConstant = lastConstants[key]
                                    if (lastConstant) {
                                        const currentConstant = this.pipelineData.constants[key]
                                        if (lastConstant.custom_type === currentConstant.custom_type) {
                                            if (['text_value_select', 'select'].includes(lastConstant.custom_type)) { // 下拉框不限制value结构是否匹配
                                                let items = []
                                                try {
                                                    if (currentConstant.value.datasource === '0') {
                                                        items = JSON.parse(currentConstant.value.items_text) || []
                                                    } else {
                                                        const proxyUrl = window.SITE_URL + 'pipeline/variable_select_source_data_proxy/?url=' + encodeURIComponent(currentConstant.value.items_text)
                                                        const resp = await axios.get(proxyUrl)
                                                        items = resp.data || []
                                                    }
                                                } catch (e) {
                                                    console.warn(e)
                                                    items = []
                                                }
                                                if (items.length > 0) {
                                                    const isMultiSelect = currentConstant.value.type === '1'
                                                    const lastVal = lastConstant.value
                                                    // 判断上一次的值是否在当前选项列表中
                                                    const isInOptions = isMultiSelect && Array.isArray(lastVal)
                                                        ? lastVal.every(v => items.some(item => item.value === v))
                                                        : items.some(item => item.value === lastVal)
                                                    if (isInOptions) {
                                                        // select 组件的 default 字段要求：单选为字符串，多选为逗号分隔字符串
                                                        this.pipelineData.constants[key].value.default = isMultiSelect && Array.isArray(lastVal)
                                                            ? lastVal.join(',')
                                                            : lastVal
                                                    }
                                                }
                                            } else {
                                                if (Object.prototype.toString.call(currentConstant.value) === '[object Object]') {
                                                    // 对象类型：检查当前值的所有 key 是否都存在于上一次执行的值中
                                                    const match = Object.keys(currentConstant.value).every(k => k in lastConstant.value)
                                                    if (match) {
                                                        // 结构匹配，可以安全替换
                                                        this.pipelineData.constants[key].value = lastConstant.value
                                                    }
                                                } else {
                                                    this.pipelineData.constants[key].value = lastConstant.value
                                                }
                                            }
                                        }
                                    }
                                }
                                this.$bkMessage({
                                    message: this.$t('参数加载成功'),
                                    theme: 'success'
                                })
                            }
                        } catch (error) {
                            console.error(error)
                        } finally {
                            this.taskMessageLoading = false
                        }
                    }
                })
            }
        }
    }

</script>
<style lang="scss" scoped>
@import "@/scss/config.scss";
@import "@/scss/mixins/scrollbar.scss";

.param-fill-wrapper {
    position: relative;
    flex: 1;
    display: flex;
    flex-direction: column;
    overflow: hidden;
    background: #fff;
}
.form-area {
    padding-top: 20px;
    height: calc(100% - 72px);
    overflow: auto;
    @include scrollbar;
}
.task-info,
.param-info {
    margin: 0 40px 20px 40px;
    .task-info-title,
    .param-info-title {
        font-size: 14px;
        line-height: 32px;
        font-weight: 600;
        color: #313238;
        border-bottom: 1px solid #cacedb;
        margin-bottom: 16px;
        .reuse-btn{
            font-size: 12px;
            font-weight: normal;
            margin-left: 10px;
            cursor: pointer;
            line-height: 32px;
            height: 32px;
        }
        .reuse-tip {
            color: #3a84ff;
            font-size: 12px;
            font-weight: normal;
            margin-left: 25px;
            cursor: default;
            .bk-tooltip {
                line-height: 1;
            }
            .icon-question-circle {
                font-size: 14px;
            }
        }
    }
    .common-form-item {
        label {
            color: #313238;
            font-weight: normal;
        }
    }
}
.param-info {
    margin: 0 20px 50px 20px;
}
.param-info-title {
    margin: 0 20px 0 20px;
}
.functor-task-info {
    padding-bottom: 0px;
}
.common-section-title {
    margin-bottom: 24px;
}
.bk-button-group {
    .bk-button {
        width: 167px;
        margin: 0px;
    }
    .bk-button.bk-primary {
        position: relative;
        z-index: 4;
        color: #3a84ff;
        background-color: #c7dcff;
        border-radius: 2px;
        border: 1px solid #3a84ff;
    }
    .bk-button:not(:first-child) {
        margin-left: -1px;
    }
}
.periodic-img-tooltip {
    position: absolute;
    right: 20px;
    top: 0;
    color: #c4c6cc;
    font-size: 14px;
    z-index: 4;
    &:hover {
        color: #f4aa1a;
    }
    ::v-deep .bk-tooltip-arrow {
        display: none;
    }
}
.startnow-form-content,
.periodic-form-content {
    margin-top: 10px;
}
.radio-input {
    margin-right: 30px;
}
.step-form-content-size {
    max-width: 500px;
}
::v-deep .bk-tooltip-inner {
    max-width: 600px;
    border: 1px solid #c4c6cc;
    background-color: #000;
}
.step-form-content {
    ::v-deep .bk-tooltip-arrow {
        position: absolute;
        bottom: 6px;
    }
    img {
        position: relative;
        bottom: -4px;
        left: 13px;
        background-color: $whiteDefault;
        border: 1px solid #dddddd;
    }
}
::v-deep .notify-type-wrapper {
    .bk-form-item:first-child {
        .bk-label {
            width: 70px !important;
            margin-left: 30px;
        }
    }
    .bk-form-content {
        margin-left: 120px !important;
    }
    .bk-label {
        padding: 0;
        margin-right: 20px;
        color: #313238;
    }
    .bk-checkbox-group {
        display: block;
        .bk-form-checkbox {
            margin-top: 7px;
        }
    }
}
.action-wrapper {
    height: 72px;
    line-height: 72px;
    border-top: 1px solid #cacedb;
    background-color: #ffffff;
    box-shadow: 0 -3px 4px 0 rgba(64,112,203,0.06);
    .preview-step-button {
        padding: 0px;
        margin-left: 40px;
        width: 90px;
        height: 32px;
        line-height: 32px;
        color: #313238;
    }
    .next-step-button {
        width: 140px;
    }
}
</style>
<style lang="scss">
    .func-claim-message {
        .bk-message-content {
            max-width: 590px;
        }
    }
</style>
