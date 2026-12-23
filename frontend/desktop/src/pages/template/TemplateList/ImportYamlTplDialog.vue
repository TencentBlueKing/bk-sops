<template>
    <bk-dialog
        class="import-yaml-dialog"
        width="850"
        header-position="left"
        :mask-close="false"
        :ext-cls="'common-dialog'"
        :title="$t('导入') + 'YAML'"
        :value="isShow"
        @cancel="onCloseDialog">
        <div class="import-dialog-content">
            <!-- 上传区域 -->
            <div v-if="!file || !importData" class="upload-file-area">
                <bk-upload
                    accept=".yaml,.yml"
                    url=""
                    :limit="1"
                    :size="2048"
                    :tip="$t('支持YAML类型文件，文件小于2G')"
                    :custom-request="handleUpload">
                </bk-upload>
            </div>
            <div v-else class="import-check-wrapper">
                <bk-alert :type="checkResult ? 'success' : 'error'">
                    <div slot="title">
                        {{ file.name }}
                        {{ checkResult ? $t('文件合法性检查通过。') : $t('文件不合法，请') }}
                        <template v-if="!checkResult">
                            <a class="view-result-btn" href="#checkMsgTitle">{{ $t('查看合法检查结果') }}</a>
                            {{ $t('或') }}
                        </template>
                        <label
                            :for="checkPending ? '' : 'tpl-file'"
                            :class="['upload-tpl-btn', { 'is-disabled': checkPending }]">
                            {{ $t('重新上传文件') }}
                        </label>
                        <input
                            ref="tplFile"
                            id="tpl-file"
                            type="file"
                            accept=".yaml,.yml"
                            style="display: none;"
                            @change="onFileChange" />
                    </div>
                </bk-alert>
                <div
                    v-if="common && isMultiTenantMode && isSystemTenant"
                    class="global-switch-wrap">
                    <span class="tenant-mode-label">{{ $t('租户模式') }}</span>
                    <bk-radio-group class="batch-tenant-mode-radio" v-model="batchTenantMode">
                        <bk-radio-button value="single">{{ $t('单租户') }}</bk-radio-button>
                        <bk-radio-button value="global">{{ $t('全租户') }}</bk-radio-button>
                    </bk-radio-group>
                </div>
                <div class="table-title">
                    <span>{{ $t('文件解析流程') + $t('（') }}{{ ('file' in importData.error) ? 0 : importData.yaml_docs.length }}{{ $t('）') }}</span>
                </div>
                <p class="tpl-type-title">{{ $t('顶层流程（n）', { n: topFlowList.length }) }}</p>
                <bk-table :data="topFlowTableList" :key="Math.random()">
                    <bk-table-column :label="$t('流程名称')" :render-header="renderTableHeader">
                        <div slot-scope="props" v-bk-overflow-tips>
                            {{ props.row.meta.name }}
                        </div>
                    </bk-table-column>
                    <bk-table-column :label="$t('是否覆盖已有流程')" :width="400" :render-header="renderTableHeader">
                        <template slot-scope="{ row }">
                            <div class="tpl-overrider-select">
                                <bk-select
                                    style="width: 180px;"
                                    :clearable="false"
                                    :value="row.refer"
                                    @change="handleTopFlowOverriver($event, row)">
                                    <bk-option id="noOverrider" :name="$t('不覆盖，新建流程')"></bk-option>
                                    <bk-option id="overrider" :name="$t('覆盖已有流程')"></bk-option>
                                </bk-select>
                                <bk-select
                                    v-if="row.meta.id in overriders"
                                    style="width: 180px; margin-left: 8px;"
                                    :placeholder="$t('请选择需要覆盖的流程')"
                                    :loading="tplLoading"
                                    :searchable="true"
                                    :value="overriders[row.meta.id]"
                                    ext-popover-cls="tpl-popover"
                                    enable-scroll-load
                                    :scroll-loading="{ isLoading: scrollLoading }"
                                    :remote-method="onTplSearch"
                                    @clear="overriders[row.meta.id] = ''"
                                    @selected="overriders[row.meta.id] = $event"
                                    @scroll-end="onSelectScrollLoad(row)">
                                    <bk-option
                                        v-for="item in getReferList(row)"
                                        :key="item.id"
                                        :id="item.id"
                                        :disabled="!hasPermission(getApplyPerm(row), item.auth_actions)"
                                        :name="item.name">
                                        <p
                                            v-cursor="{ active: !hasPermission(getApplyPerm(row), item.auth_actions) }"
                                            @click="onTempSelect(row, item)">
                                            {{ item.name }}
                                        </p>
                                    </bk-option>
                                </bk-select>
                            </div>
                        </template>
                    </bk-table-column>
                    <bk-table-column
                        v-if="common && isMultiTenantMode && isSystemTenant"
                        :label="$t('租户模式')"
                        :width="200"
                        :render-header="renderTableHeader">
                        <template slot-scope="{ row }">
                            <bk-radio-group
                                class="tenant-mode-radio"
                                :value="getTenantModeValue(row)"
                                @change="handleTenantModeChange($event, row)">
                                <bk-radio-button value="single" :disabled="row.refer !== 'noOverrider'">{{ $t('单租户') }}</bk-radio-button>
                                <bk-radio-button value="global" :disabled="row.refer !== 'noOverrider'">{{ $t('全租户') }}</bk-radio-button>
                            </bk-radio-group>
                        </template>
                    </bk-table-column>
                    <div class="empty-data" slot="empty">
                        <NoData></NoData>
                    </div>
                </bk-table>
                <bk-pagination
                    v-if="topFlowPagination.count > 5"
                    small
                    align="right"
                    :current="topFlowPagination.current"
                    :count="topFlowPagination.count"
                    :limit-list="[5]"
                    :limit="5"
                    :show-limit="false"
                    @change="onTopFlowPageChange">
                </bk-pagination>
                <template v-if="subFlowList.length > 0">
                    <p class="tpl-type-title">{{ $t('子流程（n）', { n: subFlowList.length }) }}</p>
                    <bk-table :data="subFlowTableList" :key="Math.random()">
                        <bk-table-column :label="$t('流程名称')" :render-header="renderTableHeader">
                            <div slot-scope="props" v-bk-overflow-tips>
                                {{ props.row.meta.name }}
                            </div>
                        </bk-table-column>
                        <bk-table-column :label="$t('父流程')" :render-header="renderTableHeader">
                            <div slot-scope="props" v-bk-overflow-tips>
                                {{ importData.relations[props.row.meta.id] ? importData.relations[props.row.meta.id].map(item => item.name).join(',') : '--' }}
                            </div>
                        </bk-table-column>
                        <bk-table-column :label="$t('是否覆盖已有子流程（实验功能，请谨慎使用并选择正确的流程）')" :width="400" :render-header="renderTableHeader">
                            <template slot-scope="{ row, $index }">
                                <div class="tpl-overrider-select">
                                    <bk-select
                                        style="width: 180px;"
                                        :value="row.refer"
                                        :clearable="false"
                                        @change="handleSubFlowReferChange($event, row)">
                                        <bk-option id="noOverrider" :name="$t('不覆盖，新建子流程')"></bk-option>
                                        <bk-option id="overrider" :name="$t('覆盖已有子流程')"></bk-option>
                                        <bk-option v-if="!common" id="useExisting" :name="$t('不导入，复用项目子流程')"></bk-option>
                                        <bk-option id="useCommonExisting" :name="$t('不导入，复用公共子流程')"></bk-option>
                                    </bk-select>
                                    <bk-select
                                        :key="row.refer"
                                        v-if="row.meta.id in subFlowReferData"
                                        style="width: 180px; margin-left: 8px;"
                                        :placeholder="getPlaceholder(row)"
                                        :loading="tplLoading"
                                        :searchable="true"
                                        :value="subFlowReferData[row.meta.id]"
                                        ext-popover-cls="tpl-popover"
                                        enable-scroll-load
                                        :scroll-loading="{ isLoading: scrollLoading }"
                                        :remote-method="onCommonTplSearch"
                                        @toggle="subFlowIndex = $index"
                                        @clear="onClearRefer(row)"
                                        @selected="onSelectRefer(row, $event)"
                                        @scroll-end="onSelectScrollLoad(row)">
                                        <bk-option
                                            v-for="item in getReferList(row)"
                                            :key="item.id"
                                            :id="item.id"
                                            :disabled="!hasPermission(getApplyPerm(row), item.auth_actions)"
                                            :name="item.name">
                                            <p
                                                v-cursor="{ active: !hasPermission(getApplyPerm(row), item.auth_actions) }"
                                                @click="onTempSelect(row, item)">
                                                {{ item.name }}
                                            </p>
                                        </bk-option>
                                    </bk-select>
                                </div>
                            </template>
                        </bk-table-column>
                        <bk-table-column
                            v-if="common && isMultiTenantMode && isSystemTenant"
                            :label="$t('是否全租户')"
                            :width="120"
                            :render-header="renderTableHeader">
                            <template slot-scope="{ row }">
                                <bk-switcher
                                    :value="getTenantModeValue(row)"
                                    :disabled="row.refer !== 'noOverrider'"
                                    @change="handleTenantModeChange($event, row)">
                                </bk-switcher>
                            </template>
                        </bk-table-column>
                        <div class="empty-data" slot="empty">
                            <NoData></NoData>
                        </div>
                    </bk-table>
                    <bk-pagination
                        v-if="subFlowPagination.count > 5"
                        small
                        align="right"
                        :current="subFlowPagination.current"
                        :count="subFlowPagination.count"
                        :limit-list="[5]"
                        :limit="5"
                        :show-limit="false"
                        @change="onSubFlowPageChange">
                    </bk-pagination>
                </template>
                <div class="check-msg-title" id="checkMsgTitle">{{ $t('合法性检测结果') }}</div>
                <div class="check-msg">
                    <template v-if="!errorMsg">{{ $t('合法性检查通过。') }}</template>
                    <template v-else>
                        <template v-if="Array.isArray(errorMsg)">
                            <p v-for="(item, index) in errorMsg" :key="index">{{ item }}</p>
                        </template>
                        <template v-else>{{ errorMsg }}</template>
                    </template>
                </div>
            </div>
        </div>
        <div class="footer-wrap" slot="footer">
            <label
                :for="checkPending ? '' : 'tpl-file'"
                :class="['upload-tpl-btn', { 'is-disabled': checkPending, 'is-hide': !file || !importData }]">
                {{ $t('重新上传文件') }}
            </label>
            <div class="operate-area">
                <bk-button
                    theme="primary"
                    :disabled="!checkResult || checkPending"
                    :loading="importPending"
                    @click="onConfirm">
                    {{ $t('导入') }}
                </bk-button>
                <bk-button @click="onCloseDialog">{{ $t('取消') }}</bk-button>
            </div>
        </div>
    </bk-dialog>
