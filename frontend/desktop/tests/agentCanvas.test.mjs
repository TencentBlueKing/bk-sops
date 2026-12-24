import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import test from 'node:test'

const source = await readFile(new URL('../src/utils/checkDataType.js', import.meta.url), 'utf8')
const { formatCanvasData } = await import(`data:text/javascript;base64,${Buffer.from(source).toString('base64')}`)

test('marks only remote plugins with the AIDev input schema without changing the pipeline', () => {
    const data = { command: {}, input: {}, session_code: {}, chat_history: {}, context: {}, execute_kwargs: {} }
    const activities = {
        agent: { component: { code: 'remote_plugin', data } },
        ordinary: { component: { code: 'remote_plugin', data: { input: {}, output_stream: {} } } },
        builtin: { component: { code: 'custom', data } }
    }
    const location = Object.keys(activities).map(id => ({ id, type: 'tasknode' }))
    location.push({ id: 'end', type: 'endpoint' })
    const pipeline = { activities, location, gateways: {}, line: [] }
    const before = structuredClone(pipeline)
    const { locations } = formatCanvasData('select', pipeline)
    assert.deepEqual(locations.filter(item => item.isAgent).map(item => item.id), ['agent'])
    assert.deepEqual(pipeline, before)
})

test('execution keeps node state and gateway conditions without changing preview defaults', () => {
    const fallback = { flow_id: 'skip' }
    const pipeline = {
        activities: { node: { component: { code: 'remote_plugin', data: {} } } },
        location: [{ type: 'tasknode', id: 'node', status: 'RUNNING' }],
        gateways: { gate: { id: 'gate', conditions: { run: {} }, default_condition: fallback } },
        line: []
    }
    const before = structuredClone(pipeline)
    const { locations, branchConditions } = formatCanvasData('execute', pipeline)
    assert.deepEqual(locations[0], {
        ...pipeline.location[0], mode: 'execute', code: 'remote_plugin', isAgent: false, checked: true, ready: true
    })
    assert.deepEqual(branchConditions.gate, { run: {}, skip: fallback })
    const [preview] = formatCanvasData('preview', pipeline).locations
    assert.equal(preview.status, '')
    assert.equal(preview.ready, undefined)
    assert.deepEqual(pipeline, before)
})
