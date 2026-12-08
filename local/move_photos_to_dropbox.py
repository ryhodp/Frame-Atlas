#!/usr/bin/env python3
"""Copy the photos from the Google Drive folder into a Dropbox folder and tell
the library where each one went (V99). Google Drive is only ever read.

    python local/move_photos_to_dropbox.py --db <library.db> --source <Drive photos> \
        --dest <Dropbox folder> [--env <frame-atlas.env>]

Safe to run again: files already copied are skipped. Photos are matched to
library entries by their contents, and each entry keeps its ID, so tags, decks
and notes stay attached. With --env, an entry whose file isn't in the source
folder is downloaded straight from Google Drive.
"""
import argparse
import concurrent.futures
import io
import os
import shutil
import sqlite3
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'backend'))


def plan_names(source, safe_name):
    """source path -> destination relative path, the same every run."""
    plan, taken = {}, set()
    for folder, subfolders, names in os.walk(source):
        subfolders.sort()
        for name in sorted(names):
            if name.startswith('.') or name in ('Icon\r', 'desktop.ini'):
                continue
            rel_dir = os.path.relpath(folder, source)
            parts = [] if rel_dir == '.' else [safe_name(p) for p in rel_dir.split(os.sep)]
            stem, ext = os.path.splitext(safe_name(name))
            rel, n = '/'.join(parts + [stem + ext]), 2
            while rel.casefold() in taken:
                rel, n = '/'.join(parts + [f'{stem} ({n}){ext}']), n + 1
            taken.add(rel.casefold())
            plan[os.path.join(folder, name)] = rel
    return plan


