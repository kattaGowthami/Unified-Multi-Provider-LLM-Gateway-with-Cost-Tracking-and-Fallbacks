import { useEffect, useRef, useState } from 'react'
import { api, chat, fmtCost, streamChat } from '../api.js'

export default function Playground() {
  const [models, setModels] = useState([])
  const [model, setModel] = useState('')
  const [system, setSystem] = useState('You are a helpful assistant.')
  const [stream, setStream] = useState(true)
  const [messages, setMessages] = useState([]) // { role, content, meta? }
  const [input, setInput] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const bottom = useRef(null)

  useEffect(() => {
    api('/v1/models').then((r) => {
      const ids = r.data.filter((m) => m.type !== 'embedding').map((m) => m.id)
      setModels(ids)
      setModel((m) => m || ids[0] || '')
    })
  }, [])

  // Braces matter: newer Chrome returns a Promise here, and React would call it as a cleanup function.
  useEffect(() => {
    bottom.current?.scrollIntoView({ behavior: 'smooth' })
  }, [messages])

  const send = async (e) => {
    e.preventDefault()
    if (!input.trim() || busy) return
    setError('')
    const history = [...messages, { role: 'user', content: input.trim() }]
    setMessages([...history, { role: 'assistant', content: '' }])
    setInput('')
    setBusy(true)

    const body = {
      model,
      messages: [
        ...(system.trim() ? [{ role: 'system', content: system.trim() }] : []),
        ...history.map(({ role, content }) => ({ role, content })),
      ],
    }
    const update = (patch) =>
      setMessages((msgs) => {
        const copy = [...msgs]
        copy[copy.length - 1] = { ...copy[copy.length - 1], ...patch(copy[copy.length - 1]) }
        return copy
      })

    try {
      if (stream) {
        const final = await streamChat(body, (text) => update((m) => ({ content: m.content + text })))
        update(() => ({ meta: { ...final.gateway, model: final.model, usage: final.usage } }))
      } else {
        const r = await chat(body)
        update(() => ({ content: r.choices[0].message.content, meta: { ...r.gateway, model: r.model, usage: r.usage } }))
      }
    } catch (err) {
      setError(err.message)
      setMessages(history)
    } finally {
      setBusy(false)
    }
  }

  return (
    <>
      <header className="page-head">
        <h1>Playground</h1>
        <div className="row">
          <select value={model} onChange={(e) => setModel(e.target.value)} aria-label="Model">
            {models.map((m) => <option key={m}>{m}</option>)}
          </select>
          <label className="small">
            <input type="checkbox" checked={stream} onChange={(e) => setStream(e.target.checked)} /> Stream
          </label>
          <button onClick={() => setMessages([])} disabled={busy}>Clear</button>
        </div>
      </header>

      <div className="card playground">
        <label className="small muted">System prompt</label>
        <textarea rows={2} value={system} onChange={(e) => setSystem(e.target.value)} />

        <div className="messages">
          {messages.length === 0 && (
            <p className="muted empty">
              Send a message. Try <code>flaky-chat</code> to watch a fallback happen.
            </p>
          )}
          {messages.map((m, i) => (
            <div key={i} className={`msg ${m.role}`}>
              <div className="msg-body">{m.content || (busy && i === messages.length - 1 ? '...' : '')}</div>
              {m.meta && (
                <div className="msg-meta small muted">
                  {m.meta.deployment} · {m.meta.usage?.total_tokens} tokens · {fmtCost(m.meta.cost)}
                  {m.meta.fallback_used && <span className="badge warn">fallback from {model}</span>}
                  {m.meta.cached && <span className="badge">cached</span>}
                  {m.meta.skipped && <span className="badge">at limit: {m.meta.skipped.join(', ')}</span>}
                  {m.meta.attempts > 1 && <span className="badge">{m.meta.attempts} attempts</span>}
                </div>
              )}
            </div>
          ))}
          <div ref={bottom} />
        </div>

        {error && <p className="error">{error}</p>}
        <form className="composer" onSubmit={send}>
          <textarea
            rows={2}
            placeholder="Type a message (Enter to send, Shift+Enter for a new line)"
            value={input}
            onChange={(e) => setInput(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter' && !e.shiftKey) send(e)
            }}
          />
          <button className="primary" disabled={busy || !model}>{busy ? 'Sending...' : 'Send'}</button>
        </form>
      </div>
    </>
  )
}
