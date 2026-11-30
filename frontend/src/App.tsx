import { ChangeEvent, FormEvent, useEffect, useState } from 'react'

const API = import.meta.env.VITE_API_BASE_URL || 'http://127.0.0.1:8000'
type FileItem = { name: string; path: string; is_dir: boolean; size_bytes: number }
type Preview = { name: string; path: string; size_bytes: number; mime_type: string; text?: string; data_url?: string }
type Pending = { id: string; preview: Record<string, unknown>; expires_in_seconds: number }
type Message = { role: 'user' | 'assistant'; text: string; pending?: Pending; data?: unknown }

async function getJson<T>(path: string): Promise<T> {
  const response = await fetch(`${API}${path}`)
  const body = await response.json()
  if (!response.ok) throw new Error(body.detail || `Request failed (${response.status})`)
  return body as T
}

export default function App() {
  const [items, setItems] = useState<FileItem[]>([])
  const [currentPath, setCurrentPath] = useState('')
  const [root, setRoot] = useState('')
  const [preview, setPreview] = useState<Preview | null>(null)
  const [messages, setMessages] = useState<Message[]>([{ role: 'assistant', text: 'Hi! Ask me to find, summarize, organize, or update files in your managed folder.' }])
  const [input, setInput] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [geminiReady, setGeminiReady] = useState(false)
  const [uploading, setUploading] = useState(false)
  const [uploadMessage, setUploadMessage] = useState('')

  async function loadDirectory(path = '') {
    try {
      const result = await getJson<{ root_dir: string; current_path: string; items: FileItem[] }>(`/api/files?path=${encodeURIComponent(path)}`)
      setRoot(result.root_dir); setCurrentPath(result.current_path); setItems(result.items); setError('')
    } catch (err) { setError(err instanceof Error ? err.message : 'Could not load folder') }
  }

  useEffect(() => {
    void loadDirectory()
    void getJson<{ gemini_configured: boolean }>('/api/health').then((data) => setGeminiReady(data.gemini_configured)).catch(() => setError('API server is not running. Start FastAPI and refresh.'))
  }, [])

  async function openPreview(item: FileItem) {
    if (item.is_dir) { await loadDirectory(item.path); setPreview(null); return }
    try { setPreview(await getJson<Preview>(`/api/preview?path=${encodeURIComponent(item.path)}`)); setError('') }
    catch (err) { setError(err instanceof Error ? err.message : 'Preview unavailable') }
  }

  async function uploadFile(event: ChangeEvent<HTMLInputElement>) {
    const inputElement = event.currentTarget
    const file = inputElement.files?.[0]
    if (!file) return
    const form = new FormData()
    form.append('file', file)
    setUploading(true); setUploadMessage(''); setError('')
    try {
      const destination = currentPath || root
      const response = await fetch(`${API}/api/upload?path=${encodeURIComponent(destination)}`, { method: 'POST', body: form })
      const body = await response.json()
      if (!response.ok) throw new Error(body.detail || `Upload failed (${response.status})`)
      await loadDirectory(destination)
      setUploadMessage(`${body.name} uploaded successfully.`)
    } catch (err) {
      setError(err instanceof Error ? err.message : 'File upload failed')
    } finally {
      setUploading(false)
      inputElement.value = ''
    }
  }

  async function sendMessage(event: FormEvent) {
    event.preventDefault()
    const message = input.trim()
    if (!message || busy) return
    setMessages((old) => [...old, { role: 'user', text: message }]); setInput(''); setBusy(true); setError('')
    try {
      const response = await fetch(`${API}/api/chat`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ message }) })
      const body = await response.json()
      if (!response.ok) throw new Error(body.detail || 'Assistant request failed')
      setMessages((old) => [...old, { role: 'assistant', text: body.reply, pending: body.pending_action, data: body.tool_result }])
      if (body.tool_result?.files) await loadDirectory()
    } catch (err) { setInput((current) => current || message); setError(err instanceof Error ? err.message : 'Assistant request failed') }
    finally { setBusy(false) }
  }

  async function decide(pending: Pending, confirmed: boolean) {
    setBusy(true); setError('')
    try {
      const response = await fetch(`${API}/api/confirm`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ action_id: pending.id, confirmed }) })
      const body = await response.json()
      if (!response.ok) throw new Error(body.detail || 'Could not process confirmation')
      setMessages((old) => [...old, { role: 'assistant', text: confirmed ? `Change completed. Backup saved at ${body.result?.backup || 'the backup folder'}.` : 'Cancelled. No file changes were made.' }])
      if (confirmed) { await loadDirectory(); setPreview(null) }
    } catch (err) { setError(err instanceof Error ? err.message : 'Could not process confirmation') }
    finally { setBusy(false) }
  }

  const relative = currentPath && root ? currentPath.slice(root.length).replace(/^[/\\]+/, '') : ''
  const crumbs = relative ? relative.split(/[\\/]/).filter(Boolean) : []
  const goUp = () => {
    if (!relative) return
    const parent = currentPath.replace(/[\\/][^\\/]+$/, '')
    void loadDirectory(parent.length < root.length ? root : parent)
  }

  return <main className="shell">
    <header className="topbar">
      <div className="brand"><div className="brand-icon">F</div><div><strong>filewise</strong><span>LOCAL AI FILE MANAGER</span></div></div>
      <div className="top-actions">
        <label className={`upload-button ${uploading ? 'disabled' : ''}`}>
          {uploading ? 'Uploading…' : 'Upload file'}
          <input type="file" onChange={(event) => void uploadFile(event)} disabled={uploading} />
        </label>
        <div className="status"><i className={geminiReady ? 'dot online' : 'dot'} />{geminiReady ? 'Gemini key configured' : 'Gemini key needed'}<span className="local-badge">PRIVATE · LOCAL FILES</span></div>
      </div>
    </header>
    <section className="workspace">
      <aside className="chat-panel">
        <div className="panel-heading"><div><span className="eyebrow">YOUR WORKSPACE</span><h1>File assistant</h1></div><span className="sparkle">✳</span></div>
        <div className="chat-log">
          {messages.map((message, index) => <div className={`message ${message.role}`} key={index}>
            <div className="avatar">{message.role === 'assistant' ? '✳' : 'Y'}</div>
            <div className="bubble"><p>{message.text}</p>
              {message.pending && <div className="confirm-card"><div className="confirm-title">Review exact change</div><pre>{JSON.stringify(message.pending.preview, null, 2)}</pre><div className="confirm-actions"><button disabled={busy} className="yes" onClick={() => void decide(message.pending!, true)}>Yes, apply</button><button disabled={busy} className="no" onClick={() => void decide(message.pending!, false)}>No, cancel</button></div></div>}
              {message.data != null ? <details className="result-details"><summary>View file results</summary><pre>{JSON.stringify(message.data, null, 2)}</pre></details> : null}
            </div>
          </div>)}
          {busy && <div className="thinking"><span /><span /><span /> Thinking…</div>}
        </div>
        {error && <div className="error-banner">{error}</div>}
        {uploadMessage && <div className="upload-banner">{uploadMessage}</div>}
        <form className="composer" onSubmit={sendMessage}><textarea value={input} onChange={(e) => setInput(e.target.value)} onKeyDown={(e) => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); void sendMessage(e) } }} placeholder="Ask about your files…" rows={2} /><button aria-label="Send" disabled={busy || !input.trim()}>↑</button><small>Enter to send · Shift + Enter for a new line</small></form>
      </aside>

      <section className="files-panel">
        <div className="files-heading"><div><span className="eyebrow">LIVE FILE EXPLORER</span><h2>My files</h2></div><span className="count">{items.length} ITEMS</span></div>
        <div className="pathbar"><button onClick={() => void loadDirectory(root)} title="Go to managed root">⌂</button><span>{root || 'Managed folder'}</span>{crumbs.map((crumb, index) => <span key={`${crumb}${index}`} className="crumb"> / {crumb}</span>)}</div>
        <div className="file-table"><div className="table-label"><span>NAME</span><span>SIZE</span></div>
          {relative && <button className="file-row up-row" onClick={goUp}><span>↰　..</span><span>—</span></button>}
          {items.map((item) => <button className={`file-row ${preview?.path === item.path ? 'selected' : ''}`} key={item.path} onClick={() => void openPreview(item)}><span className="file-name"><span className={`file-icon ${item.is_dir ? 'folder' : ''}`}>{item.is_dir ? '▰' : '▤'}</span>{item.name}</span><span>{item.is_dir ? 'Folder' : formatBytes(item.size_bytes)}</span></button>)}
          {!items.length && <div className="empty-files">This folder is empty.<br/><small>Choose a different managed folder in the local configuration.</small></div>}
        </div>
        <div className="preview-pane"><div className="preview-head"><div><span className="eyebrow">PREVIEW</span><strong>{preview?.name || 'Select a file'}</strong></div>{preview && <span className="file-meta">{preview.mime_type} · {formatBytes(preview.size_bytes)}</span>}</div>
          <div className="preview-content">{preview?.data_url ? <img src={preview.data_url} alt={preview.name} /> : preview?.text ? <pre>{preview.text}</pre> : <div className="preview-placeholder">Select a file to see a local preview.<br/><small>Files are confined to the configured root folder.</small></div>}</div>
        </div>
      </section>
    </section>
    <footer><span>Root directory: <code>{root || '…'}</code></span><span>Files stay on this device unless you opt into Gemini image captions.</span></footer>
  </main>
}

function formatBytes(bytes: number) {
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`
}