</template>
<script>
    import i18n from '@/config/i18n/index.js'
    import { mapActions } from 'vuex'
    import tools from '@/utils/tools.js'
    import permission from '@/mixins/permission.js'
    import NoData from '@/components/common/base/NoData.vue'

    export default {
        name: 'ImportYamlTplDialog',
        components: {
            NoData
        },
        mixins: [permission],
        props: {
            isShow: {
                type: Boolean,
                default: false
            },
            common: String,
            project_id: [String, Number],
            projectName: String
        },
        data () {
            return {
                file: null,
                importData: null,
                checkResult: false,
                topFlowList: [], // 顶层流程
                subFlowList: [], // 子流程
                templateList: [],
                commonTemplateList: [],
                overriders: {}, // 配置覆盖的流程
                reference: {}, // 配置引用的流程
                errorMsg: null,
                checkPending: false,
                importPending: false,
                tplLoading: false,
                scrollLoading: false,
                flowName: '',
                subFlowIndex: 0,
                topFlowPagination: {
                    current: 1,
                    count: 0
                },
                subFlowPagination: {
                    current: 1,
                    count: 0
                },
                totalPage: 1,
                pagination: {
                    current: 1,
                    count: 0,
                    limit: 15
                },
                commonTotalPage: 1,
                commonPagination: {
                    current: 1,
                    count: 0,
                    limit: 15
                },
                // 覆盖场景专用：非 system 租户覆盖公共流程时，只显示本租户流程（排除 global，与 N2 一致）
                commonOverrideTemplateList: [],
                commonOverridePagination: {
                    current: 1,
                    count: 0,
                    limit: 15
                },
                commonOverrideTotalPage: 1,
                tenantModes: {}, // 可读 id -> 'global' | 'single'
                batchTenantMode: 'single' // 总开关：本批新建流程租户模式
            }
        },
        computed: {
            // 是否 system 租户
            isSystemTenant () {
                return window.TENANT_ID === 'system'
            },
            // 是否多租户模式
            isMultiTenantMode () {
                return !!window.ENABLE_MULTI_TENANT_MODE
            },
            // 顶层流程
            topFlowTableList () {
                return this.topFlowList.slice((this.topFlowPagination.current - 1) * 5, this.topFlowPagination.current * 5)
            },
            // 子流程
            subFlowTableList () {
                return this.subFlowList.slice((this.subFlowPagination.current - 1) * 5, this.subFlowPagination.current * 5)
            },
            // 子流程配置覆盖/引用的流程
            subFlowReferData () {
                return {
                    ...this.overriders,
                    ...Object.keys(this.reference).reduce((acc, cur) => {
                        acc[cur] = this.reference[cur].template_id
                        return acc
                    }, {})
                }
            }
        },
        watch: {
            // 总开关变化时批量设置新建流程的租户模式（覆盖/复用流程不参与）
            batchTenantMode (val) {
                this.topFlowList.concat(this.subFlowList).forEach(item => {
                    if (item.refer === 'noOverrider') {
                        this.$set(this.tenantModes, item.meta.id, val)
                    }
                })
            }
        },
        created () {
            this.onTplSearch = tools.debounce(this.handleTplSearch, 500)
            this.onCommonTplSearch = tools.debounce(this.handleCommonTplSearch, 500)
        },
        methods: {
            ...mapActions('templateList', [
                'loadTemplateList',
                'yamlTplImport',
                'yamlTplImportCheck'
            ]),
            async handleUpload (file) {
                try {
                    this.checkPending = true
                    this.file = file.fileObj.origin
                    const data = new FormData()
                    data.append('data_file', this.file)
                    const res = await this.yamlTplImportCheck(data)
                    this.checkResult = res.result ? (typeof res.data.error === 'string' ? res.data.error === '' : Object.keys(res.data.error).length === 0) : false
                    if (res.result) {
                        this.importData = res.data
                        this.topFlowList = res.data.yaml_docs.filter(item => !(item.meta.id in res.data.relations))
                        this.topFlowList.forEach(item => {
                            item.refer = 'noOverrider'
                        })
                        this.overriders = {}
                        // 重新上传文件时重置租户模式状态，避免沿用上一次的选择
                        this.tenantModes = {}
                        this.batchTenantMode = 'single'
                        this.topFlowPagination = {
                            current: 1,
                            count: ('file' in res.data.error) ? 0 : this.topFlowList.length
                        }
                        this.subFlowList = res.data.yaml_docs.filter(item => item.meta.id in res.data.relations)
                        this.subFlowList.forEach(item => {
                            item.refer = 'noOverrider'
                        })
                        this.subFlowPagination = {
                            current: 1,
                            count: ('file' in res.data.error) ? 0 : this.subFlowList.length
                        }
                        this.errorMsg = this.handleErrorMsg(res.data)
                        // 查询项目流程列表及公共流程列表
                        let offset = (this.commonPagination.current - 1) * this.commonPagination.limit
                        const promiseArr = [this.getTemplateData({ common: 1, offset, limit: 15 })]
                        // 非 system 租户：额外加载覆盖场景专用的本租户流程列表（排除 global）
                        if (!this.isSystemTenant) {
                            promiseArr.push(this.getOverrideTemplateData(this.getOverrideQueryData()))
                        }
                        if (!this.common) {
                            offset = (this.pagination.current - 1) * this.pagination.limit
                            promiseArr.push(this.getTemplateData({ project__id: this.project_id, offset, limit: 15 }))
                        }
                        this.tplLoading = true
                        Promise.all(promiseArr).then(res => {
                            this.tplLoading = false
                        })
                    } else {
                        this.errorMsg = res.message
                    }
                } catch (error) {
                    console.log(error)
                } finally {
                    this.checkPending = false
                    this.$nextTick(() => {
                        if (this.$refs.tplFile) {
                            this.$refs.tplFile.value = null
                        }
                    })
                }
            },
            async getTemplateData (data, add) {
                try {
                    const respData = await this.loadTemplateList(data)
                    if (data.common) {
                        if (add) {
                            this.commonTemplateList.push(...respData.results)
                        } else {
                            this.commonTemplateList = respData.results
                        }
                        this.commonPagination.count = respData.count
                    } else {
                        if (add) {
                            this.templateList.push(...respData.results)
                        } else {
                            this.templateList = respData.results
                        }
                        this.pagination.count = respData.count
                    }
                    const totalPage = Math.ceil(respData.count / 15)
                    const variable = data.common ? 'commonTotalPage' : 'totalPage'
                    if (!totalPage) {
                        this[variable] = 1
                    } else {
                        this[variable] = totalPage
                    }
                } catch (e) {
                    console.log(e)
                } finally {
                    this.scrollLoading = false
                }
            },
            // 覆盖场景专用：加载本租户流程列表（非 system 时排除 global）
            async getOverrideTemplateData (data, add) {
                try {
                    const respData = await this.loadTemplateList(data)
                    if (add) {
                        this.commonOverrideTemplateList.push(...respData.results)
                    } else {
                        this.commonOverrideTemplateList = respData.results
                    }
                    this.commonOverridePagination.count = respData.count
                    const totalPage = Math.ceil(respData.count / 15)
                    this.commonOverrideTotalPage = totalPage || 1
                } catch (e) {
                    console.log(e)
                } finally {
                    this.scrollLoading = false
                }
            },
            renderTableHeader (h, { column, $index }) {
                return h('p', {
                    class: 'label-text',
                    directives: [{
                        name: 'bk-overflow-tips'
                    }]
                }, [
                    column.label
                ])
            },
            // 下拉框搜索
            handleTplSearch (val) {
                this.flowName = val
                // 顶层覆盖下拉候选列表来源与「覆盖」语义一致
                this.searchByType(this.getReferListType({ refer: 'overrider' }))
            },
            // 公共模板下拉框搜索
            handleCommonTplSearch (val) {
                this.flowName = val
                const row = this.subFlowList[this.subFlowIndex]
                this.searchByType(this.getReferListType(row))
            },
            // 下拉框滚动加载
            onSelectScrollLoad (row) {
                const type = this.getReferListType(row)
                if (type === 'commonOverride') {
                    if (this.commonOverrideTotalPage !== this.commonOverridePagination.current) {
                        this.scrollLoading = true
                        this.commonOverridePagination.current += 1
                        this.getOverrideTemplateData(this.getOverrideQueryData(), true)
                    }
                } else if (type === 'common') {
                    if (this.commonTotalPage !== this.commonPagination.current) {
                        this.scrollLoading = true
                        this.commonPagination.current += 1
                        this.getTemplateData(this.getQueryData(true), true)
                    }
                } else {
                    if (this.totalPage !== this.pagination.current) {
                        this.scrollLoading = true
                        this.pagination.current += 1
                        this.getTemplateData(this.getQueryData(false), true)
                    }
                }
            },
            // 按候选列表类型触发首屏搜索
            searchByType (type) {
                if (type === 'commonOverride') {
                    this.commonOverridePagination.current = 1
                    this.getOverrideTemplateData(this.getOverrideQueryData())
                } else if (type === 'common') {
                    this.commonPagination.current = 1
                    this.getTemplateData(this.getQueryData(true))
                } else {
                    this.pagination.current = 1
                    this.getTemplateData(this.getQueryData(false))
                }
            },
            getQueryData (common = this.common) {
                let offset, projectId
                if (common) {
                    offset = (this.commonPagination.current - 1) * this.commonPagination.limit
                } else {
                    offset = (this.pagination.current - 1) * this.pagination.limit
                    projectId = this.project_id
                }
                const data = {
                    project__id: projectId || undefined,
                    common,
                    offset,
                    limit: 15,
                    pipeline_template__name__icontains: this.flowName || undefined
                }
                return data
            },
            // 覆盖场景专用查询：非 system 租户只返回本租户流程（排除 global，与 N2 管理列表一致）
            getOverrideQueryData () {
                const data = {
                    common: 1,
                    offset: (this.commonOverridePagination.current - 1) * this.commonOverridePagination.limit,
                    limit: 15,
                    pipeline_template__name__icontains: this.flowName || undefined
                }
                if (!this.isSystemTenant) {
                    data.only_self_tenant = true
                }
                return data
            },
            // 候选列表类型：覆盖是写操作，复用公共子流程是读操作
            getReferListType (row) {
                if (row.refer === 'overrider') {
                    // 覆盖已有流程：公共流程导入时非 system 只看本租户，system 看读共享
                    if (this.common) {
                        return this.isSystemTenant ? 'common' : 'commonOverride'
                    }
                    return 'project'
                }
                // 复用公共子流程：读共享
                if (row.refer === 'useCommonExisting') {
                    return 'common'
                }
                return 'project'
            },
            // 覆盖/复用下拉的候选列表
            getReferList (row) {
                const type = this.getReferListType(row)
                if (type === 'commonOverride') {
                    return this.commonOverrideTemplateList
                }
                if (type === 'common') {
                    return this.commonTemplateList
                }
                return this.templateList
            },
            handleErrorMsg (data) {
                if (data && data.error && Object.keys(data.error).length > 0) {
                    const errors = []
                    Object.keys(data.error).forEach(item => {
                        errors.push(...data.error[item])
                    })
                    return errors
                }
                return null
            },
            // 计算「是否全租户」开关的显示值：
            // - 覆盖流程：读被覆盖目标流程的真实 tenant_mode（方案 A：覆盖不改租户模式）
            // - 新建流程：读用户选择的 tenantModes
            // - 复用流程：不新建，恒为 false（开关已禁用）
            getTenantModeValue (row) {
                if (row.refer === 'overrider') {
                    const targetId = this.overriders[row.meta.id]
                    const list = this.common ? this.commonTemplateList : this.templateList
                    const target = list.find(item => item.id === targetId)
                    return (target && target.tenant_mode === 'global') ? 'global' : 'single'
                }
                if (row.refer === 'noOverrider') {
                    return this.tenantModes[row.meta.id] === 'global' ? 'global' : 'single'
                }
                return 'single'
            },
            // 切换单个流程的租户模式
            handleTenantModeChange (val, row) {
                this.$set(this.tenantModes, row.meta.id, val)
            },
            onFileChange (e) {
                const file = e.target.files[0]
                if (file) {
                    if (file.size > 2 * 1024 * 1024 * 1024) {
                        this.$bkMessage({ message: i18n.t('上传失败，YAML类型文件最大为2G'), theme: 'error', delay: 10000 })
                        return
                    }
                    const filename = file.name
                    const ext = filename.substr(filename.lastIndexOf('.') + 1)
                    if (ext !== 'yaml') {
                        this.file = null
                        return
                    }
                    this.handleUpload({ fileObj: { origin: file } })
                }
            },
            onTopFlowPageChange (val) {
                this.topFlowPagination.current = val
            },
            onSubFlowPageChange (val) {
                this.subFlowPagination.current = val
            },
            // 切换顶层流程覆盖选项
            handleTopFlowOverriver (val, tpl) {
                const templateId = tpl.meta.id
                tpl.refer = val
                if (val === 'overrider') {
                    this.$set(this.overriders, templateId, '')
                } else {
                    this.$delete(this.overriders, templateId)
                }
            },
            // 切换子流程导入规则
            handleSubFlowReferChange (val, tpl) {
                const templateId = tpl.meta.id
                tpl.refer = val
                if (val === 'overrider') {
                    this.$set(this.overriders, templateId, '')
                    this.$delete(this.reference, templateId)
                } else if (val === 'noOverrider') {
                    this.$delete(this.overriders, templateId)
                    this.$delete(this.reference, templateId)
                } else {
                    this.$delete(this.reference, templateId)
                    this.$delete(this.overriders, templateId)
                    this.$set(this.reference, templateId, '')
                }
            },
            getPlaceholder (row) {
                return row.refer === 'overrider'
                    ? this.$t('请选择需要覆盖的流程')
                    : (row.refer === 'useCommonExisting' || this.common)
                        ? this.$t('请选择复用的公共流程')
                        : this.$t('请选择复用的项目流程')
            },
            onSelectRefer (tpl, id) {
                const templateId = tpl.meta.id
                if (tpl.refer === 'overrider') {
                    this.overriders[templateId] = id
                } else if (tpl.refer === 'useExisting') {
                    this.reference[templateId] = {
                        template_id: id,
                        template_type: 'project'
                    }
                } else if (tpl.refer === 'useCommonExisting') {
                    this.reference[templateId] = {
                        template_id: id,
                        template_type: 'common'
                    }
                }
            },
            getApplyPerm (row) {
                if (this.common) {
                    return row.refer === 'overrider' ? ['common_flow_edit'] : ['common_flow_view']
                } else {
                    return row.refer === 'overrider'
                        ? ['flow_edit']
                        : row.refer === 'useCommonExisting'
                            ? ['common_flow_view']
                            : ['flow_view']
                }
            },
            onTempSelect (row, selectInfo) {
                const required = this.getApplyPerm(row)
                if (!this.hasPermission(required, selectInfo.auth_actions)) {
                    const permissionData = {
                        project: [{
                            id: this.project_id,
                            name: this.projectName
                        }]
                    }
                    if (this.common || row.refer === 'useCommonExisting') {
                        permissionData['common_flow'] = [{
                            id: selectInfo.id,
                            name: selectInfo.name
                        }]
                    } else {
                        permissionData['flow'] = [selectInfo]
                    }
                    this.applyForPermission(required, selectInfo.auth_actions, permissionData)
                }
            },
            onClearRefer (tpl) {
                const templateId = tpl.meta.id
                if (tpl.refer === 'overrider') {
                    this.overriders[templateId] = ''
                } else if (['useExisting', 'useCommonExisting'].includes(tpl.refer)) {
                    this.reference[templateId] = ''
                }
            },
            async onConfirm () {
                const overriderKeys = Object.keys(this.overriders)
                const overrideTpl = []
                // 校验是否存在覆盖流程未选择或者重复选择的情况
                if (overriderKeys.length > 0) {
                    const tplList = this.topFlowList.concat(this.subFlowList)
                    const hasRepeat = overriderKeys.some(key => {
                        const id = this.overriders[key]
                        if (overrideTpl.includes(id)) {
                            const templateList = this.common ? this.commonTemplateList : this.templateList
                            const tpl = templateList.find(item => item.id === id)
                            this.$bkMessage({
                                message: i18n.t('流程') + tpl.name + i18n.t('不能被重复覆盖'),
                                theme: 'error',
                                ellipsisLine: 0,
                                delay: 10000
                            })
                            return true
                        } else {
                            overrideTpl.push(id)
                        }
                    })
                    const hasEmpty = overriderKeys.some(key => {
                        if (this.overriders[key] === '') {
                            const tpl = tplList.find(item => item.meta.id === key)
                            this.$bkMessage({
                                message: i18n.t('请选择流程“x”需要覆盖的流程', { x: tpl.meta.name }),
                                theme: 'error',
                                ellipsisLine: 0,
                                delay: 10000
                            })
                            return true
                        }
                    })
                    if (hasRepeat || hasEmpty) {
                        return
                    }
                }
                // 校验使用已有流程的表单是否存在未选择的情况
                if (Object.keys(this.reference).length > 0) {
                    const hasEmpty = Object.keys(this.reference).some(key => {
                        if (this.reference[key] === '') {
                            const tpl = this.subFlowList.find(item => item.meta.id === key)
                            this.$bkMessage({
                                message: i18n.t('请选择流程“x”需要使用的流程', { x: tpl.meta.name }),
                                theme: 'error',
                                ellipsisLine: 0,
                                delay: 10000
                            })
                            return true
                        }
                    })
                    if (hasEmpty) {
                        return
                    }
                }

                try {
                    this.importPending = true
                    const data = new FormData()
                    data.append('data_file', this.file)
                    data.append('override_mappings', JSON.stringify(this.overriders))
                    data.append('refer_mappings', JSON.stringify(this.reference))
                    data.append('tenant_modes', JSON.stringify(this.tenantModes))
                    if (this.common) {
                        data.append('template_type', 'common')
                    } else {
                        data.append('template_type', 'project')
                        data.append('project_id', this.project_id)
                    }
                    const res = await this.yamlTplImport(data)
                    if (res.result) {
                        this.$emit('confirm')
                        this.resetData()
                    }
                } catch (error) {
                    console.log(error)
                } finally {
                    this.importPending = false
                }
            },
            onCloseDialog () {
                this.$emit('update:isShow', false)
                this.resetData()
            },
            resetData () {
                this.file = null
                this.importData = null
                this.checkResult = false
                this.overriders = {}
                this.reference = {}
                this.tenantModes = {}
                this.batchTenantMode = 'single'
                if (this.$refs.tplFile) {
                    this.$refs.tplFile.value = null
                }
                this.topFlowPagination = {
                    current: 1,
                    count: 0
                }
                this.subFlowPagination = {
                    current: 1,
                    count: 0
                }
            }
        }
    }
