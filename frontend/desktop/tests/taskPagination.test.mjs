import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import test from 'node:test'
import Vue from 'vue'

const source = await readFile(new URL('../src/pages/task/TaskList/pagination.js', import.meta.url), 'utf8')
const script = source.replace("import CancelRequest from '@/api/cancelRequest.js'", 'class CancelRequest {}')
const { default: pagination } = await import('data:text/javascript;base64,' + Buffer.from(script).toString('base64'))

function deferred () {
    let resolve
    const promise = new Promise(done => { resolve = done })
    return { resolve, promise }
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
            setListHaveChild (rows) { return rows },
            getExecuteStatus () {},
            updateUrl () {},
            setTaskListData (list) { this.rows = list }
        }
    })
    return { vm, counts, requests }
}

test('slow count never blocks paging, lookahead does not skip or display a row', async () => {
    const { vm, counts, requests } = setup()
    await vm.reloadTasks()
    assert.deepEqual(vm.pageInfo, { count: 16, exact: false })
    assert.equal(vm.listLoading, false)
    assert.equal(vm.rows.length, 15)
    await vm.onPageChange(2)
    assert.equal(vm.rows[0].id, 16)
    assert.deepEqual(requests[1], { limit: 16, offset: 15, without_count: true })
    assert.equal(counts.length, 1)
    counts[0].resolve({ count: 1531 })
    await Vue.nextTick()
    assert.deepEqual(vm.pageInfo, { count: 1531, exact: true })
    await vm.onPageLimitChange(100)
    assert.equal(requests[2].limit, 101)
    assert.equal(vm.rows.length, 100)
    assert.equal(vm.pagination.current, 1)
    assert.equal(counts.length, 1)
    vm.countExpiresAt -= 31000
    await vm.onPageChange(2)
    assert.equal(counts.length, 2)
})

test('ignore late count after filter change and force refresh on deletion', async () => {
    const { vm, counts } = setup()
    await vm.reloadTasks()
    await vm.reloadTasks(true)
    assert.deepEqual(counts.map(c => c.params.count_cache), ['use', 'refresh'])
    counts[1].resolve({ count: 123 })
    counts[0].resolve({ count: 999 })
    await Vue.nextTick()
    assert.equal(vm.pageInfo.count, 123)
})

test('returning from the last page cannot resurrect a stale extra page', async () => {
    const { vm, counts } = setup(30)
    await vm.reloadTasks()
    counts[0].resolve({ count: 31 })
    await Vue.nextTick()
    await vm.onPageChange(2)
    assert.deepEqual(vm.pageInfo, { count: 30, exact: true })
    assert.equal(counts[1].params.count_cache, 'refresh')
    await vm.onPageChange(1)
    assert.deepEqual(vm.pageInfo, { count: 30, exact: true })
    assert.equal(counts.length, 2)
})

test('late stale count is corrected even when the refresh still disagrees', async () => {
    const { vm, counts } = setup(30)
    await vm.reloadTasks()
    await vm.onPageChange(2)
    counts[0].resolve({ count: 31 })
    await Vue.nextTick()
    assert.equal(counts[1].params.count_cache, 'refresh')
    counts[1].resolve({ count: 31 })
    await Vue.nextTick()
    await vm.onPageChange(1)
    assert.equal(counts.length, 2)
    assert.deepEqual(vm.pageInfo, { count: 30, exact: true })
})

test('going back before the slow count returns preserves last page evidence', async () => {
    const { vm, counts } = setup(30)
    await vm.reloadTasks()
    await vm.onPageChange(2)
    await vm.onPageChange(1)
    counts[0].resolve({ count: 31 })
    await Vue.nextTick()
    assert.deepEqual(vm.pageInfo, { count: 30, exact: true })
    assert.equal(counts[1].params.count_cache, 'refresh')
    counts[1].resolve({ count: 30 })
    await Vue.nextTick()
    assert.equal(vm.pageInfo.count, 30)
})

test('under-count triggers one refresh and keeps the next page available', async () => {
    const { vm, counts } = setup(31)
    await vm.reloadTasks()
    counts[0].resolve({ count: 30 })
    await Vue.nextTick()
    await vm.onPageChange(2)
    assert.deepEqual(vm.pageInfo, { count: 31, exact: false })
    assert.equal(counts[1].params.count_cache, 'refresh')
    counts[1].resolve({ count: 31 })
    await Vue.nextTick()
    assert.deepEqual(vm.pageInfo, { count: 31, exact: true })
    await vm.onPageChange(3)
    assert.equal(vm.rows[0].id, 31)
    assert.equal(counts.length, 2)
})

test('empty last page recovers, and a far out-of-range link has bounded retries', async () => {
    const { vm, counts, requests } = setup(30)
    await vm.reloadTasks()
    counts[0].resolve({ count: 31 })
    await Vue.nextTick()
    await vm.onPageChange(3)
    assert.equal(vm.pagination.current, 2)
    assert.equal(vm.rows[0].id, 16)
    assert.deepEqual(vm.pageInfo, { count: 30, exact: true })
    assert.equal(counts[1].params.count_cache, 'refresh')
    await vm.onPageChange(100)
    assert.equal(vm.pagination.current, 1)
    assert.deepEqual(requests.slice(-3).map(r => r.offset), [1485, 1470, 0])
    assert.equal(vm.rows[0].id, 1)
})

test('cache reuse is limited by the remaining Redis lifetime', async () => {
    const { vm, counts } = setup()
    await vm.reloadTasks()
    counts[0].resolve({ count: 1531, cache_ttl_ms: 0 })
    await Vue.nextTick()
    await vm.onPageChange(2)
    assert.equal(counts.length, 2)
})

test('failed filter clears old actions and rows, retry loads the new selection', async t => {
    t.mock.method(console, 'warn', () => {})
    const { vm, counts } = setup()
    await vm.reloadTasks()
    vm.executeStatus = { 1: { text: 'created' } }
    vm.loadTaskList = async () => { throw new Error('timeout') }
    const pending = vm.reloadTasks()
    assert.equal(vm.rows.length, 0)
    assert.deepEqual(vm.executeStatus, {})
    await pending
    counts[1].resolve({ count: 500 })
    await Vue.nextTick()
    assert.equal(vm.listFailed, true)
    assert.equal(vm.pageInfo.count, 0)
    vm.loadTaskList = () => ({ results: [{ id: 501 }] })
    await vm.reloadTasks(true)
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
    vm.loadTaskCount = async () => { throw new Error('cancelled') }
    await vm.reloadTasks()
    vm.loadTaskCount = load
    await vm.onPageChange(2)
    assert.equal(vm.rows[0].id, 16)
    assert.equal(counts.length, 1)
})

test('a failed page request keeps the last successful page and rows', async t => {
    const { vm } = setup()
    await vm.reloadTasks()
    await vm.onPageChange(2)
    t.mock.method(console, 'warn', () => {})
    vm.loadTaskList = async () => { throw new Error('timeout') }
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
