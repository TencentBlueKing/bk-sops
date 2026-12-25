import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import test, { before } from 'node:test'
import Vue from 'vue'

let pagination
before(async () => {
    const source = await readFile(new URL('../src/pages/task/TaskList/pagination.js', import.meta.url), 'utf8')
    const script = source.replace("import CancelRequest from '@/api/cancelRequest.js'", 'class CancelRequest {}')
    const module = await import('data:text/javascript;base64,' + Buffer.from(script).toString('base64'))
    pagination = module.default
})

function deferred () {
    let complete
    const promise = new Promise(resolve => {
        complete = resolve
    })
    return { resolve: complete, promise }
}

function setup (size = 1531) {
    const counts = []
    const requests = []
    const vm = new Vue({
        mixins: [pagination],
        data: { pagination: { limit: 15, current: 1 }, initOpenTask: [] },
        methods: {
            getQuery () {
                const { limit, current } = this.pagination
                return { limit, offset: (current - 1) * limit }
            },
            loadTaskList ({ params }) {
                requests.push(params)
                const { limit, offset } = params
                return { results: Array.from({ length: Math.min(size - offset, limit) }, (_, i) => ({ id: offset + i + 1 })) }
            },
            loadTaskCount ({ params }) {
                const request = deferred()
                counts.push({ ...request, params })
                return request.promise
            },
            setListHaveChild (rows) {
                return rows
            },
            getExecuteStatus () {},
            updateUrl () {},
            setTaskListData (list) {
                this.rows = list
            }
        }
    })
    return { vm, counts, requests }
}

test('first five pages are clickable before total, list never waits for preview or total', async () => {
    const { vm, counts, requests } = setup()
    await vm.reloadTasks()
    assert.deepEqual(vm.pageInfo, { count: 16, exact: false })
    assert.equal(vm.rows.length, 15)
    assert.equal(vm.listLoading, false)
    assert.equal(counts[0].params.count_mode, 'preview')
    counts[0].resolve({ minimum: 76 })
    await Vue.nextTick()
    assert.deepEqual(vm.pageInfo, { count: 75, exact: false })
    assert.equal(counts[1].params.count_mode, 'total')
    for (const page of [2, 3, 5]) {
        await vm.onPageChange(page)
        assert.equal(vm.rows[0].id, 15 * (page - 1) + 1)
        assert.equal(vm.rows.length, 15)
        assert.equal(vm.countLoading, true)
        assert.equal(vm.listLoading, false)
    }
    assert.deepEqual(requests[1], { limit: 16, offset: 15, without_count: true })
    assert.deepEqual(vm.pageInfo, { count: 76, exact: false })
    counts[1].resolve({ count: 1531, cache_ttl_ms: 290000 })
    await Vue.nextTick()
    assert.deepEqual(vm.pageInfo, { count: 1531, exact: true })
    assert.equal(vm.pagination.current, 5)
    await vm.onPageChange(7)
    assert.equal(counts.length, 2)
    vm.countExpiresAt -= 300000
    await vm.onPageChange(8)
    assert.equal(counts[2].params.count_mode, 'total')
})

test('empty, partial or full single page skips both count requests', async () => {
    for (const size of [0, 1, 14, 15]) {
        const { vm, counts } = setup(size)
        await vm.reloadTasks()
        assert.deepEqual(vm.pageInfo, { count: size, exact: true })
        assert.equal(counts.length, 0)
    }
})

test('second through fifth pages use live preview and never request cached totals', async () => {
    for (const size of [16, 30, 32, 75]) {
        const { vm, counts } = setup(size)
        await vm.reloadTasks()
        counts[0].resolve({ count: size })
        await Vue.nextTick()
        assert.deepEqual(vm.pageInfo, { count: size, exact: true })
        await vm.onPageChange(Math.ceil(size / 15))
        assert.equal(vm.rows.at(-1).id, size)
        assert.equal(counts.length, 1)
    }
})