</script>
<style lang="scss" scoped>
    @import '@/scss/mixins/scrollbar.scss';
    .upload-file-area {
        width: 530px;
        margin: 120px auto 100px;
        ::v-deep .file-wrapper {
            background: #fafbfd;
        }
    }
    .import-check-wrapper {
        padding: 0 24px;
        height: 480px;
        overflow-y: auto;
        @include scrollbar;
    }
    .bk-button-text {
        font-size: 12px;
    }
    .view-result-btn, .upload-tpl-btn {
        color: #3a84ff;
        cursor: pointer;
        font-size: 12px;
    }
    .table-title {
        display: flex;
        justify-content: space-between;
        align-items: center;
        margin: 16px 0 4px;
        & > span {
            font-size: 14px;
            color: #313237;
        }
    }
    .tpl-type-title {
        margin: 12px 0 8px;
        font-size: 12px;
        color: #313238;
    }
    .tpl-overrider-select {
        display: flex;
        align-items: center;
    }
    .global-switch-wrap {
        display: flex;
        align-items: center;
        flex-wrap: nowrap;
        margin-top: 12px;
        .tenant-mode-label {
            margin-right: 8px;
            font-size: 14px;
            color: #313237;
            flex-shrink: 0;
            white-space: nowrap;
        }
    }
    .check-msg-title {
        margin-top: 26px;
        font-size: 14px;
        color: #313237;
    }
    .check-msg {
        padding: 10px 0 10px;
        font-size: 12px;
        color: #696a72;
    }
    // 表格内租户模式列的单选按钮：缩小尺寸，保证「单租户/全租户」一行放下
    .tenant-mode-radio {
        ::v-deep .bk-radio-button-text {
            height: 24px;
            line-height: 22px;
            min-width: 52px;
            padding: 0 8px;
            font-size: 12px;
        }
    }
    // 顶部总开关：尺寸对齐表单输入框（比表格列稍大），并覆盖 bk-form-control 的 width:100% 避免换行
    .batch-tenant-mode-radio {
        flex: 0 0 auto;
        width: auto;
        ::v-deep .bk-radio-button-text {
            height: 32px;
            line-height: 30px;
            min-width: 56px;
            padding: 0 12px;
            font-size: 12px;
        }
    }
    // 禁用态下选中的租户模式按钮保留高亮（覆盖场景下按钮被禁用但仍需显示目标租户模式）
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
<style lang="scss">
    .import-yaml-dialog {
        .bk-dialog-content {
            .bk-dialog-tool {
                min-height: 0;
            }
            .bk-dialog-header {
                margin-top: 0;
                padding-left: 24px;
                border-bottom: none;
            }
        }
        .footer-wrap {
            display: flex;
            align-items: center;
            justify-content: space-between;
            .upload-tpl-btn {
                font-size: 14px;
                &.is-hide {
                    transform: scale(0);
                }
            }
        }
    }
    .tpl-popover {
        .bk-option {
            white-space: nowrap;
        }
        .bk-spin-title {
            font-size: 12px;
        }
    }
</style>
