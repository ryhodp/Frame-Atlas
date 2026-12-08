#!/usr/bin/env python3
"""Frame Atlas — local launcher (Mac + Windows), replacing Railway.

Lives in Dropbox at  Frame Atlas/App/  next to a copy of backend/.
The library's master database lives at  Frame Atlas/Library Data/library.db.

Why it copies the database instead of running it straight out of Dropbox:
SQLite needs real file locking and whole-file writes, and Dropbox for
desktop gives neither — it can upload a half-written file, or hand the app an
old one mid-sync. So:

  open  -> copy library.db from Dropbox to ~/FrameAtlas/data on this computer
  run   -> the app works on that local copy (fast, safe)
  every 10 minutes, and on quit -> save a consistent snapshot back to Dropbox

library.db.in-use.txt in Library Data says which computer has it open, so the
other computer warns before opening a stale copy. library.db.saved.json holds a
fingerprint of the last save, so this computer can tell (a) whether Dropbox has
finished downloading the newest copy and (b) whether the other computer saved
over Dropbox while this one had unsaved changes (then nothing is overwritten: the
unsaved copy is kept as its own file in Library Data).

Standard library only, so it runs with any Python 3. The app itself runs in a
private Python environment at ~/FrameAtlas/venv, created on first launch.
"""
import hashlib
import json
import os
import platform
import shutil
import signal
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import socket
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

APP_DIR = os.path.dirname(os.path.abspath(__file__))
BACKEND = os.path.join(APP_DIR, 'backend')
LIB_DIR = os.environ.get('FA_LIBRARY_DIR') or os.path.join(os.path.dirname(APP_DIR), 'Library Data')
CLOUD_DB = os.path.join(LIB_DIR, 'library.db')
SIDECAR = os.path.join(LIB_DIR, 'library.db.saved.json')
LOCK = os.path.join(LIB_DIR, 'library.db.in-use.txt')
ENV_FILE = os.path.join(LIB_DIR, 'frame-atlas.env')

HOME = os.environ.get('FA_HOME') or os.path.join(os.path.expanduser('~'), 'FrameAtlas')
DATA = os.path.join(HOME, 'data')
LOCAL_DB = os.path.join(DATA, 'library.db')
STATE = os.path.join(DATA, 'state.json')
LOG = os.path.join(HOME, 'frame-atlas.log')
LAUNCHER_LOG = os.path.join(HOME, 'launcher.log')
QUIT_FILE = os.path.join(DATA, 'quit.request')
VENV = os.path.join(HOME, 'venv')
VPY = os.path.join(VENV, 'Scripts', 'python.exe') if os.name == 'nt' else os.path.join(VENV, 'bin', 'python')

PORT = int(os.environ.get('FA_PORT', '8080'))
URL = f'http://localhost:{PORT}'
SAVE_EVERY_SECONDS = 600
MACHINE = os.environ.get('FA_MACHINE_NAME') or platform.node() or 'this computer'
OPEN_BROWSER = not os.environ.get('FA_NO_BROWSER')

_save_lock = threading.Lock()
# --app = started from the app icon: no Terminal window, so messages go to a log
# file and anything you need to see or answer comes up as a pop-up.
APP_MODE = '--app' in sys.argv
USE_WINDOW = False  # set once we know the window library works on this computer


def say(msg=''):
    print(msg, flush=True)


def _mac_dialog(msg, buttons, default):
    script = ('on run argv\n display dialog (item 1 of argv) with title "Frame Atlas" '
              f'buttons {{{buttons}}} default button "{default}"\nend run')
    return subprocess.run(['osascript', '-e', script, msg], capture_output=True, text=True).stdout


def alert(msg):
    say(msg)
    if not APP_MODE:
        return
    if os.name == 'nt':
        import ctypes
        ctypes.windll.user32.MessageBoxW(0, msg, 'Frame Atlas', 0x40000)
    elif sys.platform == 'darwin':
        _mac_dialog(msg, '"OK"', 'OK')


