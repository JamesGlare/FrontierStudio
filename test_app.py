"""Integration tests use a threaded loopback HTTP server and a disposable SQLite DB."""

import http.client
import json
import secrets
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from werkzeug.serving import WSGIRequestHandler, make_server


class Quiet(WSGIRequestHandler):
    def log(self, *args):
        pass


class Platform(unittest.TestCase):
    def setUp(self):
        from app import create_app, create_user, issue_token

        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.lesson = {
            "id": "seed",
            "title": "Demo",
            "topic": "Python",
            "status": "ready",
            "blocks": [
                {
                    "id": "b",
                    "type": "code",
                    "title": "B",
                    "prompt": "Do it",
                    "starter": "x = 1",
                    "hints": ["one\rtwo\r\nthree\nfour"],
                },
                {
                    "id": "c",
                    "type": "code",
                    "title": "C",
                    "prompt": "Other",
                    "starter": "",
                    "hints": [],
                },
            ],
        }
        seed = Path(temp.name) / "seed.json"
        seed.write_text(json.dumps([self.lesson]))
        self.db = Path(temp.name) / "db"
        self.app = create_app(self.db, seed, secure=False)
        self.pw = secrets.token_urlsafe(16)
        with self.app.app_context():
            for email in ("one@example.test", "two@example.test"):
                create_user(email, self.pw)
            self.token = issue_token("one@example.test", ["assist"])
            self.publisher = issue_token("one@example.test", ["publish"])
            self.other = issue_token("two@example.test", ["assist"])
        s = make_server("127.0.0.1", 0, self.app, threaded=True, request_handler=Quiet)
        t = threading.Thread(target=s.serve_forever, daemon=True)
        t.start()
        self.addCleanup(s.server_close)
        self.addCleanup(s.shutdown)
        self.port = s.server_port
        self.origin = f"http://127.0.0.1:{self.port}"

    def call(self, method, path, body=None, cookie="", token="", origin=True):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        headers = {"Content-Type": "application/json", "Cookie": cookie}
        if origin:
            headers["Origin"] = self.origin if origin is True else origin
        if token:
            headers["Authorization"] = "Bearer " + token
        try:
            conn.request(
                method,
                "/api/" + path,
                None if body is None else json.dumps(body),
                headers,
            )
            res = conn.getresponse()
            raw = res.read()
            return (
                res.status,
                json.loads(raw) if raw else {},
                res.getheader("Set-Cookie", ""),
            )
        finally:
            conn.close()

    def login(self, who="one"):
        code, _, cookie = self.call(
            "POST", "login", {"email": who + "@example.test", "password": self.pw}
        )
        self.assertEqual(code, 200)
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Strict", cookie)
        return cookie.split(";")[0]

    def test_live(self):
        from app import digest
        cookie = self.login()
        aid = self.call('POST','attempts',{'lesson_id':'seed'},cookie)[1]['attempt']['id']
        path = 'tutor?attempt_id='+aid+'&block_id=b'
        key = secrets.token_urlsafe(32)
        self.app.config['TUTOR_HASH'] = digest(key)
        def agent(op, data):
            return self.call('POST','agent/tutor/'+op,data,token=key,origin=False)
        body = dict(attempt_id=aid,block_id='b',revision=1,question='Explain',share_output=False)
        self.assertEqual(self.call('POST','tutor',body,cookie)[0],409)
        data = {'b':{'answer':'my answer','output':'not yet'},'c':{'answer':'other exercise'}}
        self.call('PUT','attempts/'+aid,dict(data=data,revision=0),cookie)
        self.assertEqual(self.call('POST','tutor',body,cookie)[0],201)
        self.assertEqual(self.call('POST','tutor',body,cookie)[0],409)
        self.assertEqual(self.call('GET',path,cookie=self.login('two'))[0],404)
        self.assertEqual(self.call('POST','agent/tutor/claim',{},token=self.token)[0],401)
        self.assertIsNone(self.call('POST','agent/claim',{},token=self.token)[1]['request'])
        job = agent('claim',{})[1]['request']
        self.assertNotIn('not yet',str(job))
        self.assertNotIn('other exercise',str(job))
        self.assertIn('my answer',str(job))
        self.assertIsNone(agent('claim',{})[1]['request'])
        reply = dict(id=job['id'],text='Review one')
        self.assertEqual(agent('reply',reply)[0],201)
        self.assertEqual(agent('reply',reply)[0],409)
        self.assertEqual(self.call('GET',path,cookie=cookie)[1]['turns'][0]['reply'],'Review one')
        self.assertEqual(self.call('GET','proposals?attempt_id='+aid,cookie=cookie)[1]['proposals'],[])
        body.update(question='why?',share_output=True)
        self.assertEqual(self.call('POST','tutor',body,cookie)[0],201)
        follow = agent('claim',{})[1]['request']
        self.assertIn('Review one',str(follow))
        self.assertIn('not yet',str(follow))
        self.assertNotIn('other exercise',str(follow))

    def test_private_attempt_cas(self):
        a, b = self.login(), self.login("two")
        code, result, _ = self.call("POST", "attempts", {"lesson_id": "seed"}, a)
        self.assertEqual(code, 201)
        item = result["attempt"]
        aid = item["id"]
        rev = item["revision"]
        path = "attempts/" + aid
        body = {
            "revision": rev,
            "data": {"b": {"answer": "my notes", "hints": 0, "output": "log"}},
        }
        self.assertEqual(self.call("PUT", path, body, b)[0], 404)
        self.assertEqual(self.call("GET", "library", cookie=b)[1]["attempts"], [])
        with ThreadPoolExecutor(2) as pool:
            codes = list(
                pool.map(lambda _: self.call("PUT", path, body, a)[0], range(2))
            )
        self.assertEqual(sorted(codes), [200, 409])
        self.assertEqual(
            self.call("GET", "library", cookie=a)[1]["attempts"][0]["revision"], rev + 1
        )

    def test_feedback_defaults_to_starter_but_respects_cleared_answer(self):
        cookie = self.login()
        aid = self.call("POST", "attempts", {"lesson_id": "seed"}, cookie)[1]["attempt"]["id"]
        for rev, expected in enumerate(("x = 1", "")):
            if rev:
                self.call("PUT", "attempts/" + aid, {"revision": 0, "data": {"b": {"answer": ""}}}, cookie)
            body = {"attempt_id": aid, "block_id": "b", "revision": rev, "share_output": False}
            self.assertEqual(self.call("POST", "requests", body, cookie)[0], 201)
            job = self.call("POST", "agent/claim", {}, token=self.token)[1]["request"]
            self.assertEqual(job["snapshot"]["answer"], expected)

    def test_feedback_receipt_tracks_submission_not_completion_order(self):
        cookie = self.login()
        aid = self.call("POST", "attempts", {"lesson_id": "seed"}, cookie)[1]["attempt"]["id"]
        data = {"b": {"answer": "saved", "output": "first only"}}
        self.call("PUT", "attempts/" + aid, {"revision": 0, "data": data}, cookie)
        body = {"attempt_id": aid, "block_id": "b", "revision": 1}
        ids = []
        for share in (True, False):
            job = self.call("POST", "requests", dict(body, share_output=share), cookie)[1]
            ids.append(job["id"])
            claim = self.call("POST", "agent/claim", {}, token=self.token)[1]["request"]
            self.assertEqual(claim["id"], job["id"])
        url = "proposals?attempt_id=" + aid
        self.assertNotIn("first only", str(self.call("GET", url, cookie=cookie)[1]))
        route = "agent/requests/" + ids[1] + "/proposal"
        self.assertEqual(self.call("POST", route, {"text": "ready"}, token=self.token)[0], 201)
        result = self.call("GET", url, cookie=cookie)[1]
        self.assertEqual(result["pending"], [])
        self.assertNotIn("first only", str(result))
        self.assertEqual(result["proposals"][0]["id"], ids[1])
        for index, jid in enumerate(ids):
            receipt = self.call("GET", url + "&job_id=" + jid, cookie=cookie)[1]["receipt"]
            self.assertEqual(receipt["id"], jid)
            self.assertEqual(receipt["completed"], bool(index))
            self.assertEqual(receipt["title"], "B")
            self.assertEqual(receipt["prompt"], "Do it")
            self.assertEqual("output" in receipt, index == 0)
        for owner in (cookie, self.login("two")):
            other = self.call("POST", "attempts", {"lesson_id": "seed"}, owner)[1]["attempt"]["id"]
            path = "proposals?attempt_id=" + other + "&job_id=" + ids[0]
            self.assertEqual(self.call("GET", path, cookie=owner)[0], 404)

    def test_scoped_snapshot_and_proposal(self):
        a, b = self.login(), self.login("two")
        item = self.call("POST", "attempts", {"lesson_id": "seed"}, a)[1]["attempt"]
        aid = item["id"]
        data = {
            "b": {"answer": "selected", "output": "private output", "hints": 1},
            "c": {"answer": "unselected"},
        }
        self.call("PUT", "attempts/" + aid, {"revision": 0, "data": data}, a)
        body = {
            "attempt_id": aid,
            "block_id": "b",
            "revision": 1,
            "share_output": False,
        }
        self.assertEqual(self.call("POST", "requests", body, b)[0], 404)
        self.assertEqual(self.call("POST", "requests", body, a)[0], 201)
        self.assertEqual(
            self.call("POST", "agent/claim", {}, token=self.publisher)[0], 403
        )
        self.assertIsNone(
            self.call("POST", "agent/claim", {}, token=self.other)[1]["request"]
        )
        with ThreadPoolExecutor(2) as pool:
            claims = list(
                pool.map(
                    lambda _: self.call("POST", "agent/claim", {}, token=self.token)[1][
                        "request"
                    ],
                    range(2),
                )
            )
        jobs = [j for j in claims if j]
        self.assertEqual(len(jobs), 1)
        job = jobs[0]
        self.assertNotIn("private output", str(job))
        self.assertNotIn("unselected", str(job))
        self.assertIn("selected", str(job))
        route = "agent/requests/" + job["id"] + "/proposal"
        self.assertEqual(self.call("POST", route, {"text":"bad\0text"}, token=self.token)[0], 400)
        reply = {"text": "A suggestion"}
        self.assertEqual(self.call("POST", route, reply, token=self.other)[0], 404)
        self.assertEqual(self.call("POST", route, reply, token=self.token)[0], 201)
        self.assertEqual(self.call("POST", route, reply, token=self.token)[0], 409)
        self.assertEqual(
            self.call("GET", "proposals?attempt_id=" + aid, cookie=b)[0], 404
        )
        self.assertEqual(
            self.call("GET", "proposals?attempt_id=" + aid, cookie=a)[1]["proposals"][
                0
            ]["revision"],
            1,
        )
        self.assertEqual(
            self.call("GET", "library", cookie=a)[1]["attempts"][0]["data"], data
        )
        self.assertEqual(
            self.call(
                "PUT", "attempts/" + aid, {"revision": 1, "data": {}}, token=self.token
            )[0],
            401,
        )

    def test_published_versions(self):
        a, b = self.login(), self.login("two")
        lesson = dict(self.lesson, id="custom")
        self.assertEqual(
            self.call("POST", "agent/lessons", lesson, token=self.token)[0], 403
        )
        old = self.call("POST", "agent/lessons", lesson, token=self.publisher)
        self.assertEqual(old[0], 201)
        item = self.call("POST", "attempts", {"lesson_id": old[1]["lesson"]["id"]}, a)[
            1
        ]["attempt"]
        new = self.call(
            "POST", "agent/lessons", dict(lesson, title="Updated"), token=self.publisher
        )[1]["lesson"]
        self.assertNotEqual(item["lesson_id"], new["id"])
        self.assertEqual(new["version"], 2)
        self.assertIn(
            old[1]["lesson"], self.call("GET", "library", cookie=a)[1]["lessons"]
        )
        self.assertEqual(
            self.call("POST", "attempts", {"lesson_id": new["id"]}, b)[0], 404
        )
        self.assertEqual(
            self.call("GET", "library", cookie=b)[1]["lessons"], [self.lesson]
        )

    def test_cli_and_database_permissions(self):
        import os
        import sqlite3
        import subprocess
        import sys

        from app import ROOT

        env = dict(os.environ, FRONTIER_DB=str(self.db))

        def cli(*args, stdin=None):
            return subprocess.run(
                [sys.executable, str(ROOT / "app.py"), *args],
                input=stdin,
                text=True,
                capture_output=True,
                env=env,
                check=True,
            )

        account = "new@example.test"
        cli("create-user", account, stdin=self.pw + "\n" + self.pw + "\n")
        token = cli("issue-token", account, "--scope", "assist").stdout.strip()
        self.assertGreater(len(token), 32)
        self.assertEqual(self.call("POST", "agent/claim", {}, token=token)[0], 200)
        self.assertEqual(self.db.stat().st_mode & 0o777, 0o600)
        from contextlib import closing

        with closing(sqlite3.connect(self.db)) as conn:
            dump = "\n".join(conn.iterdump())
            self.assertNotIn(token, dump)
            self.assertNotIn(self.pw, dump)
        cli("revoke-tokens", account)
        self.assertEqual(self.call("POST", "agent/claim", {}, token=token)[0], 401)

    def test_asset_allowlist_and_headers(self):
        from app import ROOT

        for path in ("/", "/runner.html"):
            conn = http.client.HTTPConnection("127.0.0.1", self.port)
            conn.request("GET", path)
            res = conn.getresponse()
            self.assertEqual(res.status, 200)
            self.assertTrue(res.read())
            conn.close()
        import tempfile

        with tempfile.NamedTemporaryFile(
            dir=ROOT / "views", suffix=".sqlite"
        ) as accidental:
            conn = http.client.HTTPConnection("127.0.0.1", self.port)
            conn.request("GET", "/" + Path(accidental.name).name)
            res = conn.getresponse()
            res.read()
            conn.close()
            self.assertEqual(res.status, 404)
        conn = http.client.HTTPConnection("127.0.0.1", self.port)
        conn.request(
            "POST",
            "/api/login",
            "{}",
            {"Origin": self.origin, "Content-Type": "text/plain"},
        )
        res = conn.getresponse()
        res.read()
        conn.close()
        self.assertEqual(res.status, 415)
        self.assertEqual(res.getheader("Cache-Control"), "no-store")

    def test_auth(self):
        self.assertEqual(self.call("POST", "login", {"email":"bad\0@example.test", "password":self.pw})[0], 400)
        self.assertEqual(self.call("GET", "library")[0], 401)
        for origin in (False, "https://foreign.test", "null"):
            self.assertEqual(self.call("POST", "login", {}, origin=origin)[0], 403)
        cookie = self.login()
        self.assertEqual(
            self.call("GET", "library", cookie=cookie)[1]["lessons"], [self.lesson]
        )
        self.assertEqual(self.call("POST", "logout", {}, cookie)[0], 200)
        self.assertEqual(self.call("GET", "library", cookie=cookie)[0], 401)
        for _ in range(5):
            self.assertEqual(
                self.call(
                    "POST", "login", {"email": "x@example.test", "password": "wrong"}
                )[0],
                401,
            )
        self.assertEqual(
            self.call(
                "POST", "login", {"email": "x@example.test", "password": "wrong"}
            )[0],
            429,
        )
