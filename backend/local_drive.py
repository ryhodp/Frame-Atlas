"""A stand-in for Google Drive that works on a folder on this computer (V99).

When FA_PHOTOS_DIR is set, drive.get_drive_service() hands out the object here
instead of a Google client. It answers the same handful of calls the app makes
(list, get, get_media, create, update, delete), so sync, upload, crop, delete
and the monthly backup run the same code they always did. The folder is a
Dropbox folder, and Dropbox does the cloud copying.

The one thing a folder lacks is Drive's permanent file ID: a path changes when
a file is moved or renamed. The `local_files` table supplies it, mapping each ID
(including the original Google IDs of migrated photos) to where the file is now.
A renamed or moved file is recognised by its contents, so it keeps its tags.
"""

import hashlib
import json
import mimetypes
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import unicodedata
import uuid

import httplib2

from core import get_db

FOLDER_MIME = 'application/vnd.google-apps.folder'
RESERVED_FOLDERS = ('_Removed', '_Backups')
IMAGE_TYPES = {'.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.jfif': 'image/jpeg',
               '.png': 'image/png', '.webp': 'image/webp', '.gif': 'image/gif',
               '.avif': 'image/avif'}

_lock = threading.RLock()


def photos_dir():
    return os.environ.get('FA_PHOTOS_DIR') or None


def enabled():
    return photos_dir() is not None


def _root():
    root = photos_dir()
    if not root or not os.path.isdir(root):
        raise RuntimeError(f'The photo folder is not there: {root}. Is Dropbox running and signed in?')
    return root


def _abs(rel):
    return os.path.join(_root(), *rel.split('/')) if rel else _root()


def _key(rel):
    """Mac and Windows can spell the same name differently (accents, capitals)."""
    return unicodedata.normalize('NFC', rel).casefold()


def _mime(name):
    ext = os.path.splitext(name)[1].lower()
    return IMAGE_TYPES.get(ext) or mimetypes.guess_type(name)[0] or 'application/octet-stream'


def md5_of(path):
    digest = hashlib.md5()
    with open(path, 'rb') as fh:
        for block in iter(lambda: fh.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def safe_name(name):
    """A file name that both Mac and Windows accept, or Dropbox can't sync it."""
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '-', name or '').strip().rstrip('. ').lstrip('.')
    stem, ext = os.path.splitext(name)
    if re.fullmatch(r'(?i)con|prn|aux|nul|com\d|lpt\d', stem):
        stem += '_'
    return (stem[:150] + ext) or 'image'


def unique_name(folder, name):
    taken = {_key(n) for n in os.listdir(folder)}
    stem, ext = os.path.splitext(name)
    candidate, n = name, 2
    while _key(candidate) in taken:
        candidate, n = f'{stem} ({n}){ext}', n + 1
    return candidate


def ensure_table(conn):
    conn.execute('''CREATE TABLE IF NOT EXISTS local_files (
        file_id TEXT PRIMARY KEY, rel_path TEXT NOT NULL, md5 TEXT,
        size INTEGER, mtime_ns INTEGER, link TEXT)''')


def _db():
    conn = get_db()
    ensure_table(conn)
    return conn


def record(conn, file_id, rel, md5=None):
    stat = os.stat(_abs(rel))
    conn.execute('''INSERT INTO local_files (file_id, rel_path, md5, size, mtime_ns)
        VALUES (?, ?, ?, ?, ?) ON CONFLICT(file_id) DO UPDATE SET
        rel_path = excluded.rel_path, md5 = excluded.md5,
        size = excluded.size, mtime_ns = excluded.mtime_ns''',
        (file_id, rel, md5 or md5_of(_abs(rel)), stat.st_size, stat.st_mtime_ns))


def _lookup(file_id):
    conn = _db()
    row = conn.execute('SELECT * FROM local_files WHERE file_id = ?', (file_id,)).fetchone()
    conn.close()
    if not row or not os.path.isfile(_abs(row['rel_path'])):
        raise FileNotFoundError(f'File not found in the photo folder (id {file_id})')
    return dict(row)


def _walk():
    """Every visible file in the photo folder, as '/'-separated relative paths."""
    root = _root()
    for folder, subfolders, names in os.walk(root):
        subfolders[:] = [d for d in subfolders if not d.startswith('.')]
        for name in names:
            if name.startswith('.') or name.lower() in ('desktop.ini', 'thumbs.db'):
                continue
            yield os.path.relpath(os.path.join(folder, name), root).replace(os.sep, '/')


