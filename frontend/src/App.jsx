import { useEffect, useState } from 'react'
import { api, clearKey, getKey } from './api.js'
import Dashboard from './pages/Dashboard.jsx'
import Demo from './pages/Demo.jsx'
import Keys from './pages/Keys.jsx'
import Login from './pages/Login.jsx'
import Logs from './pages/Logs.jsx'
import Models from './pages/Models.jsx'
import Playground from './pages/Playground.jsx'
import Savings from './pages/Savings.jsx'

const PAGES = [
  { id: 'dashboard', label: 'Dashboard', Component: Dashboard },
  { id: 'demo', label: 'Live demo', Component: Demo },
  { id: 'savings', label: 'Savings', Component: Savings },
  { id: 'playground', label: 'Playground', Component: Playground },
  { id: 'logs', label: 'Logs', Component: Logs },
  { id: 'keys', label: 'API keys', Component: Keys },
  { id: 'models', label: 'Models', Component: Models },
]

function useTheme() {
  const [theme, setTheme] = useState(() => localStorage.getItem('gateway.theme') || 'system')
  useEffect(() => {
    if (theme === 'system') document.documentElement.removeAttribute('data-theme')
    else document.documentElement.setAttribute('data-theme', theme)
    localStorage.setItem('gateway.theme', theme)
  }, [theme])
  return [theme, setTheme]
}

export default function App() {
  const [authed, setAuthed] = useState(() => (getKey() ? null : false)) // null = checking the saved key
  const [page, setPage] = useState(() => location.hash.slice(1) || 'dashboard')
  const [theme, setTheme] = useTheme()

  useEffect(() => {
    if (!getKey()) return
    api('/api/me').then(() => setAuthed(true)).catch(() => setAuthed(false))
  }, [])

  useEffect(() => {
    const onHash = () => setPage(location.hash.slice(1) || 'dashboard')
    window.addEventListener('hashchange', onHash)
    return () => window.removeEventListener('hashchange', onHash)
  }, [])

  if (authed === null) return null
  if (!authed) return <Login onLogin={() => setAuthed(true)} />

  const current = PAGES.find((p) => p.id === page) || PAGES[0]
  const logout = () => {
    clearKey()
    setAuthed(false)
  }

  return (
    <div className="layout">
      <aside className="sidebar">
        <div className="brand">
          <span className="brand-mark" aria-hidden>＋</span> LLM Gateway
        </div>
        <nav>
          {PAGES.map((p) => (
            <a key={p.id} href={`#${p.id}`} className={p.id === current.id ? 'active' : ''}>
              {p.label}
            </a>
          ))}
        </nav>
        <div className="sidebar-foot">
          <label className="muted small">
            Theme{' '}
            <select value={theme} onChange={(e) => setTheme(e.target.value)}>
              <option value="system">System</option>
              <option value="light">Light</option>
              <option value="dark">Dark</option>
            </select>
          </label>
          <button className="link" onClick={logout}>Log out</button>
        </div>
      </aside>
      <main className="content">
        <current.Component />
      </main>
    </div>
  )
}
