import { useState } from 'react'

// Two tiny dependency-free charts. Single series each, so one color and no legend.

function useTooltip() {
  const [tip, setTip] = useState(null)
  const show = (e, lines) => {
    const box = e.currentTarget.closest('.chart').getBoundingClientRect()
    setTip({ x: e.clientX - box.left, y: e.clientY - box.top, lines })
  }
  const hide = () => setTip(null)
  const node = tip && (
    <div className="tooltip" style={{ left: tip.x + 12, top: tip.y + 12 }} role="status">
      {tip.lines.map((l, i) => (
        <div key={i} className={i === 0 ? 'tooltip-title' : ''}>{l}</div>
      ))}
    </div>
  )
  return { show, hide, node }
}

/** Horizontal bars, e.g. spend by model. items: [{ label, value, tooltip: [lines] }] */
export function BarChart({ items, format = String, empty = 'No data yet' }) {
  const { show, hide, node } = useTooltip()
  if (!items.length) return <p className="muted empty">{empty}</p>
  const max = Math.max(...items.map((i) => i.value), 0) || 1
  return (
    <div className="chart bar-chart">
      {items.map((item) => (
        <div
          key={item.label}
          className="bar-row"
          onMouseMove={(e) => show(e, item.tooltip || [item.label, format(item.value)])}
          onMouseLeave={hide}
        >
          <span className="bar-label" title={item.label}>{item.label}</span>
          <span className="bar-track">
            <span className="bar" style={{ width: `${Math.max((item.value / max) * 100, item.value ? 1 : 0)}%` }} />
          </span>
          <span className="bar-value">{format(item.value)}</span>
        </div>
      ))}
      {node}
    </div>
  )
}

/** Vertical columns over time, e.g. requests per day. items: [{ label, value, tooltip: [lines] }] */
export function ColumnChart({ items, format = String, height = 180 }) {
  const { show, hide, node } = useTooltip()
  const max = Math.max(...items.map((i) => i.value), 0)
  const top = max || 1
  const every = Math.ceil(items.length / 8) // at most ~8 x-axis labels
  return (
    <div className="chart column-chart">
      <div className="col-axis muted small">
        <span>{format(max)}</span>
        <span>{format(0)}</span>
      </div>
      <div className="col-plot" style={{ height }}>
        <div className="gridline" style={{ bottom: '50%' }} />
        <div className="gridline" style={{ bottom: '100%' }} />
        {items.map((item) => (
          <div
            key={item.label}
            className="col-hit"
            onMouseMove={(e) => show(e, item.tooltip || [item.label, format(item.value)])}
            onMouseLeave={hide}
          >
            <div className="col" style={{ height: `${(item.value / top) * 100}%` }} />
          </div>
        ))}
      </div>
      <div className="col-labels muted small">
        {items.map((item, i) => (
          <span key={item.label}>{i % every === 0 ? item.label : ''}</span>
        ))}
      </div>
      {node}
    </div>
  )
}

export function StatTile({ label, value, sub }) {
  return (
    <div className="card stat">
      <div className="stat-label">{label}</div>
      <div className="stat-value">{value}</div>
      {sub && <div className="stat-sub muted small">{sub}</div>}
    </div>
  )
}
