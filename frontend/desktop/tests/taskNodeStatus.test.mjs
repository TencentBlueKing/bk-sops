import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import { runInNewContext } from 'node:vm'

// 只加载组件方法，状态请求、画布和轮询均使用本地替身。
function methods (file, names) {
    const source = readFileSync(new URL(`../src/pages/task/TaskExecute/${file}`, import.meta.url), 'utf8')
    const code = names.map(name => {
        const match = source.match(new RegExp(`^ {12}(?:async )?${name} \\(\\) \\{[\\s\\S]*?^ {12}\\}`, 'm'))
        assert.ok(match, name)
        return match[0]
    })
    return runInNewContext(`({${code.join(',')}})`, {
        source: null,
        CancelToken: { source: () => ({}) },
        tools: { deepClone: value => JSON.parse(JSON.stringify(value)) },
        console: { log: assert.fail, warn: assert.fail }
    })
}

const operation = methods('TaskOperation.vue', ['loadTaskStatus', 'updateNodeInfo'])
const detail = methods('ExecuteInfo/index.vue', ['nodeStateMapping', 'loadSubprocessState'])

for (const [state, extra] of [['FINISHED', {}], ['FAILED', { auto_retry_infos: null }], ['REVOKED', {}]]) {
    test(`${state} without retry metadata still populates canvas and node details`, async () => {
        const task = {
            ...operation,
            instanceStatus: {},
            pipelineData: { activities: {} },
            getInstanceStatus: async () => ({ result: true, data: { state, children: { a: { id: 'a', state } }, ...extra } }),
            getTaskInstanceData: async () => ({}),
            setTaskNodeStatus (id, data) {
                this.node = data
            },
            setTaskStatusTimer () {},
            cancelTaskStatusTimer () {},
            modifyPageIcon () {},
            subprocessNodesState: {}
        }
        await task.loadTaskStatus()
        assert.equal(task.node.status, state)
        assert.deepEqual(Object.keys(task.node.auto_retry_info), [])
        assert.equal(detail.nodeStateMapping.call(task).a.state, state)
    })
}

test('subprocess retry metadata is mapped only to existing nodes', () => {
    const retry = { auto_retry_times: 1, max_auto_retry_times: 3 }
    const mapping = detail.nodeStateMapping.call({
        nodeDisplayStatus: { children: { a: { id: 'a', children: { b: { id: 'b' } } } } },
        subprocessNodesState: { sub: { children: { c: { id: 'c' } }, auto_retry_infos: { c: retry, missing: retry } } }
    })
    assert.deepEqual(Object.keys(mapping), ['a', 'b', 'c'])
    assert.equal(mapping.c.retryInfo, retry)
})

test('retry metadata is preserved on the corresponding node', () => {
    const retry = { auto_retry_times: 1, max_auto_retry_times: 3 }
    operation.updateNodeInfo.call({
        instanceStatus: { children: { a: {}, b: {} }, auto_retry_infos: { a: retry } },
        pipelineData: { activities: {} },
        setTaskNodeStatus (id, data) {
            if (id === 'a') assert.equal(data.auto_retry_info, retry)
            else assert.deepEqual(Object.keys(data.auto_retry_info), [])
        }
    })
})

test('empty main status and missing child metadata do not hide available subprocess nodes', async () => {
    const task = {
        nodeDisplayStatus: {},
        subprocessNodesState: {},
        subprocessTasks: { sub: { pollErrorTimes: 0 } },
        getBatchInstanceStatus: async () => ({
            result: true,
            data: { sub: { data: { state: 'FAILED', children: { a: { id: 'a' } }, auto_retry_infos: null } } }
        }),
        $set (obj, key, value) {
            obj[key] = value
        },
        setTaskStateTimer () {}
    }
    await detail.loadSubprocessState.call(task)
    assert.equal(task.subprocessTasks.sub.pollErrorTimes, 1)
    assert.equal(detail.nodeStateMapping.call(task).a.id, 'a')
})
