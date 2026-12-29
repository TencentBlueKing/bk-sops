import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import { runInNewContext } from 'node:vm'

const read = file => readFileSync(new URL('../src/pages/task/TaskExecute/ExecuteInfo/' + file, import.meta.url), 'utf8')
const source = read('index.vue')
const watcher = source.match(/realTimeState: \{\s*(handler \(val, oldVal\) \{[\s\S]*?^ {16}\})/m)[1]
const load = source.match(/async loadNodeInfo \([\s\S]*?^ {12}\}/m)[0]
const schedule = source.match(/schedulePreviewRefresh \([\s\S]*?^ {12}\}/m)[0]
const stream = readFileSync(new URL('../src/utils/outputStream.js', import.meta.url), 'utf8')
const { previewRefreshDelay } = await import(`data:text/javascript;base64,${Buffer.from(stream).toString('base64')}`)
const child = read('components/NodeExecuteInfo/index.vue')
const init = child.match(/async initLoad \([\s\S]*?^ {12}\}/m)[0]
const historyRecord = child.match(/isHistoryRecord \([\s\S]*?^ {12}\}/m)[0]
const isHistoryRecord = runInNewContext(`({${historyRecord}}).isHistoryRecord`)
const methods = runInNewContext(`({${watcher},${load},${init}})`, {
    previewExecutionChanged: () => true, clearTimeout, console: { warn: assert.fail }, OUTPUT_STREAM_PROTOCOL: 'stream'
})

for (const component of ['sleep_timer', 'subprocess_plugin']) {
    for (const state of ['FINISHED', 'FAILED']) {
        test(`${component} refreshes the latest result once on ${state}`, async () => {
            const requests = []
            let pending
            const ctx = {
                ...methods,
                loadNodeInfo (latest) {
                    pending = methods.loadNodeInfo.call(this, latest)
                },
                nodeDetailConfig: { node_id: 'a', component_code: component },
                followLatestLoop: true, nodeDetailRequest: 0, theExecuteTime: 1,
                executeInfo: { state: 'RUNNING' },
                async getTaskNodeDetail (config, loop) {
                    requests.push(loop)
                    return { state, loop: 2, finish_time: '23:04:42' }
                },
                schedulePreviewRefresh () {}
            }
            const current = { id: 'a', state }
            ctx.handler(current, { id: 'a', state: 'RUNNING' })
            ctx.handler(current, current)
            await pending
            assert.deepEqual(requests, [undefined])
            assert.equal(ctx.executeInfo.state, state)
            assert.equal(ctx.executeInfo.finish_time, '23:04:42')
        })
    }
}

function setupRefresh (state = 'FINISHED') {
    const timers = []
    const ctx = {
        ...methods,
        ...runInNewContext(`({${schedule}})`, {
            previewRefreshDelay,
            setTimeout: (run, delay) => timers.push({ run, delay })
        }),
        nodeDetailConfig: { node_id: 'a', component_code: 'subprocess_plugin' },
        nodeDetailRequest: 0, followLatestLoop: true, canRefreshPreview: false,
        realTimeState: { id: 'a', state },
        $refs: { nodeExecuteInfo: { isHistoryRecord: false } },
        getTaskNodeDetail: async () => ({ id: 'a', state: 'RUNNING' })
    }
    return { ctx, timers }
}

for (const state of ['FINISHED', 'FAILED']) {
    test(`rechecks stale detail without a second transition to ${state}`, async () => {
        const { ctx, timers } = setupRefresh(state)
        await ctx.loadNodeInfo(true)
        assert.deepEqual(timers.map(t => t.delay), [1000])
        ctx.getTaskNodeDetail = async () => ({ id: 'a', state, finish_time: '00:24:33' })
        await timers.shift().run()
        assert.equal(ctx.executeInfo.finish_time, '00:24:33')
        assert.equal(timers.length, 0)
    })
}

test('bounds stale detail retries and leaves stream retry timing unchanged', async () => {
    for (const enabled of [false, true]) {
        const { ctx, timers } = setupRefresh()
        ctx.canRefreshPreview = enabled
        ctx.getTaskNodeDetail = async () => ({ id: 'a', state: 'RUNNING', output_stream_enabled: enabled })
        await ctx.loadNodeInfo(true)
        for (const delay of [1000, 2000, 4000]) {
            const timer = timers.shift()
            assert.equal(timer.delay, delay)
            await timer.run()
        }
        assert.equal(timers.length, 0)
    }
})

test('drops pending checks on stale requests, navigation, history selection or resumed execution', async () => {
    for (const change of [
        ctx => { ctx.nodeDetailRequest++ },
        ctx => { ctx.nodeDetailConfig.node_id = 'b' },
        ctx => { ctx.followLatestLoop = false },
        ctx => { ctx.$refs.nodeExecuteInfo.isHistoryRecord = true },
        ctx => { ctx.realTimeState.state = 'RUNNING' }
    ]) {
        const { ctx, timers } = setupRefresh()
        await ctx.loadNodeInfo(true)
        change(ctx)
        ctx.loadNodeInfo = assert.fail
        timers.shift().run()
    }
})

test('preserves historical loops and ignores other nodes without duplicating stream refreshes', () => {
    const calls = []
    const ctx = { ...methods, nodeDetailConfig: { node_id: 'a' }, followLatestLoop: false, loadNodeInfo: flag => calls.push(flag) }
    const finished = { id: 'a', state: 'FINISHED' }
    ctx.handler(finished, { id: 'a', state: 'RUNNING' })
    ctx.followLatestLoop = true
    ctx.handler(finished, { id: 'b', state: 'RUNNING' })
    assert.equal(calls.length, 0)
    ctx.canRefreshPreview = true
    ctx.handler(finished, { id: 'a', state: 'RUNNING' })
    assert.deepEqual(calls, [true])
})

test('keeps the selected retry in the same loop and follows a new loop', async () => {
    const history = { history_id: 7 }
    const ctx = {
        ...methods, followLatestLoop: true, recordRequest: 0, theExecuteTime: 1, theExecuteRecord: 1,
        historyInfo: [history, {}], executeRecord: history, $emit () {},
        get isHistoryRecord () { return isHistoryRecord.call(this) },
        getExecuteRecord: async record => record,
        executeInfo: { loop: 1, histories: [history] }
    }
    await ctx.initLoad()
    assert.equal(ctx.executeRecord, history)
    ctx.executeInfo = { loop: 2 }
    await ctx.initLoad()
    assert.equal(ctx.theExecuteTime, 2)
    assert.equal(ctx.executeRecord, ctx.executeInfo)
    assert.equal(ctx.isHistoryRecord, false)
})
