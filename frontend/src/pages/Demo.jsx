import { useState } from 'react'
import { api, fmtCost } from '../api.js'

// Real requests through the real gateway. Only the demo-* models are simulated.
const TEAMS = [
  { id: 'search', name: 'Search team', body: { default_model: 'demo-smart', models: ['demo-smart', 'demo-fast', 'demo-backup'] },
    note: 'Pays for the smart model' },
  { id: 'support', name: 'Support team', body: { default_model: 'demo-fast', models: ['demo-fast', 'demo-backup'], rpm: 5 },
    note: 'May not use the smart model. 5 requests a minute' },
  { id: 'reports', name: 'Reports team', body: { default_model: 'demo-limited', models: ['demo-limited', 'demo-fast', 'demo-backup'] },
    note: 'Its model allows only 3 requests a minute' },
]
const MODELS = ['demo-smart', 'demo-fast', 'demo-backup', 'demo-limited']
const QUESTION = 'How long do I have to return an item?'

const outage = (model, down) => api(`/api/models/${model}/outage`, { method: 'PUT', body: { down } })

/** Sends one request as a team, and never throws: failures are part of the demo. */
async function ask(teams, id, { fresh = true, question = QUESTION } = {}) {
  const team = teams[id]
  const res = await fetch('/v1/chat/completions', {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json', Authorization: `Bearer ${team.key}`,
      'x-gateway-trace': 'on', ...(fresh ? { 'x-gateway-cache': 'off' } : {}),
    },
    body: JSON.stringify({ model: 'auto', messages: [{ role: 'user', content: question }] }),
  })
  const data = await res.json()
  return {
    team: team.name,
    status: res.status,
    retryAfter: res.headers.get('retry-after'),
    answer: data.choices?.[0].message.content,
    error: data.error?.message,
    model: data.model,
    cached: data.gateway?.cached,
    cost: data.gateway?.cost,
    trace: data.gateway?.trace || data.error?.trace || [],
  }
}

/** Repeats a request until something interesting happens. Returns [how many went before, the interesting one]. */
async function askUntil(teams, id, stop) {
  for (let n = 0; n < 8; n++) {
    const r = await ask(teams, id)
    if (stop(r)) return [n, r]
  }
  throw new Error('This step did not reach the limit. Try again.')
}

const SCENARIOS = [
  {
    title: 'Two teams ask the same question',
    newKeys: true,
    why: 'Each team has its own key, and each key has its own model. The apps just ask for "auto".',
    run: async (t) => [await ask(t, 'search'), await ask(t, 'support')],
    learn: 'Same question, different models, because the key decides. Each team pays for its own answer.',
  },
  {
    title: 'The same team asks again',
    why: 'The Search team sends the same question twice.',
    run: async (t) => {
      const same = { fresh: false, question: `${QUESTION} (order ${Date.now() % 10000})` }
      return [await ask(t, 'search', same), await ask(t, 'search', same)]
    },
    learn: 'The repeat comes from memory: no model is called and it costs nothing. Other teams never see this copy.',
  },
  {
    title: 'A model dies',
    why: 'We switch off the smart model. The Search team asks twice.',
    run: async (t) => {
      await outage('demo-smart', true)
      return [await ask(t, 'search'), await ask(t, 'search')]
    },
    learn: 'The first request tries the dead model, then the next one answers. The second request skips the dead model, so it is faster.',
  },
  {
    title: 'A model reaches its rate limit',
    why: 'The Reports team keeps asking. Its model allows 3 requests a minute.',
    run: async (t) => {
      const [before, r] = await askUntil(t, 'reports', (x) => x.trace.some((s) => s.outcome === 'at limit'))
      return [{ ...r, before }]
    },
    learn: 'The gateway counts, so it moves to the next model without sending a request that would be refused.',
  },
  {
    title: 'A team reaches its own limit',
    newKeys: true,
    why: 'The Support team keeps asking. Its key allows 5 requests a minute. Then the Search team asks.',
    run: async (t) => {
      const [before, r] = await askUntil(t, 'support', (x) => x.status === 429)
      return [{ ...r, before }, await ask(t, 'search')]
    },
    learn: 'Only the team that used too much has to wait. The other team is not affected.',
  },
  {
    title: 'Every model is down',
    why: 'We switch off all the models. The Search team asks.',
    run: async (t) => {
      for (const m of MODELS) await outage(m, true)
      return [await ask(t, 'search')]
    },
    learn: 'The gateway tried everything this team may use, then gave a clear error. It never invents an answer.',
  },
]

const LOOK = {
  failed: ['error', '✕ failed'],
  'at limit': ['warn', '! at its limit'],
  resting: ['warn', '○ skipped, failed recently'],
  answered: ['success', '✓ answered'],
}

