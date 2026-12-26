import { useCallback, useEffect, useState } from 'react'
import { api, fmtCost, fmtInt, fmtTime } from '../api.js'
import { StatTile } from '../components/Charts.jsx'

const pct = (v, digits = 0) => (v == null ? '-' : `${(v * 100).toFixed(digits)}%`)
const money = (v) => (v < 0 ? `-${fmtCost(-v)}` : fmtCost(v))

function status(s) {
  if (s.status === 'rolled_back') return ['error', '✕ rolled back']
  if (s.status !== 'active') return ['warn', s.status === 'stopped' ? '! stopped' : '! not proven']
  if (s.ready) return ['success', '✓ ready for the next step']
  if (s.share === 0) return ['', '○ testing in background']
  return ['success', s.share === 1 ? '✓ fully moved' : '✓ rolling out']
}

/** Pass rate with its confidence interval, and a line at the target. */
function Evidence({ round, target }) {
  if (!round.scored) return <span className="muted small">no comparisons in this round yet</span>
  const label = `${round.passes} of ${round.scored} at least as good. True rate is likely between ${pct(round.lower, 1)} and ${pct(round.upper, 1)}; target ${pct(target)}.`
  return (
    <div title={label}>
      <div className="evidence" role="img" aria-label={label}>
        <span className="evidence-range" style={{ left: pct(round.lower, 2), width: pct(round.upper - round.lower, 2) }} />
        <span className="evidence-dot" style={{ left: pct(round.pass_rate, 2) }} />
        <span className="evidence-target" style={{ left: pct(target, 2) }} />
      </div>
      <span className="muted small">
        {pct(round.pass_rate)} of {fmtInt(round.scored)} ({pct(round.lower)} to {pct(round.upper)})
        {round.unscored > 0 && `, ${round.unscored} not scored`}
      </span>
    </div>
  )
}

function Review({ onDone }) {
  const [pair, setPair] = useState(undefined)
  const [result, setResult] = useState(null)
  const [error, setError] = useState('')

  const next = useCallback(
    () => api('/api/optimizer/review').then((r) => { setPair(r.pair); setResult(null) }).catch((e) => setError(e.message)),
    [],
  )
  useEffect(() => { next() }, [next])

  const vote = async (winner) => {
    try {
      setResult(await api(`/api/optimizer/review/${pair.id}`, { method: 'POST', body: { winner } }))
      onDone()
    } catch (e) {
      setError(e.message)
    }
  }

  if (error) return <p className="error">{error}</p>
  if (pair === undefined) return <p className="muted">Loading...</p>
  if (pair === null) {
    return <p className="muted">Nothing to review. Comparisons appear here when an experiment has <code>store_text: true</code>.</p>
  }
  return (
    <>
      <p className="muted small">Task: {pair.task}. You are not told which model wrote which answer.</p>
      <pre className="review-text">{pair.prompt}</pre>
      <div className="grid-2 review-answers">
        <div><b>Answer A</b><pre className="review-text">{pair.a}</pre></div>
        <div><b>Answer B</b><pre className="review-text">{pair.b}</pre></div>
      </div>
      {result ? (
        <div className="row review-actions">
          <span>For the cheap model, you said <b>{result.human}</b> and the judge said <b>{result.judge}</b>.</span>
          <button className="primary" onClick={next}>Next</button>
        </div>
      ) : (
        <div className="row review-actions">
          <button onClick={() => vote('a')}>A is better</button>
          <button onClick={() => vote('tie')}>Equally good</button>
          <button onClick={() => vote('b')}>B is better</button>
        </div>
      )}
    </>
  )
}

