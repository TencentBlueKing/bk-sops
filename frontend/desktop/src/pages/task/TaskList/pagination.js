import CancelRequest from '@/api/cancelRequest.js'

export default {
    data () {
        return {
            listLoading: false,
            listFailed: false,
            listVersion: 0,
            countVersion: 0,
            countLoading: false,
            countPage: null,
            totalCount: null,
            countExpiresAt: 0,
            pageResult: null
        }
    },
    computed: {
        // 总数暂未返回或缓存与列表冲突时，只开放列表已证明存在的页码。
        pageInfo () {
            const page = this.pageResult
            if (!page) return { count: 0, exact: false }
            const { offset, size, hasNext } = page
            if (!hasNext) {
                return { count: offset + size, exact: true }
            }
            const minimum = offset + size + 1
            return this.totalCount >= minimum
                ? { count: this.totalCount, exact: true }
                : { count: minimum, exact: false }
        }
    },
    beforeDestroy () {
        this.listVersion++
        this.countVersion++
    },
    methods: {
        reloadTasks (refresh = false) {
            this.totalCount = null
            this.pageResult = null
            this.executeStatus = {}
            this.setTaskListData([])
            this.getTaskCount(refresh)
            return this.getTaskList()
        },
        // 列表和总数可能按任意顺序返回。末页能确定精确条数，非末页只能确定下界。
        reconcileCount (page, allowRefresh) {
            if (!page) return
            const { offset, size, hasNext } = page
            const end = offset + size
            // 统计未返回就翻回前页时，仍用已看到的末页或最远记录校验迟到的总数。
            if (this.countLoading && (!this.countPage || !hasNext || end >= this.countPage.offset + this.countPage.size)) {
                this.countPage = page
            }
            const count = this.totalCount
            if (hasNext && (count === null || count > end)) return
            this.totalCount = hasNext ? null : end
            if (count !== null && count !== this.totalCount && allowRefresh && !this.countLoading) {
                this.getTaskCount(true, page)
            }
        },
        async getTaskList (recovering = false) {
            const version = ++this.listVersion
            this.listLoading = true
            this.listFailed = false
            try {
                const params = this.getQuery()
                const { limit, offset } = params
                const source = new CancelRequest()
                const { results } = await this.loadTaskList({
                    params: { ...params, limit: limit + 1, without_count: true },
                    config: { cancelToken: source.token }
                })
                if (version !== this.listVersion) return
                // 末页已被删除或链接越界，先退一页，仍越界则回首页，避免逐页回查。
                if (!results.length && offset > 0) {
                    this.pagination.current = recovering ? 1 : this.pagination.current - 1
                    this.updateUrl()
                    if (!recovering) {
                        this.totalCount = null
                        this.getTaskCount(true)
                    }
                    return this.getTaskList(true)
                }
                // 探测行不参与渲染、子流程查询和状态轮询，offset 仍按原每页条数计算。
                const list = results.slice(0, limit)
                list.forEach(item => {
                    item.level = 0
                })
                const result = list.length ? await this.setListHaveChild(list) : []
                if (version !== this.listVersion) return
                this.pageResult = { offset, limit, size: list.length, hasNext: results.length > limit }
                this.reconcileCount(this.pageResult, !recovering)
                this.executeStatus = {}
                this.getExecuteStatus('executeStatus', result)
                this.setTaskListData(result)
                if (this.initOpenTask.length) {
                    const task = result.find(item => item.id === Number(this.initOpenTask[0]))
                    task && await this.getCurProcessChdProcess(task)
                    if (version === this.listVersion) this.initOpenTask = []
                }
            } catch (error) {
                if (version !== this.listVersion) return
                if (!this.pageResult) this.listFailed = true
                // 翻页请求失败时，保留的列表仍属于上一次成功加载的页面。
                if (this.pageResult && error.message !== 'cancelled') {
                    const { limit, offset } = this.pageResult
                    this.pagination.current = offset / limit + 1
                    this.pagination.limit = limit
                    this.updateUrl()
                }
                if (error.message !== 'cancelled') console.warn(error)
            } finally {
                if (version === this.listVersion) this.listLoading = false
            }
        },
        async getTaskCount (refresh, page = null) {
            const version = ++this.countVersion
            const startedAt = Date.now()
            this.countPage = page
            this.countLoading = true
            try {
                const source = new CancelRequest('task-count')
                const resp = await this.loadTaskCount({
                    params: { ...this.getQuery(), count_cache: refresh ? 'refresh' : 'use' },
                    config: { cancelToken: source.token }
                })
                if (version !== this.countVersion) return
                this.totalCount = resp.count
                this.countExpiresAt = startedAt + (resp.cache_ttl_ms ?? 30000)
                this.countLoading = false
                this.reconcileCount(this.countPage, !refresh)
            } catch (error) {
                if (error.message !== 'cancelled') console.warn(error)
            } finally {
                if (version === this.countVersion) this.countLoading = false
            }
        },
        onPageChange (page) {
            this.pagination.current = page
            this.updateUrl()
            if (!this.countLoading && (this.totalCount === null || Date.now() >= this.countExpiresAt)) {
                this.getTaskCount()
            }
            return this.getTaskList()
        },
        onPageLimitChange (val) {
            // bk-pagination 在回滚 limit 时也会发出 limit-change，不重复跳到首页。
            if (Number(val) === this.pagination.limit) return
            this.pagination.limit = Number(val)
            return this.onPageChange(1)
        }
    }
}
