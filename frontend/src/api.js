// Small wrapper around fetch for the gateway API.

const STORAGE_KEY = 'gateway.masterKey'

export const getKey = () => localStorage.getItem(STORAGE_KEY) || ''
export const setKey = (key) => localStorage.setItem(STORAGE_KEY, key)
export const clearKey = () => localStorage.removeItem(STORAGE_KEY)

function headers(key = getKey()) {
  return { 'Content-Type': 'application/json', Authorization: `Bearer ${key}` }
}

async function readError(res) {
  try {
    const data = await res.json()
    return data.error?.message || data.detail || res.statusText
  } catch {
    return res.statusText
  }
}

export async function api(path, { method = 'GET', body, key } = {}) {
  const res = await fetch(path, {
    method,
    headers: headers(key),
    body: body === undefined ? undefined : JSON.stringify(body),
  })
  if (!res.ok) {
    const err = new Error(await readError(res))
    err.status = res.status
    throw err
  }
  return res.json()
}

/** Non-streaming chat. Returns the OpenAI-format response (with a `gateway` field). */
export function chat(body) {
  return api('/v1/chat/completions', { method: 'POST', body: { ...body, stream: false } })
}

/** Streaming chat. Calls onText(delta) as text arrives; resolves with { usage, gateway }. */
export async function streamChat(body, onText) {
  const res = await fetch('/v1/chat/completions', {
    method: 'POST',
    headers: headers(),
    body: JSON.stringify({ ...body, stream: true }),
  })
  if (!res.ok) throw new Error(await readError(res))

  const reader = res.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  let final = {}
  for (;;) {
    const { done, value } = await reader.read()
    if (done) break
    buffer += decoder.decode(value, { stream: true })
    const lines = buffer.split('\n')
    buffer = lines.pop()
    for (const line of lines) {
      if (!line.startsWith('data: ')) continue
      const data = line.slice(6).trim()
      if (data === '[DONE]') continue
      const event = JSON.parse(data)
      if (event.error) throw new Error(event.error.message)
      const text = event.choices?.[0]?.delta?.content
      if (text) onText(text)
      if (event.usage) final = { usage: event.usage, gateway: event.gateway, model: event.model }
    }
  }
  return final
}

export const fmtCost = (v) => {
  const n = Number(v || 0)
  if (n === 0) return '$0.00'
  if (n < 0.01) return `$${n.toFixed(6)}`
  return `$${n.toFixed(4)}`
}
export const fmtInt = (v) => Number(v || 0).toLocaleString()
export const fmtTime = (iso) => new Date(iso).toLocaleString()
