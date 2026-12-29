import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import { runInNewContext } from 'node:vm'

const read = file => readFileSync(new URL('../src/pages/task/TaskExecute/ExecuteInfo/' + file, import.meta.url), 'utf8')
const source = read('index.vue')
const watcher = source.match(/realTimeState: \{\s*(handler \(val, oldVal\) \{[\s\S]*?^ {16}\})/m)[1]
const load = source.match(/async loadNodeInfo \([\s\S]*?^ {12}\}/m)[0]
const init = read('components/NodeExecuteInfo/index.vue').match(/async initLoad \([\s\S]*?^ {12}\}/m)[0]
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
        getExecuteRecord: async record => record,
        executeInfo: { loop: 1, histories: [history] }
    }
    await ctx.initLoad()
    assert.equal(ctx.executeRecord, history)
    ctx.executeInfo = { loop: 2 }
    await ctx.initLoad()
    assert.equal(ctx.theExecuteTime, 2)
    assert.equal(ctx.executeRecord, ctx.executeInfo)
})
