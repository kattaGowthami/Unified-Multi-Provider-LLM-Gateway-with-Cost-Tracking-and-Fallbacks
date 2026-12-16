import { useEffect, useState } from 'react'
import { api, fmtCost, fmtTime } from '../api.js'

export default function Keys() {
  const [keys, setKeys] = useState([])
  const [models, setModels] = useState([])
  const [form, setForm] = useState({ name: '', max_budget: '', models: [] })
  const [created, setCreated] = useState(null)
  const [error, setError] = useState('')

  const load = () => api('/api/keys').then(setKeys)
  useEffect(() => {
    load()
    api('/v1/models').then((r) => setModels(r.data.map((m) => m.id)))
  }, [])

  const create = async (e) => {
    e.preventDefault()
    setError('')
    try {
      const key = await api('/api/keys', {
        method: 'POST',
        body: {
          name: form.name,
          max_budget: form.max_budget === '' ? null : Number(form.max_budget),
          models: form.models.length ? form.models : null,
        },
      })
      setCreated(key)
      setForm({ name: '', max_budget: '', models: [] })
      load()
    } catch (err) {
      setError(err.message)
    }
  }

  const revoke = async (key) => {
    if (!confirm(`Revoke key "${key.name}"? Apps using it will stop working.`)) return
    await api(`/api/keys/${key.id}`, { method: 'DELETE' })
    load()
  }

  const toggleModel = (m) =>
    setForm((f) => ({ ...f, models: f.models.includes(m) ? f.models.filter((x) => x !== m) : [...f.models, m] }))

  return (
    <>
      <header className="page-head"><h1>API keys</h1></header>

      <div className="card">
        <h2>Create a virtual key</h2>
        <p className="muted small">Give each app or team its own key, with an optional spending limit and model list.</p>
        <form className="key-form" onSubmit={create}>
          <input placeholder="Name, e.g. team-search" value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} required />
          <input type="number" min="0" step="0.01" placeholder="Budget in USD (optional)" value={form.max_budget}
            onChange={(e) => setForm({ ...form, max_budget: e.target.value })} />
          <button className="primary">Create key</button>
        </form>
        <div className="chips">
          <span className="muted small">Allowed models (none selected = all):</span>
          {models.map((m) => (
            <button type="button" key={m} className={`chip ${form.models.includes(m) ? 'on' : ''}`} onClick={() => toggleModel(m)}>
              {m}
            </button>
          ))}
        </div>
        {error && <p className="error">{error}</p>}
        {created && (
          <div className="notice">
            <b>Copy this key now. It will not be shown again.</b>
            <code className="secret">{created.key}</code>
            <button onClick={() => navigator.clipboard.writeText(created.key)}>Copy</button>
            <button className="link" onClick={() => setCreated(null)}>Done</button>
          </div>
        )}
      </div>

      <div className="card table-wrap">
        <table>
          <thead>
            <tr><th>Name</th><th>Key</th><th>Spend / budget</th><th>Models</th><th>Created</th><th></th></tr>
          </thead>
          <tbody>
            {keys.length === 0 && <tr><td colSpan={6} className="muted empty">No keys yet.</td></tr>}
            {keys.map((k) => {
              const pct = k.max_budget ? Math.min(100, (k.spend / k.max_budget) * 100) : null
              return (
                <tr key={k.id} className={k.revoked ? 'revoked' : ''}>
                  <td>{k.name} {k.revoked && <span className="badge">revoked</span>}</td>
                  <td><code>{k.key_preview}</code></td>
                  <td>
                    {fmtCost(k.spend)} / {k.max_budget == null ? 'no limit' : fmtCost(k.max_budget)}
                    {pct != null && (
                      <div className="meter" title={`${pct.toFixed(0)}% used`}>
                        <span style={{ width: `${pct}%` }} className={pct >= 100 ? 'full' : ''} />
                      </div>
                    )}
                  </td>
                  <td className="small">{k.models ? k.models.join(', ') : 'all'}</td>
                  <td className="nowrap small">{fmtTime(k.created_at)}</td>
                  <td>{!k.revoked && <button className="danger" onClick={() => revoke(k)}>Revoke</button>}</td>
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>
    </>
  )
}