def confirm(msg, yes='Open anyway'):
    say(msg)
    if not APP_MODE:
        return input(f'Type OPEN to {yes.lower()} > ').strip().upper() == 'OPEN'
    if os.name == 'nt':
        import ctypes  # Yes/No, "No" preselected
        return ctypes.windll.user32.MessageBoxW(0, f'{msg}\n\n{yes}?', 'Frame Atlas', 0x40134) == 6
    return yes in _mac_dialog(msg, f'"Cancel", "{yes}"', 'Cancel')


def fail(msg):
    alert(msg)
    sys.exit(1)


def read_json(path):
    try:
        with open(path, encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return None


def write_json(path, data):
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, path)


def sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for block in iter(lambda: f.read(1 << 20), b''):
            h.update(block)
    return h.hexdigest()


def quick_check(path):
    conn = sqlite3.connect(f'file:{path}?mode=ro', uri=True)
    try:
        return conn.execute('PRAGMA quick_check').fetchone()[0] == 'ok'
    finally:
        conn.close()


def change_counter(path):
    """SQLite bumps bytes 24-27 of the file on every committed write (rollback
    journal mode, which this app uses) — a free 'did anything change?'."""
    try:
        with open(path, 'rb') as f:
            f.seek(24)
            return f.read(4).hex()
    except OSError:
        return None


def remove_local_journals():
    # A leftover journal from a crash must never be replayed onto a DIFFERENT
    # database file — that would corrupt it. Only called right before the
    # local copy is replaced by a fresh download.
    for ext in ('-journal', '-wal', '-shm'):
        p = LOCAL_DB + ext
        if os.path.exists(p):
            os.remove(p)


# ── setup ────────────────────────────────────────────────────────────────────

def quiet():
    """Windows: stop helper programs from flashing up their own black windows."""
    return {'creationflags': subprocess.CREATE_NO_WINDOW} if os.name == 'nt' else {}


def ensure_venv():
    reqs = [os.path.join(BACKEND, 'requirements.txt'), os.path.join(APP_DIR, 'requirements-local.txt')]
    digest = hashlib.sha256()
    for path in reqs:
        with open(path, 'rb') as f:
            digest.update(f.read())
    req_hash = digest.hexdigest()
    marker = os.path.join(VENV, 'frame-atlas-requirements.sha256')
    if not os.path.exists(VPY):
        if sys.version_info[:2] not in ((3, 11), (3, 12)):
            fail(f'Frame Atlas needs Python 3.11 or 3.12 (this is {platform.python_version()}). '
                 'Install Python 3.12 from python.org, then open Frame Atlas again.')
        threading.Thread(target=alert, daemon=True, args=(
            'First launch on this computer: setting up takes a few minutes. '
            'Your browser will open by itself when it is ready.',)).start()
        subprocess.check_call([sys.executable.replace('pythonw.exe', 'python.exe'), '-m', 'venv', VENV], **quiet())
    if (open(marker).read().strip() if os.path.exists(marker) else '') != req_hash:
        say('Installing the packages Frame Atlas needs...')
        subprocess.check_call([VPY, '-m', 'pip', 'install', '-q', '--upgrade', 'pip'], **quiet())
        subprocess.check_call([VPY, '-m', 'pip', 'install', '-q', '-r', reqs[0], '-r', reqs[1]], **quiet())
        with open(marker, 'w') as f:
            f.write(req_hash)


def load_env():
    env = {}
    if not os.path.exists(ENV_FILE):
        say(f'Note: no settings file at {ENV_FILE}')
        say('      Browsing works, but auto-tagging will not.')
        return env
    with open(ENV_FILE, encoding='utf-8-sig') as f:
        for line in f:
            line = line.rstrip('\r\n')
            if not line or line.lstrip().startswith('#') or '=' not in line:
                continue
            key, value = line.split('=', 1)
            key = key.strip()
            if key.startswith('export '):
                key = key[7:].strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in '"\'' and not value.startswith('"{'):
                value = value[1:-1]
            if key.startswith('RAILWAY_') or key in ('PORT', 'FA_DB_PATH'):
                continue
            env[key] = value
    return env


# ── the library: Dropbox <-> this computer ────────────────────────────────────

def state():
    return read_json(STATE) or {}


