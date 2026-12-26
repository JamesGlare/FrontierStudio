"""Hosted entry point. Never store learner data on a function's local disk."""
import os
from flask import Flask, jsonify


def hosted_app():
    env = os.getenv('VERCEL_ENV')
    url = os.getenv('FRONTIER_DATABASE_URL', '')
    if env == 'production':
        url = url or os.getenv('POSTGRES_URL', '')
    elif env is not None or os.getenv('VERCEL'):
        url = ''
    if not url.startswith(('postgresql://','postgres://')):
        url = ''
    if url and os.getenv('FRONTIER_ORIGIN', '').startswith('https://'):
        import json
        import hashlib
        from threading import Lock
        from flask import request, abort, send_from_directory
        from app import create_app, create_user, db, write, ROOT
        site = create_app(database=url, secure=True)
        # SHA-256 verifier only. The random worker credential never leaves the VM
        # except as a bearer over HTTPS to the production tutor routes.
        if env == 'production' and os.getenv('FRONTIER_ORIGIN','').rstrip('/') == 'https://frontier-studio-amber.vercel.app':
            site.config['TUTOR_HASH'] = '25d73d173c69edda7e0c42971156dd4416963dbe2c61716c0709507f16149f39'
        ready = False
        lock = Lock()

        def prepare():
            nonlocal ready
            if ready:
                return
            with lock:
                if not ready:
                    store = db()
                    if not store.execute("SELECT to_regclass('frontier_private.activation') AS marker").fetchone()['marker']:
                        store.initialize(json.loads((ROOT / 'seed.json').read_text()))
                    else:
                        # Append new curriculum IDs only. Never replace a saved lesson.
                        seeds = json.loads((ROOT / 'seed.json').read_text())
                        with store.write():
                            for lesson in seeds:
                                store.execute('INSERT INTO lessons(id,uid,body) VALUES(?,NULL,?) ON CONFLICT(id) DO NOTHING',
                                              (lesson['id'], json.dumps(lesson)))
                    ready = True

        site.before_request_funcs.setdefault(None, []).insert(0, prepare)

        @site.after_request
        def curriculum_version(response):
            if ready and request.path == '/' and response.status_code == 200:
                response.headers['X-Studio-Curriculum'] = 'method-headings-pi-old-v1'
            return response

        @site.route('/setup', methods=['GET', 'POST'])
        def activate():
            if request.method == 'GET':
                if db().execute('SELECT 1 FROM users LIMIT 1').fetchone():
                    abort(404)
                page = send_from_directory(ROOT / 'views', 'setup.html')
                page.headers['Cache-Control'] = 'no-store'
                page.headers['Content-Security-Policy'] = "frame-ancestors 'none'; form-action 'self'; base-uri 'none'"
                return page
            if request.headers.get('Origin') != os.environ['FRONTIER_ORIGIN'] or not request.is_json:
                abort(403)
            data = request.get_json()
            if not isinstance(data, dict) or not all(isinstance(data.get(k), str) and '\x00' not in data[k] for k in ('code','email','password')):
                abort(400)
            try:
                for field in ('code', 'email', 'password'):
                    data[field].encode('utf-8')
            except UnicodeEncodeError:
                abort(400)
            token = hashlib.sha256(data['code'].encode()).digest()
            with write() as store:
                if not store.execute('DELETE FROM frontier_private.activation WHERE id=1 AND digest=? AND expires>now() RETURNING id', (token,)).fetchone() or store.execute('SELECT 1 FROM users LIMIT 1').fetchone():
                    abort(403)
                try:
                    create_user(data['email'], data['password'])
                except ValueError:
                    abort(400)
            return jsonify(created=True), 201

        return site

    setup = Flask(__name__, static_folder=None)

    @setup.get('/')
    def home():
        return 'Frontier Studio · Private workspace setup pending.'

    @setup.errorhandler(404)
    @setup.errorhandler(405)
    def unavailable(_):
        return jsonify(error='Private workspace setup pending.'), 503

    return setup


app = hosted_app()
