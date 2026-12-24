import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import test from 'node:test'

const source = await readFile(new URL('../src/utils/outputStream.js', import.meta.url), 'utf8')
const { default: OutputStream } = await import(`data:text/javascript;base64,${Buffer.from(source).toString('base64')}`)

function setup (t) {
    globalThis.window = { SITE_URL: '/' }
    globalThis.EventSource = class {
        constructor (url) { this.url = url }
        addEventListener (name, listener) { this[name] = listener }
        close () {}
        emit (name, data, lastEventId = '') { this[name]({ data: JSON.stringify(data), lastEventId }) }
    }
    const timers = []
    t.mock.method(globalThis, 'setTimeout', (run, delay) => timers.push({ run, delay }))
    const stream = new OutputStream({ url: 'preview?loop=1', onChange () {} })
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