def save_to_drive(reason=''):
    """Snapshot the local database (consistent even while the app is running,
    via SQLite's own backup API) and put it in Dropbox. Skips if unchanged."""
    with _save_lock:
        if not os.path.exists(LOCAL_DB):
            return
        st = state()
        counter = change_counter(LOCAL_DB)
        if counter and counter == st.get('saved_counter') and not st.get('force_save'):
            return
        snap = os.path.join(DATA, 'upload.tmp')
        if os.path.exists(snap):
            os.remove(snap)
        src = sqlite3.connect(LOCAL_DB, timeout=60)
        dst = sqlite3.connect(snap)
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()
        if not quick_check(snap):
            say('!! The snapshot failed its integrity check — NOT saved to Dropbox. Your local copy is untouched.')
            return
        digest = sha256(snap)
        if digest != st.get('base_sha'):
            # Noted BEFORE Dropbox is touched: if this process is killed right
            # after uploading, the next launch still knows that save was ours.
            st['pending_sha'] = digest
            write_json(STATE, st)
            staging = CLOUD_DB + '.uploading'
            shutil.copyfile(snap, staging)
            os.replace(staging, CLOUD_DB)
            write_json(SIDECAR, {'sha256': digest, 'size': os.path.getsize(snap),
                                 'saved_by': MACHINE, 'saved_at': datetime.now().isoformat(timespec='seconds')})
            say(f'Saved library to Dropbox{(" (" + reason + ")") if reason else ""} at {datetime.now():%H:%M}.')
        os.remove(snap)
        st.update(base_sha=digest, saved_counter=counter, force_save=False, pending_sha=None)
        write_json(STATE, st)


def download_from_drive():
    side = read_json(SIDECAR) or {}
    expected = side.get('sha256')
    tmp = os.path.join(DATA, 'download.tmp')
    for attempt in range(60):
        shutil.copyfile(CLOUD_DB, tmp)
        digest = sha256(tmp)
        if not expected or digest == expected:
            break
        if attempt == 0:
            say(f"Waiting for Dropbox to finish syncing the copy {side.get('saved_by', 'the other computer')} "
                f"saved at {side.get('saved_at', '?')}...")
        time.sleep(10)
        side = read_json(SIDECAR) or {}
        expected = side.get('sha256')
    else:
        os.remove(tmp)
        fail('Dropbox still has an older copy than the last save. Open Dropbox, let it finish syncing, then try again.')
    if not quick_check(tmp):
        os.remove(tmp)
        fail('The library in Dropbox failed its integrity check. Nothing was changed. Restore one of the backups in Library Data.')
    remove_local_journals()
    os.replace(tmp, LOCAL_DB)
    write_json(STATE, {'base_sha': digest, 'saved_counter': change_counter(LOCAL_DB), 'dirty': False})


def open_library():
    os.makedirs(DATA, exist_ok=True)
    if not os.path.isdir(LIB_DIR):
        fail(f'Cannot find the Library Data folder:\n{LIB_DIR}\nIs Dropbox running and signed in?')

    lock = read_json(LOCK)
    if lock and lock.get('machine') != MACHINE:
        if not confirm(f"Frame Atlas looks OPEN on {lock.get('machine')} (since {lock.get('since')}).\n"
                       'Quit it there first and let Dropbox finish syncing. Only open anyway if '
                       'you are sure that computer is off or Frame Atlas is closed there.'):
            sys.exit(0)

    st = state()
    side = read_json(SIDECAR) or {}
    unsaved = (st.get('dirty') and os.path.exists(LOCAL_DB)
               and (st.get('force_save') or change_counter(LOCAL_DB) != st.get('saved_counter')))
    if unsaved:
        if side.get('sha256') in (None, st.get('base_sha'), st.get('pending_sha')):
            say('Last session on this computer ended before its final save. Saving those changes to Dropbox now...')
            st['force_save'] = True
            write_json(STATE, st)
            save_to_drive('recovered')
            return
        keep = os.path.join(LIB_DIR, f"library-unsaved-{MACHINE}-{datetime.now():%Y-%m-%d-%H%M}.db")
        shutil.copyfile(LOCAL_DB, keep)
        alert('This computer had unsaved changes, but a newer library was saved since. '
              f'Using the newer one. This computer\'s version was kept as:\n{keep}')

    if os.path.exists(CLOUD_DB):
        say('Opening the library from Dropbox...')
        download_from_drive()
    elif os.path.exists(LOCAL_DB):
        say('No library in Dropbox yet — saving this computer\'s copy there.')
        st = state()
        st['force_save'] = True
        write_json(STATE, st)
        save_to_drive('first save')
    else:
        fail(f'No library found at {CLOUD_DB}')