export default function Savings() {
  const [data, setData] = useState(null)
  const [error, setError] = useState('')

  const load = useCallback(
    () => api('/api/optimizer').then((d) => { setData(d); setError('') }).catch((e) => setError(e.message)),
    [],
  )
  useEffect(() => {
    load()
    const timer = setInterval(load, 5000)
    return () => clearInterval(timer)
  }, [load])

  const act = async (exp, task, action) => {
    if (action === 'promote' && !confirm(`Send more "${task}" traffic to ${exp.candidate}?`)) return
    try {
      await api(`/api/optimizer/${encodeURIComponent(exp.name)}/${encodeURIComponent(task)}/${action}`, { method: 'POST' })
      load()
    } catch (e) {
      setError(e.message)
    }
  }

  if (!data) return error ? <p className="error">{error}</p> : <p className="muted">Loading...</p>
  const { totals: t, judge } = data

  return (
    <>
      <header className="page-head"><h1>Savings</h1></header>
      {error && <p className="error">{error}</p>}

      <section className="tiles">
        <StatTile label="Net saving (estimated)" value={money(t.net_saving)} sub="after paying for the tests" />
        <StatTile label="Saved on answers" value={money(t.gross_saving)} sub={`${fmtInt(t.served_by_candidate)} answered by a cheap model`} />
        <StatTile label="Cost of testing" value={fmtCost(t.overhead)} sub={`${fmtInt(t.comparisons)} comparisons`} />
        <StatTile
          label="Judge vs people"
          value={judge.reviewed ? pct(judge.agreed / judge.reviewed) : '-'}
          sub={judge.reviewed ? `${judge.reviewed} reviewed, missed ${judge.missed_fails} of ${judge.human_fails} bad` : 'no human reviews yet'}
        />
      </section>

      {data.experiments.length === 0 && (
        <div className="card muted">No experiments. Add one under <code>experiments:</code> in config.yaml.</div>
      )}
      {data.experiments.map((exp) => (
        <div className="card table-wrap" key={exp.name}>
          <div className="table-title">
            <h2>{exp.name}: {exp.baseline} → {exp.candidate}</h2>
            <span className="muted small">
              {exp.enabled ? '' : 'Disabled. '}
              Moves when the cheap answer is at least as good {pct(exp.min_pass_rate)} of the time, with {pct(exp.confidence)} confidence.
              Steps: {exp.rollout.map((s) => pct(s)).join(' → ')}{exp.auto_rollout ? '' : ', each approved by an admin'}.
            </span>
          </div>
          <table>
            <thead>
              <tr>
                <th>Task type</th><th>Status</th><th className="num">On cheap model</th>
                <th>At least as good (this round)</th><th className="num">Net saving</th><th />
              </tr>
            </thead>
            <tbody>
              {exp.segments.length === 0 && (
                <tr><td colSpan={6} className="muted">Waiting for requests to {exp.baseline}.</td></tr>
              )}
              {exp.segments.map((s) => {
                const [kind, text] = status(s)
                return (
                  <tr key={s.task}>
                    <td><b>{s.task}</b></td>
                    <td>
                      <span className={`status ${kind}`}>{text}</span>
                      {s.status !== 'active' && <div className="muted small reason">{s.reason}</div>}
                    </td>
                    <td className="num">{pct(s.share)}</td>
                    <td><Evidence round={s.round} target={exp.min_pass_rate} /></td>
                    <td className="num">{money(s.net_saving)}</td>
                    <td>
                      <div className="row">
                        {s.status === 'active' && s.stage < exp.rollout.length && (
                          <button className={s.ready ? 'primary' : ''} onClick={() => act(exp, s.task, 'promote')}>Promote</button>
                        )}
                        {s.status === 'active' && s.share > 0 && (
                          <button className="danger" onClick={() => act(exp, s.task, 'rollback')}>Roll back</button>
                        )}
                        {s.status !== 'active' && <button onClick={() => act(exp, s.task, 'restart')}>Test again</button>}
                      </div>
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      ))}

      <div className="card">
        <h2>Check the judge</h2>
        <Review onDone={load} />
      </div>

      <div className="card">
        <h2>Decisions</h2>
        {data.events.length === 0 && <p className="muted">No decisions yet.</p>}
        <ul className="events">
          {data.events.map((e) => (
            <li key={e.id}>
              <span className="muted small nowrap">{fmtTime(e.created_at)}</span>
              <span>
                <b>{e.segment}</b> {e.action.replace('_', ' ')}
                {e.from_share !== e.to_share && ` (${pct(e.from_share)} → ${pct(e.to_share)})`}
                <span className="muted small"> {e.reason}</span>
              </span>
            </li>
          ))}
        </ul>
      </div>
    </>
  )
}