/** One box per model: the retries on a model are counted, not repeated. */
function steps(r) {
  const out = []
  for (const s of r.trace) {
    const last = out[out.length - 1]
    if (last && last.model === s.model && last.outcome === s.outcome) last.times += 1
    else out.push({ ...s, times: 1 })
  }
  return out
}

function Path({ r }) {
  return (
    <div className="demo-result">
      {r.before > 0 && <p className="muted small">After {r.before} normal {r.before === 1 ? 'answer' : 'answers'}:</p>}
      <div className="demo-path">
        <span className="demo-step"><b>{r.team}</b><span className="muted small">asks "auto"</span></span>
        {r.cached && <span className="demo-step"><b>memory</b><span className="status success">✓ answered</span></span>}
        {steps(r).map((s, i) => (
          <span className="demo-step" key={i} title={s.reason}>
            <b>{s.model}</b>
            <span className={`status ${LOOK[s.outcome][0]}`}>{LOOK[s.outcome][1]}{s.times > 1 && ` ${s.times} times`}</span>
          </span>
        ))}
        {r.status === 429 && r.trace.length === 0 && (
          <span className="demo-step"><b>team limit</b><span className="status warn">! stopped here</span></span>
        )}
      </div>
      {r.answer
        ? <p className="small">“{r.answer}” <span className="muted">Cost {fmtCost(r.cost)}</span></p>
        : <p className="small error">Error {r.status}: {r.error}{r.retryAfter && ` Try again in ${r.retryAfter}s.`}</p>}
    </div>
  )
}

export default function Demo() {
  const [teams, setTeams] = useState(null)
  const [results, setResults] = useState({})
  const [busy, setBusy] = useState(null)
  const [error, setError] = useState('')

  const restore = async () => { for (const m of MODELS) await outage(m, false) }

  const createTeams = async () => {
    const made = {}
    for (const t of TEAMS) {
      const key = await api('/api/keys', { method: 'POST', body: { name: `demo: ${t.name}`, ...t.body } })
      made[t.id] = { ...key, name: t.name }
    }
    setTeams(made)
    return made
  }

  const removeTeams = async (made) => {
    for (const k of Object.values(made || {})) await api(`/api/keys/${k.id}`, { method: 'DELETE' })
  }

  const runOne = async (i, made) => {
    setBusy(i)
    try {
      const r = await SCENARIOS[i].run(made)
      setResults((old) => ({ ...old, [i]: r }))
    } finally {
      await restore() // whatever happened, no model stays switched off
    }
  }

  const start = async (which) => {
    setError('')
    setBusy('start')
    try {
      let made = teams
      if (!made || which === 'all' || SCENARIOS[which].newKeys) { // new keys have used none of their limits
        await removeTeams(made)
        made = await createTeams()
      }
      if (which === 'all') {
        setResults({})
        for (let i = 0; i < SCENARIOS.length; i++) await runOne(i, made)
      } else {
        await runOne(which, made)
      }
    } catch (e) {
      setError(e.message)
    } finally {
      setBusy(null)
    }
  }

  const finish = async () => {
    try {
      await removeTeams(teams)
      setTeams(null)
      setResults({})
    } catch (e) {
      setError(e.message)
    }
  }

  return (
    <>
      <header className="page-head">
        <h1>Live demo</h1>
        <div className="row">
          {teams && <button onClick={finish} disabled={busy !== null}>End demo and revoke keys</button>}
          <button className="primary" onClick={() => start('all')} disabled={busy !== null}>
            {busy !== null ? 'Running...' : 'Run all six'}
          </button>
        </div>
      </header>
      <p className="muted demo-intro">
        Three teams share one gateway. Every request below is real and shows up in Logs; only the demo models are simulated.
      </p>
      {error && <p className="error">{error}</p>}

      <section className="tiles">
        {TEAMS.map((t) => (
          <div className="card" key={t.id}>
            <b>{t.name}</b>
            <div className="small"><code>{teams ? teams[t.id].key_preview : 'key is created when you start'}</code></div>
            <div className="small demo-chain">{t.body.models.join(' → ')}</div>
            <div className="muted small">{t.note}</div>
          </div>
        ))}
      </section>

      {SCENARIOS.map((s, i) => (
        <div className="card" key={s.title}>
          <div className="page-head">
            <h2 className="demo-title">{i + 1}. {s.title}</h2>
            <button onClick={() => start(i)} disabled={busy !== null}>{busy === i ? 'Running...' : 'Run'}</button>
          </div>
          <p className="muted demo-why">{s.why}</p>
          {results[i]?.map((r, n) => <Path key={n} r={r} />)}
          {results[i] && <p className="demo-learn">{s.learn}</p>}
        </div>
      ))}
    </>
  )
}
