import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import { runInNewContext } from 'node:vm'

const source = readFileSync(new URL('../src/components/common/TemplateCanvas/index.vue', import.meta.url), 'utf8')
const methods = ['onOverlayClick', 'branchConditionEditHandler'].map(name =>
    source.match(new RegExp(`^ {12}${name} .*?\\{[\\s\\S]*?^ {12}\\}`, 'm'))[0])
const canvas = runInNewContext(`({${methods.join(',')}})`)

function setup (mode = 'execute') {
    const events = []
    const flow = {}
    const vm = {
        ...canvas,
        $refs: { jsFlow: flow },
        canvasData: { locations: [{ mode }], branchConditions: { gateway: { line: { name: '循环结束' } } } },
        editable: mode === 'edit',
        $emit (name) { events.push(name) }
    }
    function click (dx, dy, detail = 1) {
        flow.mouseDownPos = { x: 884, y: 270 }
        vm.onOverlayClick({ id: 'conditionline' }, {
            pageX: 884 + dx, pageY: 270 + dy, detail,
            target: { dataset: { nodeid: 'gateway', lineid: 'line' }, classList: { contains: () => true } },
            stopPropagation () {}
        })
    }
    return { vm, click, events }
}

test('panning from a condition label does not open execution details or swallow the next click', () => {
    const { click, events } = setup()
    click(0, -68)
    click(-50, 0)
    click(110, 32)
    assert.deepEqual(events, [])
    click(0, 0)
    assert.deepEqual(events, ['onConditionClick'])
})

test('execution clicks tolerate 16px per axis and ignore stale coordinates for keyboard clicks', () => {
    const { click, events } = setup()
    click(16, -16)
    click(17, 0)
    click(0, -17)
    click(-884, -270, 0)
    assert.deepEqual(events, ['onConditionClick', 'onConditionClick'])
})

test('template view and edit keep the existing label drag guard', () => {
    for (const mode of ['view', 'edit']) {
        const { vm, click, events } = setup(mode)
        vm.labelDrag = true
        click(50, 0)
        assert.deepEqual(events, [])
        assert.equal(vm.labelDrag, false)
        click(0, 0)
        assert.deepEqual(events, mode === 'edit' ? ['onConditionClick', 'templateDataChanged'] : ['onConditionClick'])
    }
})
