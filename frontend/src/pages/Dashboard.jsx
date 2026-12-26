import { useEffect, useState } from 'react'
import { api, fmtCost, fmtInt } from '../api.js'
import { BarChart, ColumnChart, StatTile } from '../components/Charts.jsx'

export default function Dashboard() {
  const [days, setDays] = useState(7)
  const [stats, setStats] = useState(null)
  const [error, setError] = useState('')

  useEffect(() => {
    const load = () => api(`/api/stats?days=${days}`).then(setStats).catch((e) => setError(e.message))
    load()
    const timer = setInterval(load, 10000) // refresh every 10s
    return () => clearInterval(timer)
  }, [days])

  if (error) return <p className="error">{error}</p>
  if (!stats) return <p className="muted">Loading...</p>

  const t = stats.totals
  const successRate = t.requests ? ((t.successes / t.requests) * 100).toFixed(1) + '%' : '-'
  const shortDay = (d) => new Date(d + 'T00:00:00').toLocaleDateString(undefined, { month: 'short', day: 'numeric' })

  return (
    <>
      <header className="page-head">
        <h1>Dashboard</h1>
        <div className="segmented" role="group" aria-label="Time range">
          {[1, 7, 30].map((d) => (
            <button key={d} className={d === days ? 'on' : ''} onClick={() => setDays(d)}>
              {d === 1 ? '24h' : `${d}d`}
            </button>
          ))}
        </div>
      </header>

      <section className="tiles">
        <StatTile label="Total spend" value={fmtCost(t.cost)} sub={`last ${days === 1 ? '24 hours' : `${days} days`}`} />
        <StatTile label="Requests" value={fmtInt(t.requests)} sub={`${fmtInt(t.errors)} failed`} />
        <StatTile label="Success rate" value={successRate} sub={`${fmtInt(t.fallbacks)} served by a fallback`} />
        <StatTile
          label="Tokens"
          value={fmtInt(t.prompt_tokens + t.completion_tokens)}
          sub={`${fmtInt(t.prompt_tokens)} in · ${fmtInt(t.completion_tokens)} out`}
        />
        <StatTile label="From cache" value={fmtInt(t.cached)} sub={`${fmtCost(t.cache_saved)} saved`} />
        <StatTile label="Avg latency" value={`${Math.round(t.avg_latency_ms)} ms`} sub="successful requests" />
      </section>

      <section className="grid-2">
        <div className="card">
          <h2>Spend by model</h2>
          <BarChart
            format={fmtCost}
            items={stats.by_model.map((m) => ({
              label: m.model,
              value: m.cost || 0,
              tooltip: [m.model, `${fmtCost(m.cost)} spent`, `${fmtInt(m.requests)} requests`, `${fmtInt(m.tokens)} tokens`, `${fmtInt(m.errors)} errors`],
            }))}
          />
        </div>
        <div className="card">
          <h2>Requests per day</h2>
          <ColumnChart
            format={fmtInt}
            items={stats.by_day.map((d) => ({
              label: shortDay(d.day),
              value: d.requests,
              tooltip: [shortDay(d.day), `${fmtInt(d.requests)} requests`, `${fmtInt(d.errors)} errors`, `${fmtCost(d.cost)} spent`],
            }))}
          />
        </div>
      </section>

      <section className="grid-2">
        <div className="card">
          <h2>Spend by provider</h2>
          <BarChart
            format={fmtCost}
            items={stats.by_provider.map((p) => ({
              label: p.provider,
              value: p.cost || 0,
              tooltip: [p.provider, `${fmtCost(p.cost)} spent`, `${fmtInt(p.requests)} requests`],
            }))}
          />
        </div>
        <div className="card">
          <h2>Spend by API key</h2>
          <BarChart
            format={fmtCost}
            items={stats.by_key.map((k) => ({
              label: k.key_name,
              value: k.cost || 0,
              tooltip: [k.key_name, `${fmtCost(k.cost)} spent`, `${fmtInt(k.requests)} requests`],
            }))}
          />
        </div>
      </section>
    </>
  )
}
