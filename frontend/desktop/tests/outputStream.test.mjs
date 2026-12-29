import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import test from 'node:test'

const source = await readFile(new URL('../src/utils/outputStream.js', import.meta.url), 'utf8')
const { default: OutputStream, latestOutputLine, previewExecutionChanged, previewOutputConfig, previewRefreshDelay } = await import(`data:text/javascript;base64,${Buffer.from(source).toString('base64')}`)

function setup (t, outputAliases) {
    globalThis.window = { SITE_URL: '/' }
    globalThis.EventSource = class {
        constructor (url) { this.url = url }
        addEventListener (name, listener) { this[name] = listener }
        close () {}
        emit (name, data, lastEventId = '') { this[name]({ data: JSON.stringify(data), lastEventId }) }
    }
    const timers = []
    t.mock.method(globalThis, 'setTimeout', (run, delay) => timers.push({ run, delay }))
    const stream = new OutputStream({ url: 'preview?loop=1', outputAliases, onChange () {} })
    stream.open()
    t.after(() => {
        stream.close()
        delete globalThis.EventSource
        delete globalThis.window
    })
    return { stream, timers }
}

const chunk = { type: 'TEXT_MESSAGE_CONTENT', delta: '第一段' }

for (const [id, reset] of [['', false], ['42', false], ['42', true]]) {
    test(`limits repeated replay with event ID "${id}" (reset=${reset}) and keeps the last text`, (t) => {
        const { stream, timers } = setup(t)
        for (const delay of [1000, 2000, 4000, null]) {
            stream.source.emit('ready', {})
            if (reset) stream.source.emit('reset', {})
            stream.source.emit('agui', chunk, id)
            stream.source.onerror()
            if (delay) {
                const timer = timers.shift()
                assert.equal(timer.delay, delay)
                timer.run()
            }
        }
        assert.equal(timers.length, 0)
        assert.equal(stream.state.text, '第一段')
        assert.equal(stream.state.status, 'broken')
    })
}

test('resumes after the cursor and resets backoff only on new progress', (t) => {
    const { stream, timers } = setup(t)
    stream.source.emit('ready', {})
    stream.source.emit('agui', chunk, '9')
    stream.source.onerror()
    timers.shift().run()
    assert.match(stream.source.url, /&after_sequence=9$/)
    stream.source.emit('ready', { resumed: true })
    stream.source.emit('agui', { ...chunk, delta: '\n  第二段' }, '10')
    assert.equal(stream.state.text, '第一段\n  第二段')
    stream.source.emit('end', { reason: 'upstream_error' })
    assert.equal(timers[0].delay, 1000)
    timers.shift().run()
    stream.source.emit('ready', {})
    stream.source.onerror()
    assert.equal(timers[0].delay, 2000)
    timers.shift().run()
    assert.doesNotMatch(stream.source.url, /after_sequence/)
    stream.source.emit('end', { reason: 'finished' })
    assert.equal(stream.state.text, '第一段\n  第二段')
})

for (const withIds of [false, true]) {
    test(`keeps visible output when full replay stalls (ids=${withIds})`, (t) => {
        const { stream, timers } = setup(t)
        stream.source.emit('ready', {})
        stream.source.emit('agui', chunk, withIds ? '2' : '')
        stream.source.emit('agui', { ...chunk, delta: '第二段' }, withIds ? '3' : '')
        for (let i = 0; i < 3; i++) {
            stream.source.onerror()
            timers.shift().run()
            stream.source.emit('ready', {})
            stream.source.emit('agui', { type: 'TEXT_MESSAGE_START' }, withIds ? '1' : '')
            assert.equal(stream.state.text, '第一段第二段')
            stream.source.emit('agui', chunk, withIds ? '2' : '')
            assert.equal(stream.state.text, '第一段第二段')
            assert.equal(stream.lastSequence, '')
        }
        stream.source.onerror()
        assert.equal(stream.state.status, 'broken')
        assert.equal(stream.state.text, '第一段第二段')
        assert.equal(stream.state.events.at(-1).type, 'RUN_FINISHED')
    })
}

