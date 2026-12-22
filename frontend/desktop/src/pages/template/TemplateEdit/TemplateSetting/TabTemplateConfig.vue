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
    <bk-sideslider
        :title="$t('基础信息')"
        :is-show="true"
        :width="800"
        :quick-close="true"
        :before-close="beforeClose">
        <div class="config-wrapper" slot="content">
            <bk-form
                ref="configForm"
                class="form-area"
                :model="formData"
                :label-width="120"
                :rules="rules">
                <section class="form-section">
                    <h4>{{ $t('基础') }}</h4>
                    <bk-form-item :property="'name'" :label="$t('流程名称')" :required="true" data-test-id="tabTemplateConfig_form_name">
                        <bk-input
                            :readonly="isViewMode"
                            ref="nameInput"
                            v-model.trim="formData.name"
                            :placeholder="$t('请输入流程模板名称')"
                            :maxlength="stringLength.TEMPLATE_NAME_MAX_LENGTH"
                            :show-word-limit="true">
                        </bk-input>
                    </bk-form-item>
                    <bk-form-item v-if="!common" :label="$t('标签')" data-test-id="tabTemplateConfig_form_label">
                        <bk-select
                            :key="templateLabels.length"
                            v-model="formData.labels"
                            ext-popover-cls="label-select-popover"
                            :display-tag="true"
                            :multiple="true"
                            searchable
                            :popover-options="{
                                onHide: () => !labelDialogShow
                            }"
                            :disabled="isViewMode"
                            @toggle="onSelectLabel">
                            <div class="label-select-content" v-bkloading="{ isLoading: templateLabelLoading }">
                                <bk-option
                                    v-for="(item, index) in templateLabels"
                                    :key="index"
                                    :id="item.id"
                                    :name="item.name">
                                    <div class="label-select-option">
                                        <span
                                            class="label-select-color"
                                            :style="{ background: item.color }">
                                        </span>
                                        <span>{{item.name}}</span>
                                        <i class="bk-option-icon bk-icon icon-check-1"></i>
                                    </div>
                                </bk-option>
                            </div>
                            <div slot="extension" class="label-select-extension">
                                <div
                                    class="add-label"
                                    data-test-id="tabTemplateConfig_form_editLabel"
                                    v-cursor="{ active: !hasPermission(['project_edit'], authActions) }"
                                    @click="onEditLabel">
                                    <i class="bk-icon icon-plus-circle"></i>
                                    <span>{{ $t('新建标签') }}</span>
                                </div>
                                <div
                                    class="label-manage"
                                    data-test-id="tabTemplateConfig_form_LabelManage"
                                    v-cursor="{ active: !hasPermission(['project_view'], authActions) }"
                                    @click="onManageLabel">
                                    <i class="common-icon-label"></i>
                                    <span>{{ $t('标签管理') }}</span>
                                </div>
                                <div
                                    class="refresh-label"
                                    data-test-id="process_list__refreshLabel"
                                    @click="$emit('updateTemplateLabelList')">
                                    <i class="bk-icon icon-right-turn-line"></i>
                                </div>
                            </div>
                        </bk-select>
                    </bk-form-item>
                    <bk-form-item property="category" :label="$t('分类')" data-test-id="tabTemplateConfig_form_category">
                        <bk-select
                            v-model="formData.category"
                            class="category-select"
                            :clearable="false"
                            :disabled="isViewMode"
                            @toggle="onSelectCategory">
                            <bk-option
                                v-for="(item, index) in taskCategories"
                                :key="index"
                                :id="item.id"
                                :data-test-id="`tabTemplateConfig_form_category${item.id}`"
                                :name="item.name">
                            </bk-option>
                        </bk-select>
                        <i
                            v-if="!common"
                            class="common-icon-info category-tips"
                            v-bk-tooltips="{
                                content: $t('模板分类即将下线，建议使用标签'),
                                placement: 'bottom',
                                theme: 'light',
                                showOnInit: true
                            }">
                        </i>
                    </bk-form-item>
                    <bk-form-item v-if="common && isMultiTenantMode && isSystemTenant"
                        :label="$t('租户模式')"
                        data-test-id="tabTemplateConfig_form_tenantMode">
                        <bk-radio-group class="tenant-mode-radio" v-model="formData.tenant_mode">
                            <bk-radio-button
                                value="single"
                                :disabled="isViewMode || !!formData.template_id">
                                {{ $t('单租户') }}
                            </bk-radio-button>
                            <bk-radio-button
                                value="global"
                                :disabled="isViewMode || !!formData.template_id">
                                {{ $t('全租户') }}
                            </bk-radio-button>
                        </bk-radio-group>
                        <span class="tenant-mode-tip">{{ $t('全租户流程对所有租户可见（读共享），仅 system 租户可编辑/删除') }}</span>
                    </bk-form-item>
                    <bk-form-item v-if="common && formData.tenant_mode !== 'global'"
                        property="project_scope"
                        :label="$t('可见范围')"
                        :required="true"
                        ext-cls="project-scope-item"
                        data-test-id="tabTemplateConfig_form_projectScope">
                        <bk-checkbox
                            v-model="isOutermostBaseInfoAllProjectScope"
                            :disabled="isViewMode"
                            @change="handleBaseInfoSelectAllProjectScope">
                            {{ $t('全选') }}
                        </bk-checkbox>
                        <ProjectScopeSelect
                            :value="baseInfoProjectScopeList"
                            :project-scope-list="formData.project_scope"
                            :disabled="isOutermostBaseInfoAllProjectScope || isViewMode"
                            :readonly="isViewMode"
                            :show-copy-paste="!isOutermostBaseInfoAllProjectScope"
                            :is-view-mode="isViewMode"
                            :scope-data="currentScopeData"
                            @change="handleBaseInfoProjectVisibleChange"
                            @paste="onPasteSuccess" />
                    </bk-form-item>
                </section>
                <section class="form-section">
                    <h4>
                        <span>{{ $t('通知') }}</span>
                        <span class="tip-desc">{{ $t('选择通知方式后，将默认通知到任务执行人；可选择同时通知其他分组人员') }}</span>
                    </h4>
                    <NotifyTypeConfig
                        ref="notifyTypeConfig"
                        :label-width="120"
                        :notify-type="formData.notifyType"
                        :notify-type-list="notifyTypeList"
                        :notify-type-extra-info="formData.notifyTypeExtraInfo"
                        :receiver-group="formData.receiverGroup"
                        :project_id="projectId"
                        :common="common"
                        :is-view-mode="isViewMode"
                        @change="onSelectNotifyConfig">
                    </NotifyTypeConfig>
                </section>
                <section class="form-section" v-if="enableAiNotification">
                    <h4>
                        <span>{{ $t('AI分析通知') }}</span>
                    </h4>
                    <AiAnalysisNotifyConfig
                        ref="aiAnalysisNotifyConfig"
                        :label-width="120"
                        :ai-analysis-notify-type="formData.aiAnalysisNotifyType"
                        :ai-analysis-notify-group="formData.aiAnalysisNotifyGroup"
                        :notify-type-list="notifyTypeList"
                        :is-view-mode="isViewMode"
                        @change="onSelectAiAnalysisConfig">
                    </AiAnalysisNotifyConfig>
                </section>
                <section class="form-section">
                    <h4>
                        <span>{{ $t('执行配置') }}</span>
                        <span class="tip-desc">{{ $t('流程执行的通用配置') }}</span>
                    </h4>
                    <bk-form-item v-if="!common" :label="$t('执行代理人')" data-test-id="tabTemplateConfig_form_executorProxy">
                        <member-select
                            :disabled="isViewMode"
                            :placeholder="proxyPlaceholder"
                            :value="formData.executorProxy"
                            @change="onSelectedExecutorProxy">
                        </member-select>
                        <p v-if="isProxyValidateError" class="form-error-tip">{{ $t('代理人仅可设置为本人') }}</p>
                        <div class="executor-proxy-desc">
                            {{ $t('推荐留空使用') }}
                            <span
                                :class="{ 'project-management': authActions && authActions.length, 'disabled': isViewMode }"
                                @click="jumpProjectManagement">
                                {{ $t('项目执行代理人设置') }}
                            </span>
                            {{ $t('以便统一管理，也可单独配置流程执行代理人覆盖项目的设置') }}
                        </div>
                    </bk-form-item>
                </section>
                <section class="form-section" v-if="!common">
                    <h4>
                        <span>{{ $t('HTTP回调') }}</span>
                        <span class="tip-desc">{{ $t('支持在流程结束（成功或失败）后，把任务输出的内容和执行结果作为参数调用回调接口') }}</span>
                    </h4>
                    <HttpCallback
                        ref="httpCallback"
                        :webhook-data="formData.webhookConfigs"
                        :is-task-setting="false"
                        :is-view-mode="isViewMode"
                        :enable-webhook="enable_webhook"
                        @change="onHttpCallbackChange">
                    </HttpCallback>
                </section>
                <section class="form-section">
                    <h4>{{ $t('其他') }}</h4>
                    <!-- <bk-form-item v-if="!common" :label="$t('执行代理人')" data-test-id="tabTemplateConfig_form_executorProxy">
                        <member-select
                            :multiple="false"
                            :disabled="isViewMode"
                            :placeholder="proxyPlaceholder"
                            :value="formData.executorProxy"
                            @change="onSelectedExecutorProxy">
                        </member-select>
                        <p v-if="isProxyValidateError" class="form-error-tip">{{ $t('代理人仅可设置为本人') }}</p>
                        <div class="executor-proxy-desc">
                            {{ $t('推荐留空使用') }}
                            <span
                                :class="{ 'project-management': authActions && authActions.length, 'disabled': isViewMode }"
                                @click="jumpProjectManagement">
                                {{ $t('项目执行代理人设置') }}
                            </span>
                            {{ $t('以便统一管理，也可单独配置流程执行代理人覆盖项目的设置') }}
                        </div>
                    </bk-form-item> -->
                    <bk-form-item property="notifyType" :label="$t('备注')" data-test-id="tabTemplateConfig_form_notifyType">
                        <bk-input type="textarea" :readonly="isViewMode" v-model.trim="formData.description" :rows="5" :placeholder="$t('请输入流程模板备注信息')"></bk-input>
                    </bk-form-item>
                    <bk-form-item property="defaultFlowType" :label="$t('任务类型偏好')" data-test-id="tabTemplateConfig_form_defaultFlowType">
                        <bk-select v-model="formData.defaultFlowType" :clearable="false" :disabled="isViewMode">
                            <bk-option id="common" :name="$t('常规')"></bk-option>
                            <bk-option id="common_func" :name="$t('task_职能化')"></bk-option>
                        </bk-select>
                    </bk-form-item>
                </section>
            </bk-form>
            <div class="btn-wrap">
                <bk-button v-if="!isViewMode" class="save-btn" theme="primary" data-test-id="tabTemplateConfig_form_saveBtn" @click="onSaveConfig">{{ $t('确定') }}</bk-button>
                <bk-button theme="default" data-test-id="tabTemplateConfig_form_cancelBtn" @click="closeTab">{{ isViewMode ? $t('关闭') : $t('取消') }}</bk-button>
            </div>
            <bk-dialog
                width="600"
                ext-cls="common-dialog label-dialog"
                header-position="left"
                render-directive="if"
                :mask-close="false"
                :auto-close="false"
                :title="$t('新建标签')"
                :loading="labelLoading"
                :value="labelDialogShow"
                :cancel-text="$t('取消')"
                @confirm="editLabelConfirm"
                @cancel="labelDialogShow = false">
                <bk-form ref="labelForm" :model="labelDetail" :rules="labelRules">
                    <bk-form-item property="name" :label="$t('标签名称')" :required="true">
                        <bk-input v-model="labelDetail.name"></bk-input>
                    </bk-form-item>
                    <bk-form-item property="color" :label="$t('标签颜色')" :required="true">
                        <bk-dropdown-menu
                            ref="dropdown"
                            trigger="click"
                            class="color-dropdown"
                            @show="colorDropdownShow = true"
                            @hide="colorDropdownShow = false">
                            <div class="dropdown-trigger-btn" slot="dropdown-trigger">
                                <span class="color-block" :style="{ background: labelDetail.color }"></span>
                                <i :class="['bk-icon icon-angle-down',{ 'icon-flip': colorDropdownShow }]"></i>
                            </div>
                            <div class="color-list" slot="dropdown-content">
                                <div class="tip">{{ $t('选择颜色') }}</div>
                                <div>
                                    <span
                                        v-for="color in colorList"
                                        :key="color"
                                        class="color-item color-block"
                                        :style="{ background: color }"
                                        @click="labelDetail.color = color">
                                    </span>
                                </div>
                            </div>
                        </bk-dropdown-menu>
                    </bk-form-item>
                    <bk-form-item :label="$t('标签描述')">
                        <bk-input type="textarea" v-model="labelDetail.description"></bk-input>
                    </bk-form-item>
                </bk-form>
            </bk-dialog>
        </div>
    </bk-sideslider>
