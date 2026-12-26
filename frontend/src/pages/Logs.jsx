import { Fragment, useEffect, useState } from 'react'
import { api, fmtCost, fmtInt, fmtTime } from '../api.js'

const PAGE = 25

export default function Logs() {
  const [data, setData] = useState({ total: 0, items: [] })
  const [status, setStatus] = useState('')
  const [model, setModel] = useState('')
  const [offset, setOffset] = useState(0)
  const [open, setOpen] = useState(null)

  useEffect(() => {
    const q = new URLSearchParams({ limit: PAGE, offset })
    if (status) q.set('status', status)
    if (model) q.set('model', model)
    api(`/api/logs?${q}`).then(setData)
  }, [status, model, offset])

  return (
    <>
      <header className="page-head">
        <h1>Request logs</h1>
        <div className="row">
          <input placeholder="Filter by model" value={model} onChange={(e) => { setModel(e.target.value); setOffset(0) }} />
          <select value={status} onChange={(e) => { setStatus(e.target.value); setOffset(0) }} aria-label="Status">
            <option value="">All statuses</option>
            <option value="success">Success</option>
            <option value="error">Error</option>
          </select>
        </div>
      </header>

      <div className="card table-wrap">
        <table>
          <thead>
            <tr>
              <th>Time</th><th>Key</th><th>Requested</th><th>Served by</th>
              <th className="num">Tokens</th><th className="num">Cost</th><th className="num">Latency</th><th>Status</th>
            </tr>
          </thead>
          <tbody>
            {data.items.length === 0 && (
              <tr><td colSpan={8} className="muted empty">No requests yet.</td></tr>
            )}
            {data.items.map((r) => (
              <Fragment key={r.id}>
                <tr onClick={() => setOpen(open === r.id ? null : r.id)} className="clickable">
                  <td className="nowrap">{fmtTime(r.created_at)}</td>
                  <td>{r.key_name || 'master'}</td>
                  <td>{r.model_requested}</td>
                  <td>
                    {r.deployment || '-'}
                    {r.fallback_used && <span className="badge warn">fallback</span>}
                    {r.cached && <span className="badge">cached</span>}
                    {r.stream && <span className="badge">stream</span>}
                  </td>
                  <td className="num">{fmtInt(r.prompt_tokens + r.completion_tokens)}</td>
                  <td className="num">{fmtCost(r.cost)}</td>
                  <td className="num">{fmtInt(r.latency_ms)} ms</td>
                  <td><span className={`status ${r.status}`}>{r.status === 'success' ? '✓ success' : '✕ error'}</span></td>
                </tr>
                {open === r.id && (
                  <tr className="detail">
                    <td colSpan={8}>
                      <div className="small">
                        <b>Attempts:</b> {r.attempts} · <b>Prompt tokens:</b> {fmtInt(r.prompt_tokens)} ·{' '}
                        <b>Completion tokens:</b> {fmtInt(r.completion_tokens)} · <b>Provider:</b> {r.provider || '-'}
                      </div>
                      {r.error && <pre className="error">{r.error}</pre>}
                    </td>
                  </tr>
                )}
              </Fragment>
            ))}
          </tbody>
        </table>
      </div>

      <div className="pager">
        <button disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE))}>Previous</button>
        <span className="muted small">
          {data.total ? `${offset + 1}-${Math.min(offset + PAGE, data.total)} of ${data.total}` : '0 results'}
        </span>
        <button disabled={offset + PAGE >= data.total} onClick={() => setOffset(offset + PAGE)}>Next</button>
      </div>
    </>
  )
}