def mark_open():
    write_json(LOCK, {'machine': MACHINE, 'since': datetime.now().isoformat(timespec='seconds')})
    st = state()
    st['dirty'] = True
    write_json(STATE, st)


def mark_closed():
    st = state()
    st['dirty'] = False
    write_json(STATE, st)
    lock = read_json(LOCK)
    if lock and lock.get('machine') == MACHINE:
        os.remove(LOCK)


# ── the app ─────────────────────────────────────────────────────────────────

def healthy():
    try:
        with urllib.request.urlopen(URL + '/api/health', timeout=2) as r:
            return r.status == 200
    except Exception:
        return False


def photo_folder():
    """V99: `Library Data/photos-folder.txt` names the photo folder inside
    Dropbox. Without that file the photos are in Google Drive, as before."""
    pointer = os.path.join(LIB_DIR, 'photos-folder.txt')
    if not os.path.exists(pointer):
        return None
    with open(pointer, encoding='utf-8-sig') as f:
        inside = f.read().strip()
    base = os.environ.get('FA_DROPBOX_ROOT') or dropbox_root()
    path = os.path.join(base, *inside.split('/')) if base else None
    if not path or not os.path.isdir(path):
        fail(f'Cannot find your photos in Dropbox ({inside}).\n'
             'Is Dropbox installed, signed in and finished syncing on this computer?')
    return path


def dropbox_root():
    candidates = [os.path.expanduser('~/.dropbox/info.json')]
    candidates += [os.path.join(os.environ[v], 'Dropbox', 'info.json')
                   for v in ('APPDATA', 'LOCALAPPDATA') if os.environ.get(v)]
    for path in candidates:
        info = read_json(path) or {}
        account = info.get('personal') or info.get('business')
        if account and account.get('path'):
            return account['path']
    return None


def start_app():
    env = {k: v for k, v in os.environ.items() if not k.startswith(('FA_', 'GOOGLE_', 'GEMINI_', 'FLASK_'))}
    env.update(load_env())
    photos = photo_folder()
    if photos:
        env['FA_PHOTOS_DIR'] = photos
    if USE_WINDOW:
        env['FA_WINDOW'] = '1'
    env.update(FA_DB_PATH=LOCAL_DB, FA_AUTO_LOGIN='1', FA_QUIT_FILE=QUIT_FILE, PYTHONUNBUFFERED='1', PYTHONDONTWRITEBYTECODE='1')
    log = open(LOG, 'a', encoding='utf-8')
    log.write(f'\n===== {datetime.now():%Y-%m-%d %H:%M:%S} on {MACHINE} =====\n')
    log.flush()
    code = ("import os, sys, threading; "
            "threading.Thread(target=lambda: (sys.stdin.buffer.read(), os._exit(0)), daemon=True).start(); "
            f"import app; app.app.run(host='127.0.0.1', port={PORT}, debug=False, threaded=True)")
    kwargs = ({'creationflags': subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW}
              if os.name == 'nt' else {'start_new_session': True})
    return subprocess.Popen([VPY, '-c', code], cwd=BACKEND, env=env, stdin=subprocess.PIPE,
                            stdout=log, stderr=subprocess.STDOUT, **kwargs)


def stop_app(proc):
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(20)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def autosave_loop(stop):
    while not stop.wait(SAVE_EVERY_SECONDS):
        try:
            save_to_drive('autosave')
        except Exception as e:
            say(f'!! Autosave failed ({e}). Will try again in 10 minutes.')


