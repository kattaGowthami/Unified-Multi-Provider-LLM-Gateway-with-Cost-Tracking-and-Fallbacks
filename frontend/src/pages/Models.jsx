import { useEffect, useState } from 'react'
import { api } from '../api.js'

const price = (v) => (v == null ? 'unknown' : `$${v}`)

const QUOTAS = [['rpm', 'per minute'], ['rpd', 'per day'], ['tpm', 'tokens / min'], ['concurrent', 'at once']]

function wait(seconds) {
  if (seconds < 60) return `${seconds}s`
  return seconds < 3600 ? `${Math.ceil(seconds / 60)} min` : `${(seconds / 3600).toFixed(1)} h`
}

function Quota({ quota }) {
  const rows = QUOTAS.filter(([k]) => quota.limits[k])
  if (!rows.length) return <span className="muted small">no limits set</span>
  return rows.map(([k, label]) => {
    const share = quota.used[k] / quota.limits[k]
    return (
      <div key={k} className="quota">
        <span className="small">{quota.used[k].toLocaleString()} / {quota.limits[k].toLocaleString()} {label}</span>
        <div className="meter"><span className={share >= 1 ? 'full' : ''} style={{ width: `${Math.min(share, 1) * 100}%` }} /></div>
      </div>
    )
  })
}

export default function Models() {
  const [data, setData] = useState(null)
  const [message, setMessage] = useState('')

  const load = () => api('/api/models').then(setData)
  useEffect(() => {
    load()
    const timer = setInterval(load, 5000)
    return () => clearInterval(timer)
  }, [])

  const reload = async () => {
    try {
      const r = await api('/api/config/reload', { method: 'POST' })
      setMessage(`Reloaded config.yaml: ${r.models.length} models.`)
      load()
    } catch (err) {
      setMessage(err.message)
    }
  }

  const setOutage = async (name, down) => {
    if (down && !confirm(`Make "${name}" fail for everyone, to test the fallbacks?`)) return
    try {
      await api(`/api/models/${encodeURIComponent(name)}/outage`, { method: 'PUT', body: { down } })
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
              <th className="num">Input / 1M</th><th className="num">Output / 1M</th><th>Quota used</th><th>Status</th><th />
            </tr>
          </thead>
          <tbody>
            {data.deployments.map((d, i) => (
              <tr key={i}>
                <td><b>{d.name}</b>{d.type === 'embedding' && <span className="badge">embedding</span>}{d.weight > 1 && <span className="badge">weight {d.weight}</span>}</td>
                <td>{d.provider}</td>
                <td><code>{d.model}</code></td>
                <td className="num">{price(d.input_cost_per_1m)}</td>
                <td className="num">{price(d.output_cost_per_1m)}</td>
                <td><Quota quota={d.quota} /></td>
                <td>
                  {d.simulated_outage ? (
                    <span className="status error">✕ switched off for a test</span>
                  ) : !d.has_api_key ? (
                    <span className="status error">✕ no API key</span>
                  ) : d.quota.blocked_seconds > 0 ? (
                    <span className="status warn">! at its limit, {wait(d.quota.blocked_seconds)} left</span>
                  ) : d.cooling_down ? (
                    <span className="status warn">! cooling down</span>
                  ) : (
                    <span className="status success">✓ ready</span>
                  )}
                </td>
                <td>
                  <button className="link nowrap" onClick={() => setOutage(d.name, !d.simulated_outage)}>
                    {d.simulated_outage ? 'Switch on' : 'Test an outage'}
                  </button>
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
