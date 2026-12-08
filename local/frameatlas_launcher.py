#!/usr/bin/env python3
"""Frame Atlas — local launcher (Mac + Windows), replacing Railway.

Lives in Google Drive at  Frame Atlas/App/  next to a copy of backend/.
The library's master database lives at  Frame Atlas/Library Data/library.db.

Why it copies the database instead of running it straight out of Drive:
SQLite needs real file locking and whole-file writes, and Google Drive for
desktop gives neither — it can upload a half-written file, or hand the app an
old one mid-sync. So:

  open  -> copy library.db from Drive to ~/FrameAtlas/data on this computer
  run   -> the app works on that local copy (fast, safe)
  every 10 minutes, and on quit -> save a consistent snapshot back to Drive

library.db.in-use.txt in Library Data says which computer has it open, so the
other computer warns before opening a stale copy. library.db.saved.json holds a
fingerprint of the last save, so this computer can tell (a) whether Drive has
finished downloading the newest copy and (b) whether the other computer saved
over Drive while this one had unsaved changes (then nothing is overwritten: the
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
import urllib.request
import webbrowser
from datetime import datetime

APP_DIR = os.path.dirname(os.path.abspath(__file__))
BACKEND = os.path.join(APP_DIR, 'backend')
LIB_DIR = os.environ.get('FA_LIBRARY_DIR') or os.path.join(os.path.dirname(APP_DIR), 'Library Data')
DRIVE_DB = os.path.join(LIB_DIR, 'library.db')
SIDECAR = os.path.join(LIB_DIR, 'library.db.saved.json')
LOCK = os.path.join(LIB_DIR, 'library.db.in-use.txt')
ENV_FILE = os.path.join(LIB_DIR, 'frame-atlas.env')

HOME = os.environ.get('FA_HOME') or os.path.join(os.path.expanduser('~'), 'FrameAtlas')
DATA = os.path.join(HOME, 'data')
LOCAL_DB = os.path.join(DATA, 'library.db')
STATE = os.path.join(DATA, 'state.json')
LOG = os.path.join(HOME, 'frame-atlas.log')
VENV = os.path.join(HOME, 'venv')
VPY = os.path.join(VENV, 'Scripts', 'python.exe') if os.name == 'nt' else os.path.join(VENV, 'bin', 'python')

PORT = int(os.environ.get('FA_PORT', '8080'))
URL = f'http://localhost:{PORT}'
SAVE_EVERY_SECONDS = 600
MACHINE = os.environ.get('FA_MACHINE_NAME') or platform.node() or 'this computer'
OPEN_BROWSER = not os.environ.get('FA_NO_BROWSER')

_save_lock = threading.Lock()


def say(msg=''):
    print(msg, flush=True)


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

def ensure_venv():
    req = os.path.join(BACKEND, 'requirements.txt')
    with open(req, 'rb') as f:
        req_hash = hashlib.sha256(f.read()).hexdigest()
    marker = os.path.join(VENV, 'frame-atlas-requirements.sha256')
    if not os.path.exists(VPY):
        if sys.version_info[:2] not in ((3, 11), (3, 12)):
            say(f'Frame Atlas needs Python 3.11 or 3.12 (this is {platform.python_version()}).')
            say('Install Python 3.12 from python.org, then open Frame Atlas again.')
            sys.exit(1)
        say('First launch on this computer: setting up Frame Atlas (a few minutes, once)...')
        subprocess.check_call([sys.executable, '-m', 'venv', VENV])
    if (open(marker).read().strip() if os.path.exists(marker) else '') != req_hash:
        say('Installing the packages Frame Atlas needs...')
        subprocess.check_call([VPY, '-m', 'pip', 'install', '-q', '--upgrade', 'pip'])
        subprocess.check_call([VPY, '-m', 'pip', 'install', '-q', '-r', req])
        with open(marker, 'w') as f:
            f.write(req_hash)


def load_env():
    env = {}
    if not os.path.exists(ENV_FILE):
        say(f'Note: no settings file at {ENV_FILE}')
        say('      Browsing works, but Drive sync, full-size photos and auto-tagging will not.')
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


# ── the library: Drive <-> this computer ────────────────────────────────────

def state():
    return read_json(STATE) or {}


def save_to_drive(reason=''):
    """Snapshot the local database (consistent even while the app is running,
    via SQLite's own backup API) and put it in Drive. Skips if unchanged."""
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
            say('!! The snapshot failed its integrity check — NOT saved to Drive. Your local copy is untouched.')
            return
        digest = sha256(snap)
        if digest != st.get('base_sha'):
            staging = DRIVE_DB + '.uploading'
            shutil.copyfile(snap, staging)
            os.replace(staging, DRIVE_DB)
            write_json(SIDECAR, {'sha256': digest, 'size': os.path.getsize(snap),
                                 'saved_by': MACHINE, 'saved_at': datetime.now().isoformat(timespec='seconds')})
            say(f'Saved library to Google Drive{(" (" + reason + ")") if reason else ""} at {datetime.now():%H:%M}.')
        os.remove(snap)
        st.update(base_sha=digest, saved_counter=counter, force_save=False)
        write_json(STATE, st)


def download_from_drive():
    side = read_json(SIDECAR) or {}
    expected = side.get('sha256')
    tmp = os.path.join(DATA, 'download.tmp')
    for attempt in range(60):
        shutil.copyfile(DRIVE_DB, tmp)
        digest = sha256(tmp)
        if not expected or digest == expected:
            break
        if attempt == 0:
            say(f"Waiting for Google Drive to finish syncing the copy {side.get('saved_by', 'the other computer')} "
                f"saved at {side.get('saved_at', '?')}...")
        time.sleep(10)
        side = read_json(SIDECAR) or {}
        expected = side.get('sha256')
    else:
        say('!! Drive still has an older copy than the last save. Open Google Drive, let it finish syncing, then try again.')
        os.remove(tmp)
        sys.exit(1)
    if not quick_check(tmp):
        say('!! The library in Drive failed its integrity check. Nothing was changed. Restore one of the backups in Library Data.')
        os.remove(tmp)
        sys.exit(1)
    remove_local_journals()
    os.replace(tmp, LOCAL_DB)
    write_json(STATE, {'base_sha': digest, 'saved_counter': change_counter(LOCAL_DB), 'dirty': False})


def open_library():
    os.makedirs(DATA, exist_ok=True)
    if not os.path.isdir(LIB_DIR):
        say(f'!! Cannot find the Library Data folder: {LIB_DIR}\n   Is Google Drive running and signed in?')
        sys.exit(1)

    lock = read_json(LOCK)
    if lock and lock.get('machine') != MACHINE:
        say(f"Frame Atlas looks OPEN on {lock.get('machine')} (since {lock.get('since')}).")
        say('Quit it there first (press Enter in its window) and let Google Drive finish syncing.')
        say('If that computer is off or crashed and you are sure, type OPEN to continue anyway.')
        if input('> ').strip().upper() != 'OPEN':
            sys.exit(0)

    st = state()
    side = read_json(SIDECAR) or {}
    if st.get('dirty') and os.path.exists(LOCAL_DB):
        if side.get('sha256') in (None, st.get('base_sha')):
            say('Last session on this computer ended before its final save. Saving those changes to Drive now...')
            st['force_save'] = True
            write_json(STATE, st)
            save_to_drive('recovered')
            return
        keep = os.path.join(LIB_DIR, f"library-unsaved-{MACHINE}-{datetime.now():%Y-%m-%d-%H%M}.db")
        shutil.copyfile(LOCAL_DB, keep)
        say('!! This computer had unsaved changes, but the other computer saved a newer library since.')
        say(f'   Using the newer one. This computer\'s version was kept as:\n   {keep}')

    if os.path.exists(DRIVE_DB):
        say('Opening the library from Google Drive...')
        download_from_drive()
    elif os.path.exists(LOCAL_DB):
        say('No library in Drive yet — saving this computer\'s copy there.')
        st = state()
        st['force_save'] = True
        write_json(STATE, st)
        save_to_drive('first save')
    else:
        say(f'!! No library found at {DRIVE_DB}')
        sys.exit(1)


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


def start_app():
    env = {k: v for k, v in os.environ.items() if not k.startswith(('FA_', 'GOOGLE_', 'GEMINI_', 'FLASK_'))}
    env.update(load_env())
    env.update(FA_DB_PATH=LOCAL_DB, FA_AUTO_LOGIN='1', PYTHONUNBUFFERED='1', PYTHONDONTWRITEBYTECODE='1')
    log = open(LOG, 'a', encoding='utf-8')
    log.write(f'\n===== {datetime.now():%Y-%m-%d %H:%M:%S} on {MACHINE} =====\n')
    log.flush()
    code = f"import app; app.app.run(host='127.0.0.1', port={PORT}, debug=False, threaded=True)"
    kwargs = {'creationflags': subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == 'nt' else {'start_new_session': True}
    return subprocess.Popen([VPY, '-c', code], cwd=BACKEND, env=env, stdout=log, stderr=subprocess.STDOUT, **kwargs)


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


def main():
    say('Frame Atlas\n')
    if healthy():
        say(f'Frame Atlas is already open on this computer: {URL}')
        if OPEN_BROWSER:
            webbrowser.open(URL)
        return
    os.makedirs(HOME, exist_ok=True)
    ensure_venv()
    open_library()
    mark_open()

    proc = start_app()
    stop = threading.Event()

    def on_signal(*_):
        raise KeyboardInterrupt
    for name in ('SIGTERM', 'SIGHUP', 'SIGBREAK'):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), on_signal)

    try:
        for _ in range(180):
            if healthy():
                break
            if proc.poll() is not None:
                raise RuntimeError('the app stopped while starting')
            time.sleep(1)
        else:
            raise RuntimeError('the app did not start within 3 minutes')
        threading.Thread(target=autosave_loop, args=(stop,), daemon=True).start()
        say(f'\nFrame Atlas is running: {URL}')
        say('Leave this window open while you use it.')
        say('To QUIT: come back here and press Enter (this saves your library to Drive).\n')
        if OPEN_BROWSER:
            webbrowser.open(URL)
        try:
            input()
        except EOFError:
            proc.wait()
    except KeyboardInterrupt:
        pass
    except Exception as e:
        say(f'\n!! Frame Atlas could not start: {e}. Last lines of {LOG}:')
        with open(LOG, encoding='utf-8', errors='replace') as f:
            say(''.join(f.readlines()[-25:]))
    finally:
        stop.set()
        say('Closing Frame Atlas and saving your library to Google Drive...')
        stop_app(proc)
        try:
            save_to_drive('on quit')
            mark_closed()
            say('Done. Wait for Google Drive to finish syncing before opening Frame Atlas on the other computer.')
        except Exception as e:
            say(f'!! Final save failed ({e}). Your changes are safe on this computer and will be saved next time you open Frame Atlas here.')


if __name__ == '__main__':
    main()
