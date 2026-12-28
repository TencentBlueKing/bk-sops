import CancelRequest from '@/api/cancelRequest.js'

export default {
    data () {
        return {
            listLoading: false,
            listFailed: false,
            listVersion: 0,
            countVersion: 0,
            countLoading: false,
            minimumCount: 0,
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
            if (this.totalCount !== null) return { count: this.totalCount, exact: true }
            // 第 76 条证明还有下一页，不把它当成总数或末页。到第 5 页时再放开第 6 页。
            const { offset, limit, size } = page
            const count = Math.max(offset + size + 1, Math.min(this.minimumCount, 5 * limit))
            return { count, exact: false }
        }
    },
    beforeDestroy () {
        this.listVersion++
        this.countVersion++
    },
    methods: {
        resetCount () {
            this.countVersion++
            this.countLoading = false
            this.totalCount = null
            this.minimumCount = 0
            this.countExpiresAt = 0
        },
        reloadTasks () {
            this.resetCount()
            this.pageResult = null
            this.executeStatus = {}
            this.setTaskListData([])
            return this.getTaskList()
        },
        updateCount (page) {
            const { offset, size, hasNext } = page
            const end = offset + size
            if (!hasNext) {
                // 包含空首页和刚好满一页的情况。迟到的统计不能覆盖实时末页。
                this.resetCount()
                this.totalCount = end
                this.countExpiresAt = Date.now() + 30000
                return
            }
            this.minimumCount = Math.max(this.minimumCount, end + 1)
            if (this.countLoading) return
            const conflicts = this.totalCount !== null && this.totalCount < this.minimumCount
            if (!conflicts && Date.now() < this.countExpiresAt) return
            // 上次探测的下界也会过期，删除任务后允许新的探测收缩页码。
            this.minimumCount = end + 1
            this.totalCount = null
            this.getTaskCount()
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
                    this.resetCount()
                    return this.getTaskList(true)
                }
                // 探测行不参与渲染、子流程查询和状态轮询，offset 仍按原每页条数计算。
                const list = results.slice(0, limit)
                list.forEach(item => {
                    item.level = 0
                })
                const result = list.length ? await this.setListHaveChild(list) : []
                if (version !== this.listVersion) return
                if (this.pageResult && this.pageResult.limit !== limit) this.resetCount()
                this.pageResult = { offset, limit, size: list.length, hasNext: results.length > limit }
                this.updateCount(this.pageResult)
                this.executeStatus = {}
                this.getExecuteStatus('executeStatus', result, { showPermissionPrompt: false })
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
        async getTaskCount () {
            const version = ++this.countVersion
            this.countLoading = true
            const params = this.getQuery()
            const source = new CancelRequest('task-count')
            const fetchCount = mode => this.loadTaskCount({
                params: { ...params, count_mode: mode },
                config: { cancelToken: source.token }
            })
            try {
                let startedAt = Date.now()
                let response
                // 前五页的探测独立于列表，翻页复用同一组请求。深页直接统计。
                if (params.offset < 5 * params.limit) {
                    response = await fetchCount('preview')
                    if (version !== this.countVersion) return
                    if (response.minimum) {
                        this.minimumCount = Math.max(this.minimumCount, response.minimum)
                        response = null
                    }
                }
                if (!response) {
                    startedAt = Date.now()
                    response = await fetchCount('total')
                    if (version !== this.countVersion) return
                }
                // 缓存比已看到的任务还少时，只回源一次，不让旧总数隐藏下一页。
                if (response.cache_ttl_ms != null && response.count < this.minimumCount) {
                    response = await fetchCount()
                    if (version !== this.countVersion) return
                }
                if (response.count >= this.minimumCount) {
                    this.totalCount = response.count
                    this.countExpiresAt = startedAt + (response.cache_ttl_ms ?? 30000)
                }
            } catch (error) {
                if (error.message !== 'cancelled') console.warn(error)
            } finally {
                if (version === this.countVersion) {
                    this.countLoading = false
                    // 失败时仍可手动重试，连续翻页不重复触发慢查询。
                    if (this.totalCount === null) this.countExpiresAt = Date.now() + 30000
                }
            }
        },
        onPageChange (page) {
            this.pagination.current = page
            this.updateUrl()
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