</template>

<script>
    import { mapState, mapMutations, mapActions } from 'vuex'
    import MemberSelect from '@/components/common/Individualization/MemberSelect.vue'
    import ProjectScopeSelect from '@/components/common/modal/ProjectScopeSelect.vue'
    import tools from '@/utils/tools.js'
    import { NAME_REG, STRING_LENGTH, TASK_CATEGORIES, LABEL_COLOR_LIST } from '@/constants/index.js'
    import i18n from '@/config/i18n/index.js'
    import NotifyTypeConfig from './NotifyTypeConfig.vue'
    import AiAnalysisNotifyConfig from './AiAnalysisNotifyConfig.vue'
    import HttpCallback from './HttpCallback.vue'
    import permission from '@/mixins/permission.js'

    export default {
        name: 'TabTemplateConfig',
        components: {
            MemberSelect,
            ProjectScopeSelect,
            NotifyTypeConfig,
            AiAnalysisNotifyConfig,
            HttpCallback
        },
        mixins: [permission],
        props: {
            projectInfoLoading: Boolean,
            templateLabelLoading: Boolean,
            templateLabels: Array,
            isShow: Boolean,
            common: [String, Number],
            isViewMode: Boolean
        },
        data () {
            const {
                name, category, notify_type, notify_receivers, description,
                executor_proxy, template_labels, default_flow_type, project_scope, template_id,
                webhook_configs, enable_webhook, ai_analysis_notify_group, ai_analysis_notify_type,
                tenant_mode
            } = this.$store.state.template
            const { extra_info: extraInfo = {} } = notify_receivers
            // 将数组转换为字符串用于表单显示
            const processedAiAnalysisNotifyGroup = tools.convertArrayToString(ai_analysis_notify_group, 'mentioned_member_list')

            return {
                formData: {
                    name,
                    category,
                    description,
                    executorProxy: executor_proxy,
                    receiverGroup: notify_receivers.receiver_group.slice(0),
                    notifyType: [notify_type.success.slice(0), notify_type.fail.slice(0)],
                    notifyTypeExtraInfo: { ...extraInfo },
                    labels: template_labels,
                    defaultFlowType: default_flow_type,
                    project_scope: project_scope,
                    tenant_mode: tenant_mode || 'single',
                    template_id: template_id,
                    webhookConfigs: tools.deepClone(webhook_configs),
                    aiAnalysisNotifyType: tools.deepClone(ai_analysis_notify_type),
                    aiAnalysisNotifyGroup: processedAiAnalysisNotifyGroup
                },
                enable_webhook,
                enableAiNotification: window.ENABLE_AI_NOTIFICATION,
                notifyTypeList: [],
                stringLength: STRING_LENGTH,
                rules: {
                    name: [
                        {
                            required: true,
                            message: i18n.t('必填项'),
                            trigger: 'blur'
                        },
                        {
                            max: STRING_LENGTH.TEMPLATE_NAME_MAX_LENGTH,
                            message: i18n.t('流程名称长度不能超过') + STRING_LENGTH.TEMPLATE_NAME_MAX_LENGTH + i18n.t('个字符'),
                            trigger: 'blur'
                        },
                        {
                            regex: NAME_REG,
                            message: i18n.t('流程名称不能包含') + '\'‘"”$&<>' + i18n.t('非法字符'),
                            trigger: 'blur'
                        }
                    ],
                    project_scope: [
                        {
                            required: true,
                            message: i18n.t('请选择可见范围'),
                            trigger: 'blur'
                        }
                    ]
                },
                isProxyValidateError: false,
                taskCategories: TASK_CATEGORIES,
                labelDialogShow: false,
                labelRules: {
                    color: [
                        {
                            required: true,
                            message: i18n.t('必填项'),
                            trigger: 'blur'
                        }
                    ],
                    name: [
                        {
                            required: true,
                            message: i18n.t('必填项'),
                            trigger: 'blur'
                        },
                        {
                            max: 50,
                            message: i18n.t('标签名称不能超过') + 50 + i18n.t('个字符'),
                            trigger: 'blur'
                        },
                        {
                            validator: (val) => {
                                return this.templateLabels.every(label => label.name !== val)
                            },
                            message: i18n.t('标签已存在，请重新输入'),
                            trigger: 'blur'
                        }
                    ]
                },
                labelDetail: {},
                colorDropdownShow: false,
                colorList: LABEL_COLOR_LIST,
                labelLoading: false,
                proxyPlaceholder: '',
                isBaseInfoSelectAllProjectScope: false,
                baseInfoProjectScopeList: [],
                isOutermostBaseInfoAllProjectScope: false
            }
        },
        computed: {
            ...mapState({
                'username': state => state.username,
                'timeout': state => state.template.time_out,
                'infoBasicConfig': state => state.infoBasicConfig
            }),
            ...mapState('project', {
                'projectId': state => state.project_id,
                'projectName': state => state.projectName,
                'authActions': state => state.authActions,
                'projectList': state => state.userProjectList
            }),
            isSystemTenant () {
                return window.TENANT_ID === 'system'
            },
            isMultiTenantMode () {
                return !!window.ENABLE_MULTI_TENANT_MODE
            },
            allProjectIds () {
                if (!this.projectList) return []
                return this.projectList.map(item => item.id)
            },
            currentScopeData () {
                return {
                    isAllScope: this.isOutermostBaseInfoAllProjectScope,
                    projectIds: this.baseInfoProjectScopeList.slice()
                }
            }
        },

        created () {
            if (this.common) {
                if (this.formData.project_scope.includes('*')) {
                    this.isOutermostBaseInfoAllProjectScope = true
                    this.baseInfoProjectScopeList = this.allProjectIds
                    this.formData.project_scope = this.baseInfoProjectScopeList
                } else {
                    this.baseInfoProjectScopeList = this.formData.project_scope.map(item => typeof item === 'number' ? item : Number(item))
                    this.formData.project_scope = this.baseInfoProjectScopeList
                    this.isOutermostBaseInfoAllProjectScope = false
                }
            }
        },
        mounted () {
            // 模板没有设置执行代理人时，默认使用项目下的执行代理人
            if (!this.formData.executorProxy) {
                this.setExecutorProxy()
            }
            this.$refs.nameInput.focus()
            // 获取通知类型列表
            this.getNotifyTypeList()
        },
        methods: {
            ...mapMutations('template/', [
                'setTplConfig',
                'setProjectScope',
                'setWebhookConfigs'
            ]),
            ...mapActions('project', [
                'getProjectConfig',
                'createTemplateLabel'
            ]),
            ...mapActions([
                'getNotifyTypes'
            ]),
            async getNotifyTypeList () {
                try {
                    const res = await this.getNotifyTypes()
                    this.notifyTypeList = res.data
                } catch (e) {
                    console.log(e)
                }
            },
            handleBaseInfoSelectAllProjectScope (row) {
                if (row) {
                    this.isOutermostBaseInfoAllProjectScope = true
                    this.baseInfoProjectScopeList = this.allProjectIds
                    this.formData.project_scope = this.baseInfoProjectScopeList
                } else {
                    this.isOutermostBaseInfoAllProjectScope = false
                    this.baseInfoProjectScopeList = []
                    this.formData.project_scope = []
                }
                this.setProjectScope(row ? ['*'] : this.baseInfoProjectScopeList)
            },
            handleBaseInfoProjectVisibleChange (row) {
                const filterList = [...new Set(row)]
                this.baseInfoProjectScopeList = filterList
                this.formData.project_scope = filterList
                this.setProjectScope(filterList.map(item => typeof item === 'number' ? String(item) : item))
            },
            onSelectCategory (val) {
                if (val) {
                    window.reportInfo({
                        page: 'templateEdit',
                        zone: 'selectCategory',
                        event: 'click'
                    })
                }
            },
            onSelectLabel (val) {
                if (val) {
                    window.reportInfo({
                        page: 'templateEdit',
                        zone: 'selectLabel',
                        event: 'click'
                    })
                }
            },
            onEditLabel () {
                if (!this.hasPermission(['project_edit'], this.authActions)) {
                    const resourceData = {
                        project: [{
                            id: this.projectId,
                            name: this.projectName
                        }]
                    }
                    this.applyForPermission(['project_edit'], this.authActions, resourceData)
                    return
                }
                this.labelDetail = { color: '#1c9574', name: '', description: '' }
                this.labelDialogShow = true
                this.colorDropdownShow = false
            },
            onManageLabel () {
                if (!this.hasPermission(['project_view'], this.authActions)) {
                    const resourceData = {
                        project: [{
                            id: this.projectId,
                            name: this.projectName
                        }]
                    }
                    this.applyForPermission(['project_view'], this.authActions, resourceData)
                    return
                }
                const { href } = this.$router.resolve({
                    name: 'projectConfig',
                    params: { id: this.projectId },
                    query: { configActive: 'label_config' }
                })
                window.open(href, '_blank')
            },
            getTemplateConfig () {
                const { name, category, description, executorProxy, receiverGroup, notifyType, labels, defaultFlowType,
                        notifyTypeExtraInfo, webhookConfigs, aiAnalysisNotifyType, aiAnalysisNotifyGroup } = this.formData
                const localProjectList = this.isOutermostBaseInfoAllProjectScope ? ['*'] : this.baseInfoProjectScopeList.map(item => typeof item === 'number' ? String(item) : item)
                if (webhookConfigs?.extra_info) {
                    webhookConfigs.extra_info.interval = typeof webhookConfigs.extra_info.interval !== 'number' ? parseInt(webhookConfigs.extra_info.interval) : webhookConfigs.extra_info.interval
                    webhookConfigs.extra_info.retry_times = typeof webhookConfigs.extra_info.retry_times !== 'number' ? parseInt(webhookConfigs.extra_info.retry_times) : webhookConfigs.extra_info.retry_times
                    webhookConfigs.extra_info.timeout = typeof webhookConfigs.extra_info.timeout !== 'number' ? parseInt(webhookConfigs.extra_info.timeout) : webhookConfigs.extra_info.timeout
                    webhookConfigs.extra_info.headers = webhookConfigs.extra_info.headers.filter(item => item.key !== '')
                }
                
                // 将字符串转换为数组用于提交
                const processedAiAnalysisNotifyGroup = tools.convertStringToArray(aiAnalysisNotifyGroup, 'mentioned_member_list')
                
                return {
                    name,
                    category,
                    description,
                    template_labels: labels,
                    executor_proxy: executorProxy,
                    receiver_group: receiverGroup,
                    notify_type: { success: notifyType[0], fail: notifyType[1] },
                    notify_type_extra_info: notifyTypeExtraInfo,
                    default_flow_type: defaultFlowType,
                    project_scope: localProjectList,
                    tenant_mode: this.formData.tenant_mode,
                    webhookConfigs: webhookConfigs,
                    enable_webhook: this.enable_webhook,
                    ai_analysis_notify_type: aiAnalysisNotifyType,
                    ai_analysis_notify_group: processedAiAnalysisNotifyGroup
                }
            },
            onSelectedExecutorProxy (val) {
                this.formData.executorProxy = val
                this.isProxyValidateError = val && val !== this.username
            },
            jumpProjectManagement () {
                if (this.isViewMode) return
                if (this.authActions.includes('project_edit')) {
                    const { href } = this.$router.resolve({
                        name: 'projectConfig',
                        params: { id: this.projectId }
                    })
                    window.open(href, '_blank')
                } else {
                    const resourceData = {
                        project: [{
                            id: this.projectId,
                            name: this.projectName
                        }]
                    }
                    this.applyForPermission(['project_edit'], this.authActions, resourceData)
                }
            },
            onSelectNotifyConfig (formData) {
                const { notifyType, notifyTypeExtraInfo, receiverGroup } = formData
                this.formData.notifyType = notifyType
                this.formData.notifyTypeExtraInfo = notifyTypeExtraInfo
                this.formData.receiverGroup = receiverGroup
            },
            onSelectAiAnalysisConfig (formData) {
                const { aiAnalysisNotifyType, aiAnalysisNotifyGroup } = formData
                const notifyPerson = {}
                const notifyGroup = {}
                if (aiAnalysisNotifyType.length > 0) {
                    aiAnalysisNotifyType.forEach((item) => {
                        notifyPerson[item.key] = item.value
                    })
                }
                if (aiAnalysisNotifyGroup.length > 0) {
                    aiAnalysisNotifyGroup.forEach((item) => {
                        notifyGroup[item.type] = {
                            chat_id: item.chat_id,
                            mentioned_member_list: item.mentioned_member_list,
                            web_hook: item.web_hook
                        }
                    })
                }
                this.formData.aiAnalysisNotifyType = notifyPerson
                this.formData.aiAnalysisNotifyGroup = notifyGroup
            },
            async onSaveConfig () {
                try {
                    if (this.isProxyValidateError) {
                        return
                    }
                    const validations = await Promise.all([
                        this.$refs.configForm.validate(),
                        this.$refs.notifyTypeConfig.validate(),
                        this.$refs?.aiAnalysisNotifyConfig ? this.$refs.aiAnalysisNotifyConfig.validate() : Promise.resolve(true),
                        this.$refs?.httpCallback ? this.$refs.httpCallback.validate() : Promise.resolve(true)
                    ])
                    if (validations.includes(false)) return

                    const data = this.getTemplateConfig()
                    this.setTplConfig(data)
                    this.closeTab()
                    this.$emit('templateDataChanged')
                } catch (error) {
                    console.warn(error)
                }
            },
            beforeClose () {
                if (this.isViewMode) {
                    this.closeTab()
                    return true
                }
                const { name, category, description, template_labels, executor_proxy, notify_receivers, notify_type, default_flow_type, tenant_mode } = this.$store.state.template
                const originData = {
                    name,
                    category,
                    description,
                    template_labels,
                    executor_proxy,
                    receiver_group: notify_receivers.receiver_group,
                    notify_type,
                    default_flow_type,
                    tenant_mode
                }
                const editingData = this.getTemplateConfig()
                if (tools.isDataEqual(originData, editingData)) {
                    this.closeTab()
                    return true
                } else {
                    this.$bkInfo({
                        ...this.infoBasicConfig,
                        confirmFn: () => {
                            this.closeTab()
                        }
                    })
                    return false
                }
            },
            closeTab () {
                this.$emit('closeTab')
            },
            editLabelConfirm () {
                if (this.labelLoading) {
                    return
                }
                this.labelLoading = true
                try {
                    this.$refs.labelForm.validate().then(async result => {
                        if (result) {
                            const { color, name, description } = this.labelDetail
                            const { project_id } = this.$route.params
                            const data = {
                                creator: this.username,
                                project_id: Number(project_id),
                                color,
                                name,
                                description
                            }
                            const resp = await this.createTemplateLabel(data)
                            if (resp.result) {
                                this.$emit('updateTemplateLabelList')
                                this.labelDialogShow = false
                                this.formData.labels.push(resp.data.id)
                                this.$bkMessage({
                                    message: i18n.t('标签新建成功'),
                                    theme: 'success'
                                })
                            }
                        }
                    })
                } catch (e) {
                    console.log(e)
                } finally {
                    this.labelLoading = false
                }
            },
            // 获取代理人设置数据
            async setExecutorProxy () {
                try {
                    const resp = await this.getProjectConfig(this.projectId)
                    if (resp.result) {
                        const { executor_proxy, executor_proxy_exempts } = resp.data
                        this.proxyPlaceholder = i18n.t('项目执行代理人(n)；免代理用户(m)', {
                            n: executor_proxy || '--',
                            m: executor_proxy_exempts || '--'
                        })
                    }
                } catch (e) {
                    console.log(e)
                }
            },
            onHttpCallbackChange (val, isEnableWebhook = false) {
                if (isEnableWebhook) {
                    this.enable_webhook = val
                } else {
                    this.formData.webhookConfigs = val
                }
            },
            onPasteSuccess (result) {
                if (result.isAllScope) {
                    this.handleBaseInfoSelectAllProjectScope(true)
                } else {
                    this.isOutermostBaseInfoAllProjectScope = false
                    const numericIds = result.projectIds.map(id => typeof id === 'string' ? Number(id) : id)
                    this.baseInfoProjectScopeList = [...new Set(numericIds)]
                    this.formData.project_scope = this.baseInfoProjectScopeList
                    this.setProjectScope(this.baseInfoProjectScopeList.map(item => String(item)))
                }
            }
        }
    }
