import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import test from 'node:test'

const source = await readFile(new URL('../src/pages/template/TemplateEdit/subflowPreviewScope.js', import.meta.url), 'utf8')
const { subflowPreviewScope, selectSubflowForms } = await import(`data:text/javascript;base64,${Buffer.from(source).toString('base64')}`)

test('common flow management never reuses the previous project', () => {
    const route = { name: 'commonTemplatePanel', params: { type: 'edit' } }
    assert.deepEqual(subflowPreviewScope(route, true), { template_source: 'common' })
})

test('business routes keep the actual project for common and project children', () => {
    const route = { name: 'templatePanel', params: { project_id: '42' } }
    assert.deepEqual(subflowPreviewScope(route, true), { template_source: 'common', project_id: '42' })
    assert.deepEqual(subflowPreviewScope(route, false), { project_id: '42' })
    const common = { name: 'projectCommonTemplatePanel', params: { project_id: '43' } }
    assert.deepEqual(subflowPreviewScope(common, true), { template_source: 'common', project_id: '43' })
})

test('batch updates match both versions by source and scheme selection', () => {
    const common = { template_source: 'common', scheme_id_list: [8] }
    const current = { ...common, version: 'v1', is_current: false }
    const latest = { ...common, version: 'v2', is_current: true }
    const forms = [
        { ...current, template_source: 'project' },
        { ...latest, scheme_id_list: [9] },
        current,
        latest
    ]
    assert.deepEqual(selectSubflowForms(forms, { ...common, version: 'v1' }), { current, latest })
    assert.deepEqual(selectSubflowForms(forms, { ...common, version: '' }), { current: latest, latest })
})
