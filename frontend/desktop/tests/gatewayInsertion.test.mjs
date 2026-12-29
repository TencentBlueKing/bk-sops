import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import { runInNewContext } from 'node:vm'

const source = readFileSync(new URL('../src/components/common/TemplateCanvas/index.vue', import.meta.url), 'utf8')
const methods = ['handleDraggerNodeToLine', 'updateConnector'].map(name =>
    source.match(new RegExp(`^ {12}${name} .*?\\{[\\s\\S]*?^ {12}\\}`, 'm'))[0])
const canvas = runInNewContext(`({${methods.join(',')}})`, {
    tools: { deepClone: structuredClone },
    document: { querySelector: () => ({ querySelectorAll: () => [] }) }
})

function insert (targets, type = 'convergegateway') {
    const lines = targets.map((id, i) => ({ source: { id: 'n' + i }, target: { id } }))
    const drawn = []
    const added = []
    const removed = []
    const edge = line => line.source.id + '>' + line.target.id
    canvas.handleDraggerNodeToLine.call({
        ...canvas,
        canvasData: { locations: [], lines },
        matchLines: { ...lines },
        $store: { state: { template: { gateways: {} } } },
        $refs: { jsFlow: {
            setNodePosition () {},
            removeConnector: line => removed.push(edge(line)),
            createConnector: line => drawn.push(edge(line))
        } },
        $emit (event, action, line) {
            if (event === 'onLineChange') added.push(edge(line))
        },
        $nextTick: fn => fn()
    }, { id: 'g', type })
    assert.deepEqual(drawn, added)
    assert.deepEqual(removed, type === 'tasknode' && targets.length > 1 ? [] : lines.map(edge))
    return drawn.sort()
}

test('converging branches draw and emit a shared exit only once', () => {
    assert.deepEqual(insert(['end', 'end']), ['g>end', 'n0>g', 'n1>g'])
})

test('distinct targets and single-line insertion keep their connectors', () => {
    assert.deepEqual(insert(['a', 'b']), ['g>a', 'g>b', 'n0>g', 'n1>g'])
    assert.deepEqual(insert(['end'], 'tasknode'), ['g>end', 'n0>g'])
    assert.deepEqual(insert(['end', 'end'], 'tasknode'), [])
})