test('stale preview and stale total are ignored on tab switches', async () => {
    const { vm, counts } = setup()
    await vm.reloadTasks()
    await vm.reloadTasks()
    counts[0].resolve({ minimum: 76 })
    counts[1].resolve({ minimum: 76 })
    await Vue.nextTick()
    assert.equal(counts.length, 3)
    await vm.reloadTasks()
    counts[3].resolve({ count: 32 })
    counts[2].resolve({ count: 999 })
    await Vue.nextTick()
    assert.deepEqual(vm.pageInfo, { count: 32, exact: true })
})

test('real last page wins over a late total even after returning to page one', async () => {
    const { vm, counts } = setup(76)
    await vm.reloadTasks()
    counts[0].resolve({ minimum: 76 })
    await Vue.nextTick()
    await vm.onPageChange(5)
    await vm.onPageChange(6)
    await vm.onPageChange(1)
    counts[1].resolve({ count: 300 })
    await Vue.nextTick()
    assert.deepEqual(vm.pageInfo, { count: 76, exact: true })
    assert.equal(counts.length, 2)
})

test('a stale cached count cannot hide the first five pages or the next page', async () => {
    const { vm, counts } = setup()
    await vm.reloadTasks()
    counts[0].resolve({ minimum: 76 })
    await Vue.nextTick()
    counts[1].resolve({ count: 15, cache_ttl_ms: 290000 })
    await Vue.nextTick()
    assert.deepEqual(vm.pageInfo, { count: 75, exact: false })
    assert.equal(counts[2].params.count_mode, undefined)
    await vm.onPageChange(5)
    assert.deepEqual(vm.pageInfo, { count: 76, exact: false })
    counts[2].resolve({ count: 120 })
    await Vue.nextTick()
    assert.deepEqual(vm.pageInfo, { count: 120, exact: true })
    assert.equal(counts.length, 3)
})

test('changing page size starts a new preview and ignores the previous request', async () => {
    const { vm, counts, requests } = setup(501)
    await vm.reloadTasks()
    await vm.onPageLimitChange(100)
    assert.equal(requests[1].limit, 101)
    assert.equal(vm.rows.length, 100)
    counts[1].resolve({ minimum: 501 })
    counts[0].resolve({ count: 32 })
    await Vue.nextTick()
    assert.deepEqual(vm.pageInfo, { count: 500, exact: false })
    assert.equal(counts[2].params.limit, 100)
    counts[2].resolve({ count: 501, cache_ttl_ms: 0 })
    await Vue.nextTick()
    await vm.onPageChange(2)
    assert.equal(counts.length, 4)
})

test('deleted last page rolls back once, far out-of-range links recover on page one', async () => {
    const { vm, requests } = setup(30)
    await vm.onPageChange(3)
    assert.equal(vm.pagination.current, 2)
    assert.equal(vm.rows[0].id, 16)
    assert.deepEqual(vm.pageInfo, { count: 30, exact: true })
    await vm.onPageChange(100)
    assert.deepEqual(requests.slice(-3).map(r => r.offset), [1485, 1470, 0])
    assert.equal(vm.pagination.current, 1)
})

test('failed filter clears old actions and rows, retry loads the new selection', async t => {
    t.mock.method(console, 'warn', () => {})
    const { vm } = setup()
    await vm.reloadTasks()
    vm.executeStatus = { 1: { text: 'created' } }
    vm.loadTaskList = async () => {
        throw new Error('timeout')
    }
    const pending = vm.reloadTasks()
    assert.equal(vm.rows.length, 0)
    assert.deepEqual(vm.executeStatus, {})
    await pending
    await Vue.nextTick()
    assert.equal(vm.listFailed, true)
    assert.equal(vm.pageInfo.count, 0)
    vm.loadTaskList = () => ({ results: [{ id: 501 }] })
    await vm.reloadTasks()
    assert.equal(vm.listFailed, false)
    assert.deepEqual(vm.rows.map(row => row.id), [501])
})

