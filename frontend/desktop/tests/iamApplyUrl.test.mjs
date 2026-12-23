import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import test from 'node:test'

const source = await readFile(new URL('../src/utils/iamApplyUrl.js', import.meta.url), 'utf8')
const moduleUrl = `data:text/javascript;base64,${Buffer.from(source).toString('base64')}`
const {
    isValidIamApplyUrl,
    mergeIamPermissionData,
    normalizeIamApplyUrlError,
    normalizeIamApplyUrlResponse,
    openIamApplyUrl
} = await import(moduleUrl)

const permissionSource = await readFile(new URL('../src/mixins/permission.js', import.meta.url), 'utf8')
const { default: permission } = await import(
    `data:text/javascript;base64,${Buffer.from(
        permissionSource
            .replace("'@/utils/bus.js'", "'data:text/javascript,export default {}'")
            .replace("'@/utils/iamApplyUrl.js'", JSON.stringify(moduleUrl))
    ).toString('base64')}`
)
globalThis.window = { open () {} }

test('normalizes a successful IAM apply URL', () => {
    assert.deepEqual(
        normalizeIamApplyUrlResponse(
            { result: true, data: { url: 'https://iam.example.com/apply?id=1' } },
            'fallback'
        ),
        { url: 'https://iam.example.com/apply?id=1', error: '' }
    )
})

test('rejects failed or malformed IAM apply URLs with request ID', () => {
    assert.deepEqual(
        normalizeIamApplyUrlResponse(
            { result: true, data: { url: 'javascript:alert(1)' }, request_id: 'req-1' },
            'invalid URL'
        ),
        { url: '', error: 'invalid URL (trace-id: req-1)' }
    )
    assert.equal(isValidIamApplyUrl('https://'), false)
    assert.equal(isValidIamApplyUrl('about:blank'), false)
})

test('normalizes both direct and Axios-style error payloads', () => {
    assert.equal(normalizeIamApplyUrlError({ data: { trace_id: 'trace-1' } }, 'failed'), 'failed (trace-id: trace-1)')
    assert.equal(
        normalizeIamApplyUrlError({ response: { data: { request_id: 'req-2' } } }, 'failed'),
        'failed (trace-id: req-2)'
    )
})

test('opens only HTTP(S) URLs', (t) => {
    const open = t.mock.method(globalThis.window, 'open')
    assert.equal(openIamApplyUrl('about:blank'), false)
    assert.equal(openIamApplyUrl('https://iam.example.com/apply'), true)
    assert.deepEqual(open.mock.calls.map(call => call.arguments), [['https://iam.example.com/apply', '_blank', 'noopener']])
})

test('business application opens a tab before requesting an unscoped project permission URL', async (t) => {
    const tab = { opener: {}, location: { replace: t.mock.fn() } }
    const open = t.mock.method(globalThis.window, 'open', () => tab)
    let resolve
    const response = new Promise(resolveResponse => { resolve = resolveResponse })
    const dispatch = t.mock.fn(() => {
        assert.equal(open.mock.callCount(), 1)
        assert.equal(tab.opener, null)
        return response
    })
    const context = { $store: { dispatch }, $t: text => text, $bkMessage: t.mock.fn() }

    const applying = permission.methods.applyForBusinessPermission.call(context)
    assert.deepEqual(open.mock.calls[0].arguments, ['about:blank', '_blank'])
    assert.deepEqual(dispatch.mock.calls[0].arguments, ['getIamUrl', { actions: [{ id: 'project_view' }] }])
    assert.equal(tab.location.replace.mock.callCount(), 0)
    resolve({ result: true, data: { url: 'https://iam.example.com/apply' } })
    await applying
    assert.deepEqual(tab.location.replace.mock.calls[0].arguments, ['https://iam.example.com/apply'])
    assert.equal(context.$bkMessage.mock.callCount(), 0)
})

test('business application reports blocked windows and closes the tab when IAM fails', async (t) => {
    const tab = { close: t.mock.fn(), location: { replace: t.mock.fn() } }
    const open = t.mock.method(globalThis.window, 'open', () => null)
    const dispatch = t.mock.fn(async () => {
        throw Object.assign(new Error('IAM unavailable'), { data: { code: 503, msg: { request_id: 'req-3' } } })
    })
    const context = { $store: { dispatch }, $t: text => text, $bkMessage: t.mock.fn() }

    await permission.methods.applyForBusinessPermission.call(context)
    assert.equal(dispatch.mock.callCount(), 0)
    assert.match(context.$bkMessage.mock.calls[0].arguments[0].message, /浏览器拦截/)

    open.mock.mockImplementation(() => tab)
    await permission.methods.applyForBusinessPermission.call(context)
    assert.equal(tab.close.mock.callCount(), 1)
    assert.equal(tab.location.replace.mock.callCount(), 0)
    assert.match(context.$bkMessage.mock.calls[1].arguments[0].message, /trace-id: req-3/)
})

test('merges distinct JOB actions and resource instances without mutating the current popup', () => {
    const current = {
        system_id: 'bk_job',
        actions: [{ id: 'access_business', related_resource_types: [{
            system_id: 'bk_cmdb', type: 'biz',
            instances: [[{ type: 'biz', id: '9' }]]
        }] }]
    }
    const incoming = {
        system_id: 'bk_job',
        actions: [
            { id: 'access_business', related_resource_types: [{
                system_id: 'bk_cmdb', type: 'biz',
                instances: [[{ type: 'biz', id: '9' }], [{ type: 'biz', id: '10' }]]
            }] },
            { id: 'manage_script', related_resource_types: [{
                system_id: 'bk_job', type: 'script',
                instances: [[{ type: 'biz', id: '9' }, { type: 'script', id: '123' }]]
            }] }
        ]
    }

    const merged = mergeIamPermissionData(current, incoming)
    assert.deepEqual(merged.actions.map(action => action.id), ['access_business', 'manage_script'])
    assert.equal(merged.actions[0].related_resource_types[0].instances.length, 2)
    assert.equal(current.actions[0].related_resource_types[0].instances.length, 1)
    assert.equal(mergeIamPermissionData(merged, incoming), merged)
})

test('keeps unrelated systems out of the current permission popup', () => {
    const current = { system_id: 'bk_job', actions: [] }
    assert.equal(mergeIamPermissionData(current, { system_id: 'bk_sops', actions: [] }), current)
})