</script>

<style lang="scss" scoped>
@import '@/scss/config.scss';
@import '@/scss/mixins/scrollbar.scss';
.config-wrapper {
    height: calc(100vh - 60px);
    background: none;
    border: none;
    .form-area {
        padding: 30px 30px 0;
        height: calc(100% - 49px);
        overflow-y: auto;
        @include scrollbar;
    }
    .form-section {
        margin-bottom: 30px;
        & > h4 {
            margin: 0 0 24px 0;
            padding-bottom: 10px;
            color: #313238;
            font-weight: bold;
            font-size: 14px;
            border-bottom: 1px solid #cacedb;
        }
        .tip-desc {
            font-size: 12px;
            font-weight: normal;
            margin-left: 20px;
            color: #979ba5;
        }
    }
    .btn-wrap {
        padding: 8px 30px;
        border-top: 1px solid #cacedb;
        .bk-button {
            margin-right: 10px;
            padding: 0 25px;
        }
    }
    ::v-deep .bk-label {
        font-size: 12px;
    }
    .user-selector {
        display: block;
    }
    .category-tips {
        position: absolute;
        right: -20px;
        top: 10px;
        font-size: 16px;
        color: #c4c6cc;
        cursor: pointer;
        &:hover {
            color: #f4aa1a;
        }
    }
}
.executor-proxy-desc {
    font-size: 12px;
    line-height: 16px;
    margin-top: 5px;
    color: #b8b8b8;
    .project-management {
        color: #3a84ff;
        cursor: pointer;
    }
    .disabled {
        color: #dcdee5;
        cursor: not-allowed;
    }
    .bloack {
        display: block;
    }
}
.select-all-project-scope{
    margin: 0 16px;
    display: flex;
    align-items: center;
    justify-content: space-between;
    border-bottom: 1px solid #dcdee5;
}
.select-all-project-scope-checkbox{
    margin-right: 14px;
}
::v-deep .project-scope-item{
    position: relative;
    .project-select{
        .bk-select-dropdown{
            .bk-tooltip-ref{
                width: calc(100% - 50px);
            }
        }
    }
}
.tenant-mode-tip {
    margin-left: 10px;
    font-size: 12px;
    color: #979ba5;
}
// 租户模式单选按钮：框框取中间值（高度 28px），字号 12px 保留
.tenant-mode-radio {
    ::v-deep .bk-radio-button-text {
        height: 28px;
        line-height: 26px;
        min-width: 52px;
        padding: 0 10px;
        font-size: 12px;
    }
}
// 禁用态下选中的租户模式按钮保留高亮，未选中才置灰（bk-radio-button 默认 disabled 会覆盖 checked）
::v-deep .bk-form-radio-button .bk-radio-button-input:checked:disabled + .bk-radio-button-text {
    background: #e1ecff;
    color: #3a84ff;
    border-color: #3a84ff;
}
// 第二个及以后按钮选中时补左边框（disabled 移除 border-left / 相邻按钮遮挡），避免影响第一个按钮
::v-deep .bk-form-radio-button:not(:first-child) .bk-radio-button-input:checked + .bk-radio-button-text {
    box-shadow: -1px 0 0 #3a84ff;
}
// disabled 态恢复第一个按钮的左边框（外边界，未选中灰 / 选中蓝）
::v-deep .bk-form-radio-button:first-child .bk-radio-button-input:disabled + .bk-radio-button-text {
    border-left: 1px solid #c4c6cc;
}
::v-deep .bk-form-radio-button:first-child .bk-radio-button-input:checked:disabled + .bk-radio-button-text {
    border-left: 1px solid #3a84ff;
}
</style>
