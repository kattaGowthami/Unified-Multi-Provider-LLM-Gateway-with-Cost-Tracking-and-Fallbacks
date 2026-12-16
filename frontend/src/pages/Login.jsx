import { useState } from 'react'
import { api, setKey } from '../api.js'

export default function Login({ onLogin }) {
  const [key, setValue] = useState('')
  const [error, setError] = useState('')

  const submit = async (e) => {
    e.preventDefault()
    setError('')
    try {
      await api('/api/me', { key })
      setKey(key)
      onLogin()
    } catch (err) {
      setError(err.status === 403 ? 'That is a virtual key. The dashboard needs the master key.' : err.message)
    }
  }

  return (
    <div className="login">
      <form className="card login-card" onSubmit={submit}>
        <h1>LLM Gateway</h1>
        <p className="muted">Enter the master key (GATEWAY_MASTER_KEY in backend/.env).</p>
        <input
          type="password"
          placeholder="sk-master-..."
          value={key}
          onChange={(e) => setValue(e.target.value)}
          autoFocus
        />
        {error && <p className="error">{error}</p>}
        <button className="primary" disabled={!key}>Sign in</button>
      </form>
    </div>
  )
}
