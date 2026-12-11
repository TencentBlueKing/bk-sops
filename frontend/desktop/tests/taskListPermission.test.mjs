import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import test from 'node:test'
import { runInNewContext } from 'node:vm'
import axios from 'axios'

function readSource (path) {
    return readFile(new URL(path, import.meta.url), 'utf8')
}

const [apiSource, storeSource, mixinSource] = await Promise.all([
    readSource('../src/api/index.js'),
    readSource('../src/store/modules/task.js'),
    readSource('../src/mixins/task.js')
])

function loadModule (source, context) {
    return runInNewContext(source.replace(/^import .*$/gm, '').replace(/^export default (.*)$/m, '$1'), context)
}

function createTaskList () {
    const requestedIds = []
    const prompts = []
    const client = axios.create({
        adapter: async config => {
            const instanceId = config.params?.instance_id
            requestedIds.push(instanceId)
            if (instanceId === 1981) {
                return { config, status: 200, data: { result: true, data: { state: 'RUNNING' } } }
            }
            const action = instanceId ? 'task_view' : 'project_view'
            throw { response: { config, status: 499, data: { permission: { actions: [{ id: action }] } } } }
        }
    })
    client.isCancel = axios.isCancel
    loadModule(apiSource, {
        axios: client,
        window: { APP_CODE: 'bk_sops', SITE_URL: '/' },
        bus: { $emit: (...args) => prompts.push(args) },
        console: { log () {} },
        setJqueryAjaxConfig () {},
        generateTraceId: () => 'test-trace'
    })
    const store = loadModule(storeSource, { axios: client })
    const mixin = loadModule(mixinSource, {
        mapActions: () => ({}),
        i18n: { t: text => text }
    })
    const list = {
        ...mixin.methods,
        executeStatus: {},
        getTaskStatus: data => store.actions.getTaskStatus({}, data)
    }
    return { list, requestedIds, prompts, client }
}

const loadStatus = { showPermissionPrompt: false }
const runningTask = (id, authActions) => ({ id, project: { id: 1 }, is_started: true, auth_actions: authActions })
const settleRequests = () => new Promise(resolve => setImmediate(resolve))

test('task list skips background requests for rows without task_view', async () => {
    const { list, requestedIds, prompts } = createTaskList()
    list.getExecuteStatus('executeStatus', [
        runningTask(1970, []),
        { ...runningTask(1980, ['task_view']), is_finished: true },
        runningTask(1981, ['task_view'])
    ], loadStatus)
    await settleRequests()

    assert.deepEqual(requestedIds, [1981])
    assert.equal(list.executeStatus[1970].text, '无权限访问')
    assert.equal(list.executeStatus[1980].text, '完成')
    assert.equal(list.executeStatus[1981].text, '执行中')
    assert.deepEqual(prompts, [])
})

test('a background 499 is shown on the affected row without covering the task list', async () => {
    const { list, requestedIds, prompts } = createTaskList()
    list.getExecuteStatus('executeStatus', [
        runningTask(1970, ['task_view']),
        runningTask(1981, ['task_view'])
    ], loadStatus)
    await settleRequests()

    assert.deepEqual(requestedIds, [1970, 1981])
    assert.equal(list.executeStatus[1970].text, '无权限访问')
    assert.equal(list.executeStatus[1981].text, '执行中')
    assert.deepEqual(prompts, [])
})

test('an explicit task or project permission error still opens the existing permission page', async () => {
    const { list, client, prompts } = createTaskList()
    await assert.rejects(list.getTaskStatus({ instance_id: 1970, project_id: 1 }), { status: 499 })
    await assert.rejects(client.get('api/v3/taskflow/', { params: { project__id: 1 } }), { status: 499 })
    assert.deepEqual(prompts.map(([event, visible, scope, permission]) => [event, visible, scope, permission.actions[0].id]), [
        ['togglePermissionApplyPage', true, 'other', 'task_view'],
        ['togglePermissionApplyPage', true, 'project', 'project_view']
    ])
})
