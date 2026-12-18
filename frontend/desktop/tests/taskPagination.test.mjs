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
    vm.countUpdatedAt -= 31000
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

test('list overrides stale counts on both sides of a page boundary', async () => {
    const { vm } = setup(30)
    await vm.reloadTasks()
    vm.totalCount = 15
    assert.deepEqual(vm.pageInfo, { count: 16, exact: false })
    vm.totalCount = 31
    await vm.onPageChange(2)
    assert.deepEqual(vm.pageInfo, { count: 30, exact: true })
    await vm.onPageChange(3)
    assert.equal(vm.pageInfo.exact, false)
    assert.equal(vm.rows.length, 0)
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
    const warn = console.warn
    t.after(() => { console.warn = warn })
    console.warn = () => {}
    vm.loadTaskList = async () => { throw new Error('timeout') }
    await vm.onPageLimitChange(50)
    assert.equal(vm.pagination.current, 2)
    assert.equal(vm.pagination.limit, 15)
    assert.equal(vm.rows[0].id, 16)
    assert.equal(vm.listLoading, false)
})
