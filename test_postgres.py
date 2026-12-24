"""PG_BINDIR=/path/to/postgres/bin python -m unittest test_postgres

Only an ephemeral socket-only cluster is used; no configured database URL.
"""

import json
import os
import subprocess
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlencode


@unittest.skipUnless(os.getenv('PG_BINDIR'), 'set PG_BINDIR for disposable Postgres')
class Postgres(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        root = Path(tmp.name)
        bins = Path(os.environ['PG_BINDIR'])
        # Never let inherited libpq settings redirect our destructive fixture.
        clean = {k: v for k, v in os.environ.items() if not k.startswith('PG')}
        cls.enterClassContext(patch.dict(os.environ, clean, clear=True))
        data = root / 'data'
        subprocess.run(
            [bins / 'initdb', '-D', data, '-U', 'postgres', '-A', 'trust',
             '--no-locale', '-E', 'UTF8'], check=True, stdout=subprocess.DEVNULL,
        )
        ctl = [bins / 'pg_ctl', '-D', data, '-w', '-s']
        subprocess.run(
            ctl + ['-l', root / 'pg.log', '-o',
                   f"-c listen_addresses='' -k '{root}'", 'start'], check=True,
        )
        cls.addClassCleanup(subprocess.run, ctl + ['stop', '-m', 'fast'], check=True)
        cls.url = 'postgresql://postgres@/postgres?' + urlencode({'host': str(root)})

    def setUp(self):
        import postgres_store

        with closing(postgres_store.connect(self.url)) as conn:
            conn.execute('DROP SCHEMA IF EXISTS frontier_private CASCADE')

    def run_http(self, name):
        import app
        import postgres_store
        import test_app

        factory = app.create_app

        def create(path, seed, secure):
            with closing(postgres_store.connect(self.url)) as conn:
                conn.initialize(json.loads(seed.read_text()))
            with patch.dict(os.environ, FRONTIER_DATABASE_URL=self.url, FRONTIER_DB=str(path)):
                server = factory(secure=secure)
            self.assertEqual(server.config['DB'], self.url)
            return server

        case = test_app.Platform(name)
        self.addCleanup(case.doCleanups)
        with patch.object(app, 'create_app', create):
            case.debug()

    def test_live(self):
        self.run_http('test_live')

    def test_auth(self):
        self.run_http('test_auth')

    def test_attempt_cas(self):
        self.run_http('test_private_attempt_cas')

    def test_feedback(self):
        self.run_http('test_feedback_defaults_to_starter_but_respects_cleared_answer')

    def test_claim(self):
        self.run_http('test_scoped_snapshot_and_proposal')

    def test_versions(self):
        self.run_http('test_published_versions')

    def test_bootstrap(self):
        import sys
        import postgres_store

        root = Path(__file__).resolve().parent
        for _ in range(2):
            subprocess.run(
                [sys.executable, '-B', root / 'postgres_store.py'], check=True,
                env=dict(os.environ, FRONTIER_DATABASE_URL=self.url),
            )
        with closing(postgres_store.connect(self.url)) as conn:
            rows = conn.execute('SELECT body FROM lessons ORDER BY rowid')
            self.assertEqual([json.loads(r['body']) for r in rows],
                             json.loads((root / 'seed.json').read_text(encoding='utf-8')))

    def test_supabase_url(self):
        import postgres_store
        for suffix in ('&supa=base', '&supa=base&application_name=studio%26supa%3Ddemo'):
            with closing(postgres_store.connect(self.url + suffix)) as conn:
                self.assertEqual(conn.execute('SELECT 1 AS ok').fetchone()['ok'], 1)
                if 'application_name' in suffix:
                    self.assertEqual(conn.execute('SHOW application_name').fetchone()['application_name'], 'studio&supa=demo')

    def test_foundations_upgrade(self):
        import postgres_store
        from studio_host import hosted_app
        with closing(postgres_store.connect(self.url)) as conn:
            conn.initialize([{'id':'prior','title':'Keep me'}])
            with patch.dict(os.environ, {'VERCEL_ENV':'production','POSTGRES_URL':self.url,'FRONTIER_ORIGIN':'https://studio.example.test'},clear=True):
                for _ in range(2):
                    with hosted_app().test_client().get('/') as response:
                        self.assertEqual(response.status_code, 200)
            rows = {r['id']:json.loads(r['body']) for r in conn.execute('SELECT id,body FROM lessons')}
            self.assertEqual(rows['prior']['title'], 'Keep me')
            self.assertIn('rl-foundations-v1', rows)
            for i in range(2, 7):
                blocks = rows.get(f'rl-0{i}-v1', {}).get('blocks', [])
                self.assertTrue({'quiz', 'reading', 'code'} <= {b['type'] for b in blocks})

    def test_owner(self):
        import secrets
        import postgres_store
        from studio_host import hosted_app
        origin = 'https://studio.example.test'
        with patch.dict(os.environ, {'VERCEL_ENV':'production','POSTGRES_URL':self.url,'FRONTIER_ORIGIN':origin}, clear=True):
            c = hosted_app().test_client()
            with c.get('/setup', base_url=origin) as page:
                self.assertEqual(page.status_code, 200)
            with closing(postgres_store.connect(self.url)) as conn:
                code = conn.execute(Path('owner.sql').read_text()).fetchone()['setup_code']
            details = dict(email='owner@example.test',password=secrets.token_urlsafe(24))
            def submit(key):
                return c.post('/setup',base_url=origin,headers={'Origin':origin},json=dict(details,code=key))
            self.assertEqual(submit('\ud800').status_code,400)
            self.assertEqual(submit('0'*64).status_code,403)
            self.assertEqual(submit(code).status_code,201)
            self.assertEqual(submit(code).status_code,403)
            c=hosted_app().test_client()
            self.assertEqual(c.post('/api/login',base_url=origin,headers={'Origin':origin},json=details).status_code,200)
            self.assertEqual(len(c.get('/api/library',base_url=origin).json['lessons']),len(json.loads(Path('seed.json').read_text())))
            def post(path, **body):
                return c.post('/api/'+path,base_url=origin,headers={'Origin': origin},json=body)
            c.application.config['TUTOR_HASH'] = secrets.token_hex(32)
            lid='course-14'
            self.assertIn(post('progress',lesson_id=lid,done=True).status_code,(200,201,204))
            self.assertEqual(post('tutor',lesson_id=lid,block_id='section-0',question='Explain the first score',share_output=False).status_code,201)
            lib=c.get('/api/library',base_url=origin).json
            self.assertIn(lid,lib['completed'])
            self.assertFalse(lib['attempts'])
            self.assertEqual(c.get('/api/tutor?lesson_id=course-14&block_id=section-0',base_url=origin).json['turns'][0]['question'],'Explain the first score')

    def test_seed(self):
        import postgres_store

        with closing(postgres_store.connect(self.url)) as conn:
            lesson = {'id': 'seed', 'title': "100% ? ' ☃"}
            conn.initialize([lesson])
            conn.initialize([lesson])
            rows = list(conn.execute('SELECT body FROM lessons ORDER BY rowid'))
            self.assertEqual([json.loads(r['body']) for r in rows], [lesson])

    def test_private(self):
        import postgres_store

        with closing(postgres_store.connect(self.url)) as conn:
            conn.execute('CREATE ROLE anon')
            conn.initialize([])
            row = conn.execute(
                "SELECT has_schema_privilege('anon','frontier_private','usage') AS access, "
                "has_table_privilege('anon','frontier_private.users','select') AS readable, "
                "to_regclass('public.users') AS exposed"
            ).fetchone()
            self.assertEqual(row, {'access': False, 'readable': False, 'exposed': None})

    def test_rollback(self):
        import postgres_store

        with closing(postgres_store.connect(self.url)) as conn:
            conn.initialize([])
            sql = 'INSERT INTO users(email,pw) VALUES(?,?)'
            args = ("a@b '? %s", 'not a password')
            with self.assertRaises(ValueError):
                with conn.write():
                    conn.execute(sql, args)
                    conn.execute(sql, args)
            self.assertIsNone(conn.execute('SELECT id FROM users').fetchone())
            conn.execute(sql, args)
            self.assertEqual(conn.execute('SELECT email FROM users').fetchone()['email'], args[0])
