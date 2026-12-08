import { useEffect, useState } from 'react'
import { createPortal } from 'react-dom'
import { PAGE_BG, onSurface, onSurfaceFaint, outline, white, withAlpha } from '../theme'

// V97: the Quit button for Frame Atlas running on your own computer. Quitting
// is what saves the library back to Dropbox, so the screen that follows
// only says "saved" once the launcher has confirmed it.

// V99: true when the photos live in a folder on this computer (Dropbox).
export function usePhotoFolder() {
  const [folder, setFolder] = useState(false)
  useEffect(() => {
    fetch('/api/local')
      .then(r => r.json())
      .then(d => setFolder(!!d.photo_folder))
      .catch(() => {})
  }, [])
  return folder
}

export function useLocalMode() {
  const [local, setLocal] = useState(false)
  useEffect(() => {
    fetch('/api/local')
      .then(r => r.json())
      .then(d => setLocal(!!d.local))
      .catch(() => {})
  }, [])
  return local
}

const MESSAGES = {
  saving: ['Saving your library to Dropbox…', 'Keep this computer on for a moment.'],
  saved: ['Saved. Frame Atlas is closed.', 'You can close this tab. Let Dropbox finish syncing before opening Frame Atlas on your other computer.'],
  failed: ['The save to Dropbox didn’t finish.', 'Your changes are safe on this computer. Open Frame Atlas here again and it will save them.'],
  unknown: ['Frame Atlas has closed, but couldn’t confirm the save.', 'Open Frame Atlas on this computer again to make sure everything is saved.'],
}

const wait = ms => new Promise(resolve => setTimeout(resolve, ms))

function QuitButton() {
  const [state, setState] = useState(null) // null = not quitting

  const watchSave = async () => {
    let misses = 0
    while (misses < 40) {
      await wait(500)
      try {
        const data = await (await fetch('/api/local/quit-status', { cache: 'no-store' })).json()
        if (data.state === 'saved' || data.state === 'failed') return setState(data.state)
        misses = data.state === 'saving' ? 0 : misses + 1
      } catch {
        misses += 1 // the app is between stopping and answering again
      }
    }
    setState('unknown')
  }

  const quit = async (force = false) => {
    try {
      const res = await fetch('/api/local/quit', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ force }),
      })
      if (res.status === 409) {
        const { busy } = await res.json()
        if (window.confirm(`Frame Atlas is still ${busy.join(' and ')}. Quitting now will cut that off. Quit anyway?`)) quit(true)
        return
      }
      if (!res.ok) throw new Error(`quit failed: ${res.status}`)
      setState('saving')
      watchSave()
    } catch (err) {
      console.warn(err)
      window.alert('Couldn’t reach Frame Atlas to quit. It may already be closed.')
    }
  }

  return (
    <>
      <button
        onClick={() => quit()}
        title="Save to Dropbox and quit"
        style={{
          background: 'none', border: `1px solid ${withAlpha(white, 0.12)}`, color: onSurfaceFaint,
          borderRadius: '6px', padding: '5px 9px', fontSize: '11px', cursor: 'pointer', fontFamily: 'inherit', flexShrink: 0,
        }}
      >
        Quit
      </button>
      {state && createPortal(
        <div role="status" style={{
          position: 'fixed', inset: 0, zIndex: 10000, background: PAGE_BG,
          display: 'flex', alignItems: 'center', justifyContent: 'center', padding: '24px',
        }}>
          <div style={{ textAlign: 'center', maxWidth: '400px' }}>
            <p style={{ color: onSurface, fontSize: '16px', marginBottom: '8px' }}>{MESSAGES[state][0]}</p>
            <p style={{ color: outline, fontSize: '13px', lineHeight: 1.6 }}>{MESSAGES[state][1]}</p>
          </div>
        </div>,
        document.body,
      )}
    </>
  )
}

export default QuitButton
