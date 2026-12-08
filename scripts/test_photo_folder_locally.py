"""
Frame Atlas — local test for V99: photos in a folder on this computer
(Dropbox) instead of Google Drive.

Runs the real app against a throwaway folder and does everything a person does:
sync, upload, view full size, download, crop, delete, bulk delete, rename a file
in Finder, back up the library, and copy an Obsidian link. Only rclone, the
clipboard and the AI tagger are faked.

Usage (from the frame-atlas folder):
    python scripts/test_photo_folder_locally.py
"""

import importlib.util
import io
import os
import shutil
import subprocess
import sys
import tempfile
import time

REPO = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, os.path.join(REPO, 'backend'))

tmp = tempfile.mkdtemp()
dropbox = os.path.join(tmp, 'Dropbox')
photos = os.path.join(dropbox, 'Frame Atlas Photos')
os.makedirs(os.path.join(photos, 'Subfolder'))
os.environ['FA_DB_PATH'] = os.path.join(tmp, 'library.db')
os.environ['FA_PHOTOS_DIR'] = photos
os.environ['FA_DROPBOX_ROOT'] = dropbox
os.environ['FA_AUTO_LOGIN'] = '1'
for name in ('GOOGLE_DRIVE_CREDENTIALS', 'GEMINI_API_KEY'):
    os.environ.pop(name, None)

from PIL import Image, ImageDraw


def picture(seed, size=(640, 400)):
    img = Image.new('RGB', size, ((seed * 70) % 255, (seed * 130) % 255, (seed * 40) % 255))
    draw = ImageDraw.Draw(img)
    for i in range(6):
        x = (seed * 97 + i * 83) % (size[0] - 60)
        y = (seed * 53 + i * 61) % (size[1] - 60)
        draw.ellipse([x, y, x + 40 + i * 9, y + 40 + i * 7], fill=(255 - i * 40, i * 40, (seed * 30) % 255))
    out = io.BytesIO()
    img.save(out, 'JPEG', quality=92)
    return out.getvalue()


def put(rel, data):
    with open(os.path.join(photos, *rel.split('/')), 'wb') as fh:
        fh.write(data)


spec = importlib.util.spec_from_file_location('fa_photo_folder', os.path.join(REPO, 'backend', 'app.py'))
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
mod.tagging.trigger_tagging = lambda *a, **k: None
local_drive = mod.drive.local_drive
sync = mod.sync

clipboard = []
local_drive.copy_to_clipboard = clipboard.append
local_drive._rclone = lambda: 'rclone'
rclone_calls = []


def fake_run(cmd, **kwargs):
    rclone_calls.append(cmd[-1])
    return subprocess.CompletedProcess(cmd, 0, 'https://www.dropbox.com/scl/fi/abc/x.jpg?rlkey=k&dl=0\n', '')


local_drive.subprocess.run = fake_run

failures = []


def check(label, ok, extra=''):
    print(f"  {'PASS' if ok else 'FAIL'}  {label}" + (f'  ({extra})' if extra and not ok else ''))
    if not ok:
        failures.append(label)


def rows():
    conn = mod.get_db()
    out = {r['filename']: dict(r) for r in conn.execute('SELECT * FROM images')}
    conn.close()
    return out


def files(sub=''):
    folder = os.path.join(photos, sub)
    return sorted(f for f in os.listdir(folder) if os.path.isfile(os.path.join(folder, f))) if os.path.isdir(folder) else []


conn = mod.get_db()
conn.execute("INSERT OR IGNORE INTO users (id, email, password_hash, role) VALUES (1, 'a@b.c', 'x', 'admin')")
conn.commit()
conn.close()

client = mod.app.test_client()
BASE = {'base_url': 'http://127.0.0.1:8080'}
with client.session_transaction(**BASE) as s:
    s['user_id'] = 1
    s['role'] = 'admin'


def get(url):
    return client.get(url, **BASE)


def post(url, **kw):
    return client.post(url, **kw, **BASE)


def run_sync():
    sync.sync_folder_worker('1LHPVyo3QjOEcizc1Io2UVjxzX4FQ7yDG', 1)
    return sync.sync_state


time.sleep(0.5)  # let the boot-time reconcile finish

# ── Sync ──
put('one.jpg', picture(1))
put('two.jpg', picture(2))
put('Subfolder/three.jpg', picture(3))
state = run_sync()
check('sync imports photos, including subfolders', sorted(rows()) == ['one.jpg', 'three.jpg', 'two.jpg'],
      f"{sorted(rows())} {state['errors']}")
run_sync()
check('a second sync changes nothing', len(rows()) == 3 and sync.sync_state['new_count'] == 0)

# ── Upload ──
check('sign-in is not asked for', get('/api/auth/status').get_json()['signed_in'] is True)
res = post('/api/upload', data={'files': [(io.BytesIO(picture(4)), 'four.jpg'), (io.BytesIO(picture(5)), 'what? a:name.jpg')]},
           content_type='multipart/form-data')