def status_server(status):
    """After the app stops, answer on the same address just long enough for the
    browser page to hear whether the save worked."""
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            found = self.path == '/api/local/quit-status'
            body = json.dumps(status if found else {'status': 'closing'}).encode()
            self.send_response(200 if found else 503)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            if found and status['state'] != 'saving':
                status['seen'] = True

        def log_message(self, *args):
            pass
    try:
        server = ThreadingHTTPServer(('127.0.0.1', PORT), Handler)
    except OSError:
        return None
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def wait_for_quit(proc, closing=None):
    """Returns when you ask to quit (closing the window, the Quit button, or
    Enter in Terminal), or the app dies on its own."""
    closing = closing or threading.Event()
    if not APP_MODE and sys.stdin and not sys.stdin.closed:
        def read():
            try:
                input()
                closing.set()
            except (EOFError, OSError):
                pass
        threading.Thread(target=read, daemon=True).start()
    while True:
        asked = closing.wait(0.5)
        if os.path.exists(QUIT_FILE):
            return
        if asked:
            if may_quit():
                return
            closing.clear()
        if proc.poll() is not None:
            alert(f'Frame Atlas stopped unexpectedly. Saving your library now. Details are in {LOG}')
            return


def may_quit():
    """Closing the window asks the same question as the Quit button: is a crop,
    sync or auto-tag still running?"""
    def ask(force):
        req = urllib.request.Request(URL + '/api/local/quit', data=json.dumps({'force': force}).encode(),
                                     headers={'Content-Type': 'application/json'}, method='POST')
        urllib.request.urlopen(req, timeout=10).close()
    try:
        ask(False)
    except urllib.error.HTTPError as e:
        if e.code == 409:
            busy = ' and '.join(json.loads(e.read()).get('busy', []))
            if not confirm(f'Frame Atlas is still {busy}. Quitting now will cut that off.', yes='Quit anyway'):
                return False
            ask(True)
    except Exception:
        pass  # app not answering: nothing to wait for, just save and close
    return True


def open_session():
    """Library from Dropbox -> this computer, then start the app. Returns it."""
    open_library()
    mark_open()
    if os.path.exists(QUIT_FILE):
        os.remove(QUIT_FILE)
    proc = start_app()
    try:
        for _ in range(180):
            if healthy():
                return proc
            if proc.poll() is not None:
                raise RuntimeError('the app stopped while starting')
            time.sleep(1)
        raise RuntimeError('the app did not start within 3 minutes')
    except BaseException as e:
        try:
            with open(LOG, encoding='utf-8', errors='replace') as f:
                say(''.join(f.readlines()[-25:]))
            alert(f'Frame Atlas could not start: {e}. Details are in {LOG}')
        finally:
            stop_app(proc)
            mark_closed()
        sys.exit(1)


def close_session(proc, stop):
    """Stop the app and save to Dropbox. Returns True if the save worked."""
    stop.set()
    say('Closing Frame Atlas and saving your library to Dropbox...')
    stop_app(proc)
    try:
        save_to_drive('on quit')
        mark_closed()
        say('Done. Wait for Dropbox to finish syncing before opening Frame Atlas on the other computer.')
        return True
    except Exception as e:
        alert(f'The final save to Dropbox failed ({e}). Your changes are safe on this computer '
              'and will be saved the next time you open Frame Atlas here.')
        return False


# ── Frame Atlas in its own window ───────────────────────────────────────────

def splash(text):
    return ('<body style="margin:0;height:100vh;display:flex;align-items:center;justify-content:center;'
            'background:#141416;color:#c9c5bd;font:15px -apple-system,Segoe UI,sans-serif">' + text + '</body>')


def allow_fullscreen(window):
    """Mac: presentation mode needs full screen switched on for the window."""
    if sys.platform != 'darwin':
        return
    from PyObjCTools import AppHelper
    from webview.platforms.cocoa import BrowserView

    def enable():
        try:
            BrowserView.instances[window.uid].webview.configuration().preferences().setElementFullscreenEnabled_(True)
        except Exception as e:
            say(f'Full screen could not be enabled: {e}')
    AppHelper.callAfter(enable)


