import { useEffect, useState } from 'react'
import { api } from '../api.js'

const price = (v) => (v == null ? 'unknown' : `$${v}`)

export default function Models() {
  const [data, setData] = useState(null)
  const [message, setMessage] = useState('')

  const load = () => api('/api/models').then(setData)
  useEffect(() => { load() }, [])

  const reload = async () => {
    try {
      const r = await api('/api/config/reload', { method: 'POST' })
      setMessage(`Reloaded config.yaml: ${r.models.length} models.`)
      load()
    } catch (err) {
      setMessage(err.message)
    }
  }

  if (!data) return <p className="muted">Loading...</p>

  return (
    <>
      <header className="page-head">
        <h1>Models</h1>
        <button onClick={reload}>Reload config.yaml</button>
      </header>
      {message && <p className="muted">{message}</p>}

      <div className="card table-wrap">
        <table>
          <thead>
            <tr>
              <th>Name</th><th>Provider</th><th>Provider model</th>
              <th className="num">Input / 1M</th><th className="num">Output / 1M</th><th>Status</th>
            </tr>
          </thead>
          <tbody>
            {data.deployments.map((d, i) => (
              <tr key={i}>
                <td><b>{d.name}</b>{d.weight > 1 && <span className="badge">weight {d.weight}</span>}</td>
                <td>{d.provider}</td>
                <td><code>{d.model}</code></td>
                <td className="num">{price(d.input_cost_per_1m)}</td>
                <td className="num">{price(d.output_cost_per_1m)}</td>
                <td>
                  {!d.has_api_key ? (
                    <span className="status error">✕ no API key</span>
                  ) : d.cooling_down ? (
                    <span className="status warn">! cooling down</span>
                  ) : (
                    <span className="status success">✓ ready</span>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <div className="grid-2">
        <div className="card">
          <h2>Fallback chains</h2>
          {Object.keys(data.fallbacks).length === 0 && <p className="muted">No fallbacks configured.</p>}
          <ul className="chains">
            {Object.entries(data.fallbacks).map(([model, chain]) => (
              <li key={model}>
                <b>{model}</b>
                {chain.map((m) => <span key={m}> → {m}</span>)}
              </li>
            ))}
          </ul>
        </div>
        <div className="card">
          <h2>Router settings</h2>
          <dl className="settings">
            {Object.entries(data.router).map(([k, v]) => (
              <div key={k}><dt>{k}</dt><dd>{String(v)}</dd></div>
            ))}
          </dl>
          <p className="muted small">Providers: {data.supported_providers.join(', ')}</p>
        </div>
      </div>
    </>
  )
}