def main():
    args = argparse.ArgumentParser()
    args.add_argument('--db', required=True)
    args.add_argument('--source', required=True)
    args.add_argument('--dest', required=True)
    args.add_argument('--env')
    a = args.parse_args()

    os.environ['FA_DB_PATH'] = a.db
    os.environ['FA_PHOTOS_DIR'] = a.dest
    import local_drive

    os.makedirs(a.dest, exist_ok=True)
    plan = plan_names(a.source, local_drive.safe_name)
    print(f'{len(plan)} files in the Google Drive folder', flush=True)

    def copy_one(item):
        source, rel = item
        target = os.path.join(a.dest, *rel.split('/'))
        try:
            if not (os.path.exists(target) and os.path.getsize(target) == os.path.getsize(source)):
                os.makedirs(os.path.dirname(target), exist_ok=True)
                tmp = os.path.join(os.path.dirname(target), '.copying-' + os.path.basename(target))
                shutil.copyfile(source, tmp)
                shutil.copystat(source, tmp)
                os.replace(tmp, target)
            return rel, local_drive.md5_of(target), None
        except OSError as e:
            return rel, None, f'{rel}: {e}'

    copied, failed = {}, []
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        for i, (rel, digest, error) in enumerate(pool.map(copy_one, plan.items()), 1):
            if error:
                failed.append(error)
            else:
                copied[rel] = digest
            if i % 250 == 0:
                print(f'  copied {i} of {len(plan)}', flush=True)
    print(f'Copied {len(copied)}, failed {len(failed)}')
    for line in failed:
        print('  ' + line)
    if failed:
        sys.exit('Stopping: run again once those files can be read.')

    conn = sqlite3.connect(a.db)
    conn.row_factory = sqlite3.Row
    local_drive.ensure_table(conn)
    images = [dict(r) for r in conn.execute('SELECT id, drive_file_id, filename, md5_checksum, user_id FROM images ORDER BY id')]
    done = {r[0] for r in conn.execute('SELECT file_id FROM local_files')}
    used = {r[0] for r in conn.execute('SELECT rel_path FROM local_files')}

    free = [rel for rel in copied if rel.split('/')[0] not in local_drive.RESERVED_FOLDERS and rel not in used]
    by_md5, by_name = {}, {}
    for rel in free:
        by_md5.setdefault(copied[rel], []).append(rel)
        by_name.setdefault(rel.rsplit('/', 1)[-1].casefold(), []).append(rel)

    def write_once(name, data):
        """Write a file at the top of the photo folder, reusing it on a re-run."""
        path = os.path.join(a.dest, name)
        if os.path.exists(path):
            with open(path, 'rb') as fh:
                if fh.read() == data:
                    return name
        name = local_drive.unique_name(a.dest, name)
        with open(os.path.join(a.dest, name), 'wb') as fh:
            fh.write(data)
        return name

    def take(rel):
        by_md5[copied[rel]].remove(rel)
        by_name[rel.rsplit('/', 1)[-1].casefold()].remove(rel)
        local_drive.record(conn, row['drive_file_id'], rel, copied[rel])

    todo = [r for r in images if r['drive_file_id'] not in done]
    same_contents, unmatched = 0, []
    for row in todo:
        matches = by_md5.get(row['md5_checksum']) or []
        if matches:
            wanted = local_drive.safe_name(row['filename']).casefold()
            take(next((m for m in matches if m.rsplit('/', 1)[-1].casefold() == wanted), matches[0]))
            same_contents += 1
        else:
            unmatched.append(row)

    same_name, still = 0, []
    for row in unmatched:
        matches = by_name.get(local_drive.safe_name(row['filename']).casefold()) or []
        if len(matches) == 1:
            take(matches[0])
            same_name += 1
        else:
            still.append(row)

    downloaded, lost = 0, []
    if still and a.env:
        with open(a.env, encoding='utf-8-sig') as fh:
            for line in fh:
                if line.startswith('GOOGLE_DRIVE_CREDENTIALS='):
                    os.environ['GOOGLE_DRIVE_CREDENTIALS'] = line.rstrip('\r\n').split('=', 1)[1]
        del os.environ['FA_PHOTOS_DIR']  # talk to the real Google Drive for these
        import drive
        service = drive.get_drive_service()
        fetched = []
        for row in still:
            try:
                fetched.append((row, drive.download_drive_file(service, row['drive_file_id'])))
            except Exception as e:
                lost.append((row, str(e)[:120]))
        os.environ['FA_PHOTOS_DIR'] = a.dest
        for row, data in fetched:
            name = write_once(local_drive.safe_name(row['filename']), data)
            local_drive.record(conn, row['drive_file_id'], name)
            downloaded += 1
    else:
        lost = [(row, 'not in the folder') for row in still]

    # Already gone from Google Drive: keep the library's own 800px preview, so
    # the entry and its tags survive.
    previews = []
    for row, why in list(lost):
        blob = conn.execute('SELECT thumbnail_blob FROM images WHERE id = ?', (row['id'],)).fetchone()[0]
        if blob:
            stem = os.path.splitext(local_drive.safe_name(row['filename']))[0]
            name = write_once(f'{stem} (preview only).jpg', blob)
            local_drive.record(conn, row['drive_file_id'], name)
            previews.append(name)
            lost.remove((row, why))

    # The old monthly backups, so the app keeps pruning them
    for row in conn.execute('SELECT drive_file_id, filename FROM db_backups').fetchall():
        rel = f"_Backups/{row['filename']}"
        if rel in copied and row['drive_file_id'] not in done:
            local_drive.record(conn, row['drive_file_id'], rel, copied[rel])
    conn.commit()

    linked = {r[0] for r in conn.execute('SELECT rel_path FROM local_files')}
    extra = [rel for rel in free if rel not in linked]
    conn.close()
    print(f'\nLibrary entries: {len(images)} ({len(images) - len(todo)} already linked)')
    print(f'  matched by contents: {same_contents}')
    print(f'  matched by name:     {same_name}')
    print(f'  downloaded from Drive: {downloaded}')
    print(f'  kept as preview only: {len(previews)} {previews}')
    print(f'  NOT found:           {len(lost)}')
    for row, why in lost:
        print(f"    #{row['id']} user {row['user_id']} {row['filename']}: {why}")
    print(f'Files with no library entry: {len(extra)}')
    for rel in sorted(extra):
        print(f'    {rel}')


if __name__ == '__main__':
    main()
