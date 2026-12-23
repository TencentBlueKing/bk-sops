import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import test from 'node:test'

const source = await readFile(new URL('../src/pages/template/TemplateEdit/subflowPreviewScope.js', import.meta.url), 'utf8')
const { subflowPreviewScope } = await import(`data:text/javascript;base64,${Buffer.from(source).toString('base64')}`)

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