results = res.get_json()['results']
check('upload writes into the folder', [r['status'] for r in results] == ['uploaded', 'uploaded'], str(results))
check('upload makes names Windows can sync', 'four.jpg' in files() and 'what- a-name.jpg' in files(), str(files()))
run_sync()
check('uploaded photos are not imported twice', len(rows()) == 5, str(sorted(rows())))

# ── Full size + download ──
one = rows()['one.jpg']
res = get(f"/api/images/{one['id']}/full")
check('full-size view streams the file', res.status_code == 200 and res.data == picture(1))
res = get(f"/api/images/{one['id']}/download")
check('download streams the file', res.status_code == 200 and res.data == picture(1))

# ── Obsidian link ──
res = post(f"/api/images/{one['id']}/obsidian-link")
check('copy for Obsidian gives a direct embed',
      res.status_code == 200 and clipboard[-1] == '![300](https://www.dropbox.com/scl/fi/abc/x.jpg?rlkey=k&raw=1)',
      str(res.get_json()))
check('link is asked for by its Dropbox path', rclone_calls == ['dropbox:Frame Atlas Photos/one.jpg'], str(rclone_calls))
post(f"/api/images/{one['id']}/obsidian-link")
check('a link is only made once', len(rclone_calls) == 1)

# ── Crop ──
before = rows()['one.jpg']
post(f"/api/images/{one['id']}/crop", json={'box': {'x': 10, 'y': 10, 'w': 50, 'h': 50}})
for _ in range(100):
    progress = get('/api/crop-progress').get_json()
    if progress.get('completed') or progress.get('failed'):
        break
    time.sleep(0.1)
after = rows()['one.jpg']
check('crop rewrites the same file', Image.open(os.path.join(photos, 'one.jpg')).size == (320, 200), str(progress))
check('crop refreshes the thumbnail and checksum', after['md5_checksum'] != before['md5_checksum']
      and after['thumbnail_blob'] != before['thumbnail_blob'])
backups = [f for f in files('_Removed') if 'pre-crop' in f]
check('crop keeps the original in _Removed', len(backups) == 1, str(files('_Removed')))
run_sync()
check('sync after a crop keeps the same row', rows()['one.jpg']['id'] == one['id'] and len(rows()) == 5)

# ── Rename / move in Finder ──
two = rows()['two.jpg']
os.rename(os.path.join(photos, 'two.jpg'), os.path.join(photos, 'Subfolder', 'renamed.jpg'))
run_sync()
kept = rows().get('two.jpg')
check('a renamed or moved file keeps its library entry', kept and kept['id'] == two['id'] and len(rows()) == 5,
      str(sorted(rows())))
check('and still opens', get(f"/api/images/{two['id']}/full").data == picture(2))

# ── Delete ──
res = client.delete(f"/api/images/{one['id']}", **BASE)
check('delete moves the file to _Removed', res.status_code == 200 and 'one.jpg' in files('_Removed')
      and 'one.jpg' not in files(), str(res.get_json()))
others = rows()
res = post('/api/images/bulk-delete', json={'image_ids': [others['two.jpg']['id'], others['three.jpg']['id']]})
check('bulk delete moves them too', len(res.get_json()['deleted']) == 2 and not res.get_json()['errors'],
      str(res.get_json()))
run_sync()
check('deleted photos do not come back', sorted(rows()) == ['four.jpg', 'what? a:name.jpg'], str(sorted(rows())))

# ── Deleted straight from Finder ──
os.remove(os.path.join(photos, 'four.jpg'))
run_sync()
check('a file deleted in Finder leaves the library', sorted(rows()) == ['what? a:name.jpg'], str(sorted(rows())))

# ── Half-downloaded folder ──
for i in range(100, 160):
    put(f'bulk{i}.jpg', picture(i))
run_sync()
total = len(rows())
for i in range(100, 130):
    os.remove(os.path.join(photos, f'bulk{i}.jpg'))
state = run_sync()
check('many files missing at once deletes nothing', len(rows()) == total, f"{len(rows())} of {total}")
check('and says why', any('Dropbox' in str(e) for e in state['errors']), str(state['errors']))

os.rename(photos, photos + ' moved')
state = run_sync()
check('a missing photo folder deletes nothing', len(rows()) == total and state['errors'], str(state['errors']))
os.rename(photos + ' moved', photos)

# ── Library backup ──
mod.backup._backup_due = lambda: False
check('monthly backup lands in _Backups', mod.backup.run_db_backup() and 1 <= len(files('_Backups')) <= 2, str(files('_Backups')))

shutil.rmtree(tmp, ignore_errors=True)
print(f"\n{'ALL PASSED' if not failures else f'{len(failures)} FAILED'}")
sys.exit(1 if failures else 0)