test('old list cannot replace a new one, empty filter has no next page', async () => {
    const { vm } = setup(0)
    const old = deferred()
    const load = vm.loadTaskList
    vm.loadTaskList = () => old.promise
    const pending = vm.reloadTasks()
    vm.loadTaskList = load
    await vm.reloadTasks()
    old.resolve({ results: [{ id: 123 }] })
    await pending
    assert.deepEqual(vm.pageInfo, { count: 0, exact: true })
    assert.equal(vm.rows.length, 0)
})

test('failed count can be retried without blocking navigation', async () => {
    const { vm, counts } = setup()
    const load = vm.loadTaskCount
    vm.loadTaskCount = async () => {
        throw new Error('cancelled')
    }
    await vm.reloadTasks()
    vm.loadTaskCount = load
    await vm.onPageChange(2)
    assert.equal(vm.rows[0].id, 16)
    assert.equal(counts.length, 0)
    const retry = vm.getTaskCount()
    counts[0].resolve({ count: 31 })
    await retry
    assert.deepEqual(vm.pageInfo, { count: 31, exact: true })
})

test('a failed page request keeps the last successful page and rows', async t => {
    const { vm } = setup()
    await vm.reloadTasks()
    await vm.onPageChange(2)
    t.mock.method(console, 'warn', () => {})
    vm.loadTaskList = async () => {
        throw new Error('timeout')
    }
    const requested = []
    vm.updateUrl = () => requested.push([vm.pagination.current, vm.pagination.limit])
    await vm.onPageLimitChange(50)
    // bk-pagination synchronizes its internal limit and emits limit-change again.
    await vm.onPageLimitChange('15')
    assert.deepEqual(requested, [[1, 50], [2, 15]])
    assert.equal(vm.pagination.current, 2)
    assert.equal(vm.pagination.limit, 15)
    assert.equal(vm.rows[0].id, 16)
    assert.equal(vm.listLoading, false)
})

test('a slow full count failure keeps preview and manual retry restores the last page', async t => {
    t.mock.method(console, 'warn', () => {})
    const { vm, counts } = setup()
    const load = vm.loadTaskCount
    vm.loadTaskCount = async ({ params }) => {
        if (params.count_mode === 'preview') return { minimum: 76 }
        throw new Error('timeout')
    }
    await vm.reloadTasks()
    await Vue.nextTick()
    assert.equal(vm.countLoading, false)
    assert.deepEqual(vm.pageInfo, { count: 75, exact: false })
    vm.loadTaskCount = load
    await vm.onPageChange(3)
    assert.equal(counts.length, 0)
    const retry = vm.getTaskCount()
    counts[0].resolve({ minimum: 76 })
    await Vue.nextTick()
    counts[1].resolve({ count: 150000 })
    await retry
    assert.equal(vm.pagination.current, 3)
    assert.deepEqual(vm.pageInfo, { count: 150000, exact: true })
})

test('a late preview cannot replace a newly reached last page', async () => {
    const { vm, counts } = setup(16)
    await vm.reloadTasks()
    await vm.onPageChange(2)
    counts[0].resolve({ minimum: 76 })
    await Vue.nextTick()
    assert.deepEqual(vm.pageInfo, { count: 16, exact: true })
    assert.equal(counts.length, 1)
})

test('a new preview can shrink a previously large page range after expiry', async () => {
    const { vm, counts } = setup()
    await vm.reloadTasks()
    counts[0].resolve({ minimum: 76 })
    await Vue.nextTick()
    counts[1].resolve({ count: 500, cache_ttl_ms: 0 })
    await Vue.nextTick()
    await vm.onPageChange(2)
    counts[2].resolve({ count: 32 })
    await Vue.nextTick()
    assert.deepEqual(vm.pageInfo, { count: 32, exact: true })
})