def run_window(webview, after_load=None):
    """The window opens at once; closing it (red button, Cmd+Q, or Quit) saves
    the library to Dropbox and then quits completely."""
    webview.settings['ALLOW_DOWNLOADS'] = True
    window = webview.create_window('Frame Atlas', html=splash('Opening your library…'), width=1440, height=900,
                                   min_size=(900, 600), background_color='#141416', text_select=True)
    closing = threading.Event()
    finished = threading.Event()

    def on_closing():
        if finished.is_set():
            return True
        closing.set()
        return False  # stay open until the save is done
    window.events.closing += on_closing

    def session():
        try:
            allow_fullscreen(window)
            proc = open_session()
            stop = threading.Event()
            threading.Thread(target=autosave_loop, args=(stop,), daemon=True).start()
            say(f'Frame Atlas is running in its own window ({URL})')
            window.load_url(URL)
            if after_load:
                threading.Thread(target=after_load, args=(window,), daemon=True).start()
            wait_for_quit(proc, closing)
            window.load_html(splash('Saving your library to Dropbox…'))
            close_session(proc, stop)
            if os.path.exists(QUIT_FILE):
                os.remove(QUIT_FILE)
        except SystemExit:
            pass
        except Exception as e:
            alert(f'Frame Atlas ran into a problem: {e}. Your changes are kept on this computer.')
        finally:
            finished.set()
            window.destroy()

    webview.start(session, private_mode=False, storage_path=os.path.join(HOME, 'webview'))


# ── start ───────────────────────────────────────────────────────────────────

def in_venv():
    return os.path.realpath(sys.prefix) == os.path.realpath(VENV)


def main():
    global USE_WINDOW
    os.makedirs(HOME, exist_ok=True)
    if APP_MODE:
        sys.stdout = sys.stderr = open(LAUNCHER_LOG, 'a', encoding='utf-8', buffering=1)
    say(f'Frame Atlas  {datetime.now():%Y-%m-%d %H:%M}\n')
    if healthy():
        alert(f'Frame Atlas is already open on this computer.')
        return
    ensure_venv()
    if APP_MODE and not in_venv():
        # The window library lives in Frame Atlas's own Python: carry on there.
        python = os.path.join(VENV, 'Scripts', 'pythonw.exe') if os.name == 'nt' else VPY
        subprocess.Popen([python, os.path.abspath(__file__), '--app'])
        return
    # One launcher at a time, including while another is still starting or saving.
    guard = socket.socket()
    try:
        guard.bind(('127.0.0.1', PORT + 1))
        guard.listen()
    except OSError:
        alert('Frame Atlas is still starting up or saving. Give it a moment, then open it again.')
        return

    if APP_MODE:
        try:
            import webview
            USE_WINDOW = True
        except Exception as e:
            say(f'No app window on this computer ({e}); using the web browser instead.')
    if USE_WINDOW:
        run_window(webview)
        return

    # Fallback: run in the web browser (Terminal use, or no window library).
    proc = open_session()
    stop = threading.Event()

    def on_signal(*_):
        raise KeyboardInterrupt
    names = ('SIGTERM', 'SIGHUP', 'SIGBREAK')
    for name in names:
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), on_signal)
    try:
        threading.Thread(target=autosave_loop, args=(stop,), daemon=True).start()
        say(f'\nFrame Atlas is running: {URL}')
        say('To quit, click Quit at the bottom left inside Frame Atlas.\n')
        if OPEN_BROWSER:
            webbrowser.open(URL)
        wait_for_quit(proc)
    except KeyboardInterrupt:
        pass
    finally:
        # Don't let a second signal (closing a window, shutting down) cut the save off.
        for name in names + ('SIGINT',):
            if hasattr(signal, name):
                signal.signal(getattr(signal, name), signal.SIG_IGN)
        quit_clicked = os.path.exists(QUIT_FILE)
        status = {'state': 'saving'}
        stop_app(proc)
        server = status_server(status) if quit_clicked else None
        status['state'] = 'saved' if close_session(proc, stop) else 'failed'
        if quit_clicked:
            os.remove(QUIT_FILE)
        if server:
            for _ in range(60):
                if status.get('seen'):
                    break
                time.sleep(0.25)
            server.shutdown()
            server.server_close()


if __name__ == '__main__':
    main()