def refresh_index():
    """Bring local_files up to date with what is really in the folder."""
    with _lock:
        on_disk = {_key(rel): rel for rel in _walk()}
        conn = _db()
        rows = [dict(r) for r in conn.execute('SELECT * FROM local_files')]
        claimed, missing = set(), []

        for row in rows:
            key = _key(row['rel_path'])
            if key not in on_disk or key in claimed:
                missing.append(row)
                continue
            claimed.add(key)
            rel = on_disk[key]
            stat = os.stat(_abs(rel))
            if (stat.st_size, stat.st_mtime_ns) != (row['size'], row['mtime_ns']) or rel != row['rel_path']:
                record(conn, row['file_id'], rel)
                conn.commit()

        # A file we don't know: either one of the missing ones under a new name,
        # or genuinely new.
        by_md5 = {}
        for row in missing:
            by_md5.setdefault(row['md5'], []).append(row)
        for key, rel in sorted(on_disk.items()):
            if key in claimed:
                continue
            in_reserved = rel.split('/')[0] in RESERVED_FOLDERS
            if in_reserved and not missing:
                continue
            digest = md5_of(_abs(rel))
            if by_md5.get(digest):
                found = by_md5[digest].pop()
                missing.remove(found)
                record(conn, found['file_id'], rel, digest)
            elif not in_reserved:
                record(conn, f'local-{uuid.uuid4().hex}', rel, digest)
            conn.commit()

        # Sync removes library rows for files it can't see. A half-downloaded
        # Dropbox folder looks exactly like that, so stop before it happens.
        library = {r[0] for r in conn.execute('SELECT drive_file_id FROM images')}
        known = {r[0] for r in conn.execute('SELECT file_id FROM local_files')}
        conn.close()
        gone = len(library & {row['file_id'] for row in missing}) + len(library - known)
        if gone > max(20, len(library) // 50):
            raise RuntimeError(
                f'{gone} photos in your library are not in the photo folder, so nothing was changed. '
                'Dropbox may still be downloading. Wait for it to finish, then sync again.')


def _folder_rel(folder_id):
    """'dir:<path>' is a subfolder; any other ID means the photo folder itself."""
    return folder_id[4:] if folder_id.startswith('dir:') else ''


class _Call:
    def __init__(self, fn):
        self._fn = fn

    def execute(self):
        return self._fn()


class _Download:
    """Looks enough like a Google download request for MediaIoBaseDownload."""

    def __init__(self, file_id):
        self.uri = f'local://{file_id}'
        self.headers = {}
        self.http = self
        self._file_id = file_id

    def request(self, uri, method='GET', body=None, headers=None, **kwargs):
        with open(_abs(_lookup(self._file_id)['rel_path']), 'rb') as fh:
            data = fh.read()
        return httplib2.Response({'status': '200', 'content-length': str(len(data))}), data


def _media_bytes(media_body):
    return media_body.getbytes(0, media_body.size())


def _write(path, data):
    """Swap the new contents in whole, so Dropbox never uploads half a photo."""
    tmp = os.path.join(os.path.dirname(path), f'.fa-tmp-{uuid.uuid4().hex}')
    with open(tmp, 'wb') as fh:
        fh.write(data)
    try:
        for attempt in range(10):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:  # Windows, while Dropbox is reading it
                if attempt == 9:
                    raise
                time.sleep(0.5)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


class _Files:
    def list(self, q='', **kwargs):
        def run():
            parent = re.search(r"'([^']*)' in parents", q)
            rel = _folder_rel(parent.group(1) if parent else '')
            wanted = re.search(r"name = '([^']*)'", q)
            if not rel and not wanted:
                refresh_index()
            folder = _abs(rel)
            conn = _db()
            ids = {_key(r['rel_path']): r for r in conn.execute('SELECT * FROM local_files')}
            conn.close()
            found = []
            for entry in sorted(os.scandir(folder), key=lambda e: e.name):
                if entry.name.startswith('.') or (wanted and entry.name != wanted.group(1)):
                    continue
                child = f'{rel}/{entry.name}' if rel else entry.name
                if entry.is_dir():
                    found.append({'id': f'dir:{child}', 'name': entry.name, 'mimeType': FOLDER_MIME})
                elif _key(child) in ids:
                    row = ids[_key(child)]
                    found.append({'id': row['file_id'], 'name': entry.name, 'mimeType': _mime(entry.name),
                                  'size': str(row['size']), 'md5Checksum': row['md5']})
            return {'files': found}
        return _Call(run)

    def get(self, fileId, **kwargs):
        def run():
            if fileId.startswith('dir:'):
                return {'id': fileId, 'name': fileId.rsplit('/', 1)[-1][-200:], 'mimeType': FOLDER_MIME}
            row = _lookup(fileId)
            parent, _, name = row['rel_path'].rpartition('/')
            return {'id': fileId, 'name': name, 'mimeType': _mime(name),
                    'parents': [f'dir:{parent}'], 'md5Checksum': row['md5']}
        return _Call(run)

    def get_media(self, fileId, **kwargs):
        return _Download(fileId)

    def create(self, body, media_body=None, **kwargs):
        def run():
            with _lock:
                parent = _folder_rel((body.get('parents') or [''])[0])
                folder = _abs(parent)
                if body.get('mimeType') == FOLDER_MIME:
                    os.makedirs(os.path.join(folder, body['name']), exist_ok=True)
                    return {'id': f"dir:{parent}/{body['name']}" if parent else f"dir:{body['name']}"}
                name = unique_name(folder, safe_name(body['name']))
                rel = f'{parent}/{name}' if parent else name
                _write(_abs(rel), _media_bytes(media_body))
                file_id = f'local-{uuid.uuid4().hex}'
                conn = _db()
                record(conn, file_id, rel)
                md5 = conn.execute('SELECT md5 FROM local_files WHERE file_id = ?', (file_id,)).fetchone()[0]
                conn.commit()
                conn.close()
                return {'id': file_id, 'md5Checksum': md5}
        return _Call(run)

    def update(self, fileId, addParents=None, media_body=None, **kwargs):
        def run():
            with _lock:
                rel = _lookup(fileId)['rel_path']
                if addParents:
                    parent = _folder_rel(addParents)
                    os.makedirs(_abs(parent), exist_ok=True)
                    name = unique_name(_abs(parent), rel.rsplit('/', 1)[-1])
                    moved = f'{parent}/{name}' if parent else name
                    os.rename(_abs(rel), _abs(moved))
                    rel = moved
                if media_body is not None:
                    _write(_abs(rel), _media_bytes(media_body))
                conn = _db()
                record(conn, fileId, rel)
                md5 = conn.execute('SELECT md5 FROM local_files WHERE file_id = ?', (fileId,)).fetchone()[0]
                conn.commit()
                conn.close()
                return {'id': fileId, 'md5Checksum': md5}
        return _Call(run)

    def delete(self, fileId, **kwargs):
        def run():
            with _lock:
                rel = _lookup(fileId)['rel_path']
                # The app only ever permanently deletes its own old backups.
                if not rel.startswith('_Backups/'):
                    raise RuntimeError('Refusing to permanently delete a photo')
                os.remove(_abs(rel))
                conn = _db()
                conn.execute('DELETE FROM local_files WHERE file_id = ?', (fileId,))
                conn.commit()
                conn.close()
                return {}
        return _Call(run)


class LocalDrive:
    def files(self):
        return _Files()


def service():
    _root()
    return LocalDrive()


# ── Links for Obsidian ───────────────────────────────────────────────────────

def dropbox_root():
    """Where the Dropbox folder is on this computer, from Dropbox's own settings."""
    if os.environ.get('FA_DROPBOX_ROOT'):
        return os.environ['FA_DROPBOX_ROOT']
    candidates = [os.path.expanduser('~/.dropbox/info.json')]
    candidates += [os.path.join(os.environ[v], 'Dropbox', 'info.json')
                   for v in ('APPDATA', 'LOCALAPPDATA') if os.environ.get(v)]
    for path in candidates:
        try:
            with open(path, encoding='utf-8') as fh:
                info = json.load(fh)
        except (OSError, ValueError):
            continue
        account = info.get('personal') or info.get('business')
        if account and account.get('path'):
            return account['path']
    return None


def _rclone():
    # An app opened from the Dock or Start menu doesn't see the Terminal's PATH.
    found = shutil.which('rclone')
    for path in ('/opt/homebrew/bin/rclone', '/usr/local/bin/rclone'):
        found = found or (path if os.path.exists(path) else None)
    if not found:
        raise RuntimeError('rclone is not installed on this computer, so a Dropbox link cannot be made.')
    return found


def share_link(file_id):
    """A direct Dropbox link to the picture. It keeps working after a crop or a move."""
    row = _lookup(file_id)
    if row['link']:
        return row['link']
    base = dropbox_root()
    inside = os.path.relpath(_abs(row['rel_path']), base) if base else '..'
    if inside.startswith('..'):
        raise RuntimeError('The photo folder is not inside Dropbox.')
    remote = f"{os.environ.get('FA_RCLONE_REMOTE', 'dropbox')}:{inside.replace(os.sep, '/')}"
    flags = {'creationflags': subprocess.CREATE_NO_WINDOW} if sys.platform == 'win32' else {}
    result = subprocess.run([_rclone(), 'link', remote], capture_output=True, text=True,
                            timeout=90, **flags)
    url = result.stdout.strip()
    if result.returncode != 0 or not url.startswith('https://'):
        if 'not_found' in result.stderr:
            raise RuntimeError('Dropbox is still uploading this photo. Try again in a minute.')
        raise RuntimeError(f'Dropbox could not make a link: {result.stderr.strip()[-300:]}')
    url = url.replace('dl=0', 'raw=1')
    conn = _db()
    conn.execute('UPDATE local_files SET link = ? WHERE file_id = ?', (url, file_id))
    conn.commit()
    conn.close()
    return url


def copy_to_clipboard(text):
    # Done here rather than in the page: the app window refuses a clipboard
    # write that happens after waiting for Dropbox.
    if sys.platform == 'darwin':
        subprocess.run(['pbcopy'], input=text.encode('utf-8'), check=True)
    elif sys.platform == 'win32':
        subprocess.run(['clip'], input=text.encode('utf-16'), check=True,
                       creationflags=subprocess.CREATE_NO_WINDOW)
    else:
        raise RuntimeError('Copying is only supported on Mac and Windows.')