test('swaps the replay once caught up and handles an explicit new turn', (t) => {
    const { stream, timers } = setup(t)
    stream.source.emit('ready', {})
    stream.source.emit('agui', chunk, '2')
    stream.source.onerror()
    timers.shift().run()
    stream.source.emit('ready', {})
    stream.source.emit('agui', { type: 'THINKING_TEXT_MESSAGE_CONTENT', delta: '思考' }, '1')
    assert.equal(stream.state.text, '第一段')
    stream.source.emit('agui', { ...chunk, delta: '第一段第二段' }, '3')
    assert.equal(stream.state.text, '第一段第二段')
    assert.equal(stream.lastSequence, '3')
    stream.source.emit('reset', {})
    stream.source.emit('agui', { type: 'TEXT_MESSAGE_START' }, '4')
    assert.equal(stream.state.text, '第一段第二段')
    stream.source.emit('agui', { ...chunk, delta: '新' }, '5')
    assert.equal(stream.state.text, '新')
    assert.equal(stream.state.events.length, 2)
})

test('bounds refreshes for stale running detail and stops on fresh or unrelated detail', () => {
    const running = { id: 'a', state: 'RUNNING', output_stream_enabled: true }
    for (const state of ['FINISHED', 'FAILED', 'SKIP']) {
        const terminal = { ...running, state }
        assert.deepEqual([0, 1, 2, 3].map(i => previewRefreshDelay(running, terminal, i)), [1000, 2000, 4000, undefined])
        assert.equal(previewRefreshDelay(terminal, terminal, 0), undefined)
        assert.equal(previewRefreshDelay(running, { ...terminal, id: 'b' }, 0), undefined)
        assert.equal(previewRefreshDelay({ ...running, output_stream_enabled: false }, terminal, 0), state === 'SKIP' ? undefined : 1000)
    }
    assert.equal(previewRefreshDelay(running, running, 0), undefined)
})

test('tracks completed loops and retries even when polling missed RUNNING', () => {
    const last = { state: 'FINISHED', loop: 1, retry: 0 }
    assert.equal(previewExecutionChanged({ ...last }, last), false)
    for (const change of [{ loop: 2 }, { retry: 1 }, { skip: true }, { state: 'RUNNING' }]) {
        assert.equal(previewExecutionChanged({ ...last, ...change }, last), true)
    }
})

test('uses the node output alias for both streamed content and its media type', (t) => {
    const constants = {
        '${report}': { source_type: 'component_outputs', source_info: { a: ['output'] } },
        '${other}': { source_type: 'component_outputs', source_info: { b: ['output'] } }
    }
    const outputs = [{ key: 'output', mediaType: 'text/markdown' }, { key: 'note', mediaType: 'text/plain' }]
    const { outputAliases, outputMediaTypes } = previewOutputConfig(outputs, constants, 'a')
    assert.deepEqual(outputMediaTypes, { report: 'text/markdown', note: 'text/plain' })
    const { stream } = setup(t, outputAliases)
    stream.source.emit('ready', {})
    assert.equal(stream.state.key, 'report')
    stream.source.emit('ready', { output_key: 'note' })
    assert.equal(stream.state.key, 'note')
})

test('keeps a bounded guide excerpt and switches from thinking to output without mixing them', (t) => {
    const { stream } = setup(t)
    stream.source.emit('ready', {})
    stream.source.emit('agui', { type: 'THINKING_TEXT_MESSAGE_CONTENT', delta: '思'.repeat(200) })
    assert.equal(stream.state.excerpt, '思'.repeat(96))
    assert.equal(stream.state.thinking, true)
    assert.equal(stream.state.text, '')
    stream.source.emit('agui', chunk)
    stream.source.emit('agui', { type: 'TEXT_MESSAGE_CHUNK', delta: '第二段' })
    assert.equal(stream.state.thinking, false)
    assert.equal(stream.state.excerpt, '第一段第二段')
    stream.source.emit('ready', {})
    stream.source.emit('agui', { type: 'THINKING_TEXT_MESSAGE_CONTENT', delta: '重放' })
    assert.equal(stream.state.excerpt, '第一段第二段')
    stream.source.emit('agui', { ...chunk, delta: '第一段第二段第三段' })
    assert.equal(stream.state.excerpt, '第一段第二段第三段')
})

test('shows the most recent line, including the tail of a long line', () => {
    assert.equal(latestOutputLine(), '')
    assert.equal(latestOutputLine('第一段\n\n## 巡检结果\n'), '巡检结果')
    assert.equal(latestOutputLine('第一段\n' + '完成'.repeat(30)), '…' + '完成'.repeat(16))
})
