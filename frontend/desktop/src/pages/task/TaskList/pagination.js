import CancelRequest from '@/api/cancelRequest.js'

export default {
    data () {
        return {
            listLoading: false,
            listVersion: 0,
            countVersion: 0,
            countLoading: false,
            totalCount: null,
            countUpdatedAt: 0,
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
                if (!size && offset) return { count: offset + 1, exact: false }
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
            this.getTaskCount(refresh)
            return this.getTaskList()
        },
        async getTaskList () {
            const version = ++this.listVersion
            this.listLoading = true
            try {
                const params = this.getQuery()
                const { limit, offset } = params
                const source = new CancelRequest()
                const { results } = await this.loadTaskList({
                    params: { ...params, limit: limit + 1, without_count: true },
                    config: { cancelToken: source.token }
                })
                if (version !== this.listVersion) return
                // 探测行不参与渲染、子流程查询和状态轮询，offset 仍按原每页条数计算。
                const list = results.slice(0, limit)
                list.forEach(item => {
                    item.level = 0
                })
                const result = list.length ? await this.setListHaveChild(list) : []
                if (version !== this.listVersion) return
                this.pageResult = { offset, limit, size: list.length, hasNext: results.length > limit }
                this.executeStatus = {}
                this.getExecuteStatus('executeStatus', result)
                this.setTaskListData(result)
                if (this.initOpenTask.length) {
                    const task = result.find(item => item.id === Number(this.initOpenTask[0]))
                    task && await this.getCurProcessChdProcess(task)
                    if (version === this.listVersion) this.initOpenTask = []
                }
            } catch (error) {
                // 翻页请求失败时，保留的列表仍属于上一次成功加载的页面。
                if (version === this.listVersion && this.pageResult && error.message !== 'cancelled') {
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
        async getTaskCount (refresh) {
            const version = ++this.countVersion
            this.countLoading = true
            try {
                const source = new CancelRequest('task-count')
                const resp = await this.loadTaskCount({
                    params: { ...this.getQuery(), count_cache: refresh ? 'refresh' : 'use' },
                    config: { cancelToken: source.token }
                })
                if (version !== this.countVersion) return
                this.totalCount = resp.count
                this.countUpdatedAt = Date.now()
            } catch (error) {
                if (error.message !== 'cancelled') console.warn(error)
            } finally {
                if (version === this.countVersion) this.countLoading = false
            }
        },
        onPageChange (page) {
            this.pagination.current = page
            this.updateUrl()
            if (!this.countLoading && (this.totalCount === null || Date.now() - this.countUpdatedAt >= 30000)) {
                this.getTaskCount()
            }
            return this.getTaskList()
        },
        onPageLimitChange (val) {
            this.pagination.limit = Number(val)
            return this.onPageChange(1)
        }
    }
}
