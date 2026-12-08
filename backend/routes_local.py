"""routes_local.py — only meaningful when Frame Atlas runs on your own computer
(V97). local/frameatlas_launcher.py sets FA_AUTO_LOGIN=1 and FA_QUIT_FILE; the
Quit button in the sidebar creates that file, and the launcher sees it, stops
the app and saves the library to Google Drive. Without those variables both
routes behave as if local mode doesn't exist.
"""
import os
import webbrowser

from flask import Blueprint, jsonify, redirect, request

import crop
import sync
import tagging
from core import _auto_login_allowed

bp = Blueprint('local', __name__)


def _quit_file():
    # _auto_login_allowed() = launched locally AND the request comes from this
    # computer's own Frame Atlas page, so no other website can shut the app down.
    return os.environ.get('FA_QUIT_FILE') if _auto_login_allowed() else None


def _busy_jobs():
    busy = []
    if crop._crop_progress['in_progress'] > 0 or not crop._crop_queue.empty():
        busy.append('cropping')
    if sync.sync_state['in_progress']:
        busy.append('syncing')
    if tagging._tag_progress['running']:
        busy.append('auto-tagging')
    return busy


@bp.before_app_request
def google_sign_in_in_real_browser():
    """Google refuses to sign you in inside an app window, so in window mode
    the "Connect Google" buttons open the normal web browser for that step."""
    if (request.path == '/api/auth/google/login' and os.environ.get('FA_WINDOW') == '1'
            and not request.args.get('external') and _auto_login_allowed()):
        webbrowser.open(request.base_url + '?external=1')
        return redirect('/settings')
    return None


@bp.route('/api/local', methods=['GET'])
def local_status():
    return jsonify({'local': bool(_quit_file())})


@bp.route('/api/local/quit', methods=['POST'])
def local_quit():
    path = _quit_file()
    if not path:
        return jsonify({'error': 'not_local'}), 404
    busy = _busy_jobs()
    if busy and not (request.get_json(silent=True) or {}).get('force'):
        return jsonify({'error': 'busy', 'busy': busy}), 409
    with open(path, 'w') as f:
        f.write('quit')
    return jsonify({'status': 'quitting'})
