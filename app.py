"""Private Frontier workspace. Browser and agent credentials are never interchangeable."""

import argparse
import getpass
import hashlib
import json
import os
import re
import secrets
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

from flask import Flask, abort, current_app, g, jsonify, request, send_from_directory
from werkzeug.exceptions import HTTPException
from werkzeug.security import check_password_hash, generate_password_hash

ROOT = Path(__file__).resolve().parent
LECTURE_PREFIX = "lecture:"  # Practice IDs are hex only.
SCHEMA = """
CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,email TEXT NOT NULL UNIQUE,pw TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sessions(hash TEXT PRIMARY KEY,uid INTEGER NOT NULL REFERENCES users,expires INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS limits(key TEXT PRIMARY KEY,count INTEGER NOT NULL,expires INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS agents(hash TEXT PRIMARY KEY,uid INTEGER NOT NULL REFERENCES users,scopes TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS lessons(id TEXT PRIMARY KEY,uid INTEGER REFERENCES users,body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS attempts(id TEXT PRIMARY KEY,uid INTEGER NOT NULL REFERENCES users,lesson_id TEXT NOT NULL REFERENCES lessons,data TEXT NOT NULL,revision INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS attempts_owner ON attempts(uid);
CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY,uid INTEGER NOT NULL REFERENCES users,attempt_id TEXT NOT NULL REFERENCES attempts,block_id TEXT NOT NULL,revision INTEGER NOT NULL,snapshot TEXT NOT NULL,claim TEXT REFERENCES agents,until INTEGER,proposal TEXT);
CREATE INDEX IF NOT EXISTS jobs_owner ON jobs(uid,proposal,until);
"""


def db():
    if "db" not in g:
        if current_app.config['POSTGRES']:
            import postgres_store
            g.db = postgres_store.connect(current_app.config['DB'])
            return g.db
        g.db = sqlite3.connect(
            current_app.config["DB"], timeout=10, isolation_level=None
        )
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys=ON")
    return g.db


@contextmanager
def write():
    conn = db()
    if current_app.config['POSTGRES']:
        with conn.write():
            yield conn
        return
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
        conn.commit()
    finally:
        if conn.in_transaction:
            conn.rollback()


def one(sql, *args):
    return db().execute(sql, args).fetchone()


def digest(s):
    return hashlib.sha256(s.encode()).hexdigest()


def create_user(email, password):
    email = email.strip().lower()
    if (
        len(email) > 254
        or not re.fullmatch(r"[^\s@]+@[^\s@]+", email)
        or not 12 <= len(password) <= 1024
    ):
        raise ValueError("Valid email and password of 12–1024 characters required")
    db().execute(
        "INSERT INTO users(email,pw) VALUES(?,?)",
        (email, generate_password_hash(password)),
    )


def issue_token(email, scopes):
    user = one("SELECT id FROM users WHERE email=?", email.strip().lower())
    if not user or not scopes or set(scopes) - {"assist", "publish"}:
        raise ValueError("Unknown user or scope")
    token = secrets.token_urlsafe(32)
    db().execute(
        "INSERT INTO agents VALUES(?,?,?)",
        (digest(token), user["id"], ",".join(sorted(set(scopes)))),
    )
    return token


def create_app(database=None, seed_path=None, secure=None):
    app = Flask(__name__, static_folder=None)
    lectures = json.loads((ROOT / "lectures.json").read_text(encoding="utf-8"))
    # Existing seed rows are immutable. Resolve published headings by stable IDs.
    published = [item for item in json.loads((ROOT / "seed.json").read_text(encoding="utf-8"))
                 if item["id"] in lectures]
    titles = {item["id"]: item["title"] for item in published}
    glossaries = {item["id"]: item["glossary"] for item in published if "glossary" in item}
    published_blocks = {(item["id"], block["id"]): block
                        for item in published for block in item["blocks"]}
    app.extensions["published_blocks"] = published_blocks
    target = database or os.environ.get("FRONTIER_DATABASE_URL")
    pg = str(target).startswith(("postgres://", "postgresql://"))
    if pg:
        path = target
    else:
        if not database and target:
            raise ValueError("Invalid FRONTIER_DATABASE_URL")
        path = Path(
            database
            or os.environ.get(
                "FRONTIER_DB", Path.home() / ".local/share/frontier/frontier.sqlite"
            )
        ).expanduser()
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            if os.fstat(fd).st_mode & 0o077:
                raise PermissionError(
                    "FRONTIER_DB must not be group/world accessible; use chmod 600"
                )
        finally:
            os.close(fd)
    app.config.update(
        DB=str(path), POSTGRES=pg,
        MAX_CONTENT_LENGTH=512 * 1024,
        SECURE=(
            os.getenv("FRONTIER_COOKIE_SECURE", "1") != "0"
            if secure is None
            else secure
        ),
        DUMMY_HASH=generate_password_hash(secrets.token_hex(24)),
    )

    @app.teardown_appcontext
    def close_db(_err):
        conn = g.pop("db", None)
        if conn:
            conn.close()

    if not pg:
        with app.app_context():
            db().execute("PRAGMA journal_mode=WAL")
            db().executescript(SCHEMA)
            with write() as conn:
                for lesson in json.loads(
                    Path(seed_path or ROOT / "seed.json").read_text(encoding="utf-8")
                ):
                    conn.execute(
                        "INSERT OR IGNORE INTO lessons VALUES(?,NULL,?)",
                        (lesson["id"], json.dumps(lesson)),
                    )

    @app.errorhandler(HTTPException)
    def errors(err):
        return jsonify(error=err.description), err.code

    @app.before_request
    def guard():
        if not request.path.startswith("/api/"):
            return
        agent = request.path.startswith("/api/agent/")
        if request.method in ("POST", "PUT", "PATCH", "DELETE"):
            if not agent or request.headers.get("Origin") is not None:
                origin = os.environ.get("FRONTIER_ORIGIN") or request.host_url.rstrip(
                    "/"
                )
                if request.headers.get("Origin") != origin:
                    abort(403, "Origin mismatch")
            if request.mimetype != "application/json":
                abort(415, "JSON required")
            if not isinstance(request.get_json(), dict):
                abort(400, "JSON object required")
        if agent or request.path == "/api/login":
            return
        row = one(
            "SELECT uid FROM sessions WHERE hash=? AND expires>?",
            digest(request.cookies.get("frontier_session", "")),
            int(time.time()),
        )
        if not row:
            abort(401, "Login required")
        g.uid = row["uid"]

    @app.after_request
    def headers(res):
        res.headers["X-Content-Type-Options"] = "nosniff"
        res.headers["Referrer-Policy"] = "no-referrer"
        if request.path.startswith("/api/"):
            res.headers["Cache-Control"] = "no-store"
            res.headers["Vary"] = "Cookie, Authorization"
        return res

    @app.post("/api/login")
    def login():
        body = request.get_json()
        email = body.get("email")
        pw = body.get("password")
        if (
            not isinstance(email, str)
            or "\x00" in email
            or len(email) > 254
            or not isinstance(pw, str)
            or len(pw) > 1024
        ):
            abort(400, "Invalid fields")
        email = email.strip().lower()
        now = int(time.time())
        keys = [
            ("email:" + digest(email), 5),
            ("ip:" + digest(request.remote_addr or ""), 40),
        ]
        with write() as conn:
            conn.execute("DELETE FROM limits WHERE expires<=?", (now,))
            for key, limit in keys:
                row = one("SELECT count FROM limits WHERE key=?", key)
                if row and row["count"] >= limit:
                    abort(429, "Try again later")
            for key, _ in keys:
                conn.execute(
                    "INSERT INTO limits VALUES(?,1,?) ON CONFLICT(key) DO UPDATE SET count=count+1",
                    (key, now + 300),
                )
        user = one("SELECT * FROM users WHERE email=?", email)
        good = check_password_hash(user["pw"] if user else app.config["DUMMY_HASH"], pw)
        if not good or not user:
            abort(401, "Invalid credentials")
        sid = secrets.token_urlsafe(32)
        ttl = 43200
        with write() as conn:
            for key, _ in keys:
                conn.execute(
                    "UPDATE limits SET count=max(0,count-1) WHERE key=?", (key,)
                )
            conn.execute(
                "DELETE FROM sessions WHERE expires<=? OR hash=?",
                (now, digest(request.cookies.get("frontier_session", ""))),
            )
            conn.execute(
                "INSERT INTO sessions VALUES(?,?,?)",
                (digest(sid), user["id"], now + ttl),
            )
        res = jsonify(ok=True)
        res.set_cookie(
            "frontier_session",
            sid,
            max_age=ttl,
            httponly=True,
            secure=app.config["SECURE"],
            samesite="Strict",
        )
        return res

    @app.post("/api/logout")
    def logout():
        db().execute(
            "DELETE FROM sessions WHERE hash=?",
            (digest(request.cookies["frontier_session"]),),
        )
        res = jsonify(ok=True)
        res.delete_cookie(
            "frontier_session",
            secure=app.config["SECURE"],
            httponly=True,
            samesite="Strict",
        )
        return res

    @app.get("/api/library")
    def library():
        lessons = [
            json.loads(r["body"])
            for r in db().execute(
                "SELECT body FROM lessons WHERE uid IS NULL OR uid=? ORDER BY rowid",
                (g.uid,),
            )
        ]
        # Serve revised teaching material without rewriting saved exercises.
        for lesson in lessons:
            if lesson["id"] in lectures:
                lesson["lecture"] = lectures[lesson["id"]]
                if lesson["id"] in titles:
                    lesson["title"] = titles[lesson["id"]]
                    if lesson["id"] in glossaries:
                        lesson["glossary"] = glossaries[lesson["id"]]
                    for block in lesson["blocks"]:
                        refresh_prompt(lesson["id"], block)
                        current = published_blocks.get((lesson["id"], block["id"]))
                        if not current or current["type"] != block["type"]:
                            continue
                        if block["type"] == "reading":
                            block.update(title=current["title"], prompt=current["prompt"])
                        elif block["prompt"] == current["prompt"] and "hints" in current:
                            block["hints"] = current["hints"]
        attempts, completed = [], []
        for row in db().execute("SELECT * FROM attempts WHERE uid=? ORDER BY rowid", (g.uid,)):
            if row["id"].startswith(LECTURE_PREFIX):
                if json.loads(row["data"]).get("done"):
                    completed.append(row["lesson_id"])
            else:
                attempts.append(attempt(row))
        return jsonify(account_id=g.uid, lessons=lessons, attempts=attempts, completed=completed)

    def lecture_target(lid):
        if not lectures.get(lid):
            abort(404)
        row = one("SELECT body FROM lessons WHERE id=? AND (uid IS NULL OR uid=?)", lid, g.uid)
        if not row:
            abort(404)
        return f"{LECTURE_PREFIX}{g.uid}:{lid}", titles.get(lid) or json.loads(row["body"])["title"]

    @app.post("/api/progress")
    def progress():
        lid = field_id("lesson_id")
        done = request.json.get("done")
        if type(done) is not bool:
            abort(400, "done must be boolean")
        with write() as conn:
            aid, _ = lecture_target(lid)
            conn.execute(
                "INSERT INTO attempts(id,uid,lesson_id,data,revision) VALUES(?,?,?,?,0) "
                "ON CONFLICT(id) DO UPDATE SET data=excluded.data",
                (aid, g.uid, lid, json.dumps({"done": done})),
            )
        return jsonify(lesson_id=lid, done=done)

    @app.get("/")
    def index():
        return send_from_directory(ROOT / "views", "index.html")

    @app.get("/runner.html")
    def runner():
        return send_from_directory(ROOT / "views", "runner.html")

    @app.post("/api/attempts")
    def start_attempt():
        lid = field_id("lesson_id")
        aid = secrets.token_hex(16)
        with write() as conn:
            if not one(
                "SELECT 1 FROM lessons WHERE id=? AND (uid IS NULL OR uid=?)",
                lid,
                g.uid,
            ):
                abort(404)
            conn.execute("INSERT INTO attempts VALUES(?,?,?,'{}',0)", (aid, g.uid, lid))
        return jsonify(
            attempt={"id": aid, "lesson_id": lid, "data": {}, "revision": 0}
        ), 201

    @app.put("/api/attempts/<aid>")
    def save(aid):
        rev = revision()
        data = request.json.get("data")
        with write() as conn:
            _row, blocks = owned(aid, rev)
            if not isinstance(data, dict) or data.keys() - blocks.keys():
                abort(400, "Unknown block")
            for value in data.values():
                if not isinstance(value, dict) or value.keys() - {
                    "answer",
                    "hints",
                    "output",
                }:
                    abort(400, "Invalid block data")
                for key in ("answer", "output"):
                    if not isinstance(value.get(key, ""), str):
                        abort(400, "Expected text")
                if (
                    type(value.get("hints", 0)) is not int
                    or not 0 <= value.get("hints", 0) <= 10000
                ):
                    abort(400, "Invalid hints")
            conn.execute(
                "UPDATE attempts SET data=?,revision=revision+1 WHERE id=?",
                (json.dumps(data), aid),
            )
            result = attempt(one("SELECT * FROM attempts WHERE id=?", aid))
        return jsonify(attempt=result)

    @app.post("/api/requests")
    def request_help():
        aid = field_id("attempt_id")
        bid = field_id("block_id")
        rev = revision()
        share = request.json.get("share_output")
        jid = secrets.token_hex(16)
        if type(share) is not bool:
            abort(400, "share_output must be boolean")
        with write() as conn:
            row, blocks = owned(aid, rev)
            if bid not in blocks:
                abort(400, "Unknown block")
            value = json.loads(row["data"]).get(bid, {})
            snap = {
                "block": blocks[bid],
                "answer": value.get("answer", blocks[bid].get("starter", "")),
                "hints": value.get("hints", 0),
            }
            if share:
                snap["output"] = value.get("output", "")
            conn.execute(
                "INSERT INTO jobs(id,uid,attempt_id,block_id,revision,snapshot) VALUES(?,?,?,?,?,?)",
                (jid, g.uid, aid, bid, rev, json.dumps(snap)),
            )
        return jsonify(id=jid), 201

    @app.get("/api/proposals")
    def proposals():
        aid = request.args.get("attempt_id", "")
        owned(aid)
        job_id = request.args.get("job_id")
        rows = db().execute(
            "SELECT id,block_id,revision,proposal AS text,snapshot FROM jobs "
            "WHERE uid=? AND attempt_id=? AND substr(id,1,2)<>'h-' ORDER BY rowid",
            (g.uid, aid),
        )
        replies, latest = [], {}
        submitted = None
        for row in rows:
            latest[row["block_id"]] = row
            if row["id"] == job_id:
                submitted = row
            if row["text"] is not None:
                replies.append({key: row[key] for key in ("id", "block_id", "revision", "text")})

        def receipt(row):
            sample = json.loads(row["snapshot"])
            block = sample["block"]
            result = {
                "id": row["id"], "block_id": row["block_id"], "revision": row["revision"],
                "completed": row["text"] is not None, "answer": sample["answer"],
                "title": block.get("title"), "prompt": block.get("prompt", ""),
            }
            if "output" in sample:
                result["output"] = sample["output"]
            return result

        if job_id is not None and submitted is None:
            abort(404)
        return jsonify(
            proposals=replies,
            pending=[receipt(row) for row in latest.values() if row["text"] is None],
            receipt=receipt(submitted) if submitted is not None else None,
        )

    # Separate namespace: legacy feedback is never submitted to the model.
    def tutor_owner():
        owner = one("SELECT id FROM users ORDER BY id LIMIT 1")
        return owner["id"] if owner else None

    def tutor_auth():
        key = request.headers.get("Authorization", "")
        expected = app.config.get("TUTOR_HASH")
        if not expected or not key.startswith("Bearer ") or not secrets.compare_digest(
            digest(key[7:]), expected
        ):
            abort(401, "Invalid tutor credentials")

    def thread(uid, aid, bid):
        rows = db().execute(
            "SELECT id,snapshot,revision,proposal,until FROM jobs WHERE uid=? "
            "AND attempt_id=? AND block_id=? AND substr(id,1,2)='h-' ORDER BY rowid DESC LIMIT 20",
            (uid, aid, bid),
        )
        turns = []
        for row in rows:
            snap = json.loads(row['snapshot'])
            turns.append(dict(id=row['id'], revision=row['revision'], answer=snap['answer'],
                              question=snap['question'], shared_output='output' in snap,
                              reply=row['proposal'], working=(row['until'] or 0) > time.time()
                              and row['proposal'] is None))
        return turns[::-1]

    def lecture_section(lid, bid):
        aid, title = lecture_target(lid)
        for index, section in enumerate(lectures[lid]):
            if bid == f"section-{index}":
                return aid, title, dict(title=section["title"], prompt=section["prompt"], type="reading")
        return abort(400, "Unknown lecture section")

    @app.get('/api/tutor')
    def read_thread():
        bid = request.args.get('block_id', '')
        if 'lesson_id' in request.args:
            if set(request.args) != {'lesson_id', 'block_id'}:
                abort(400, 'Invalid lecture target')
            aid, _, _ = lecture_section(request.args['lesson_id'], bid)
        else:
            aid = request.args.get('attempt_id', '')
            owned(aid)
        return jsonify(turns=thread(g.uid, aid, bid))

    def tutor_text(value, size):
        if not isinstance(value, str) or len(value)>size or '\x00' in value:
            abort(400, 'Invalid tutor text')
        try:
            value.encode('utf-8')
        except UnicodeError:
            abort(400, 'Invalid tutor text')
        return value.strip()

    @app.post('/api/tutor')
    def ask_tutor():
        bid = field_id('block_id')
        question = tutor_text(request.json.get('question',''), 4000)
        share = request.json.get('share_output')
        if type(share) is not bool:
            abort(400, 'Specify output consent')
        if not app.config.get('TUTOR_HASH'):
            abort(503, 'Tutor not connected')
        jid = 'h-' + secrets.token_hex(16)
        with write() as conn:
            if g.uid != tutor_owner():
                abort(403)
            if 'lesson_id' in request.json:
                if share or not question or set(request.json) != {
                    'lesson_id', 'block_id', 'question', 'share_output'
                }:
                    abort(400, 'Expected a lecture question without output')
                lid = field_id('lesson_id')
                aid, title, block = lecture_section(lid, bid)
                rev = 0
                conn.execute(
                    "INSERT INTO attempts(id,uid,lesson_id,data,revision) VALUES(?,?,?,'{}',0) "
                    "ON CONFLICT(id) DO NOTHING", (aid, g.uid, lid),
                )
                snap = dict(question=question, answer='', lesson=title, lesson_id=lid, block=block)
            else:
                aid, rev = field_id('attempt_id'), revision()
                row, blocks = owned(aid, rev)
                if bid not in blocks or blocks[bid]['type']=='reading':
                    abort(400, 'Unknown exercise')
                value = json.loads(row['data']).get(bid, {})
                block = blocks[bid]
                snap = dict(question=question, answer=value.get('answer',block['starter']),
                            lesson=titles.get(row['lesson_id']) or json.loads(row['body'])['title'], lesson_id=row['lesson_id'],
                            block={k:block[k] for k in ('title','prompt','type')})
                if share:
                    snap['output'] = value.get('output','')
            if one("SELECT 1 FROM jobs WHERE uid=? AND attempt_id=? AND block_id=? "
                   "AND substr(id,1,2)='h-' AND proposal IS NULL", g.uid, aid, bid):
                abort(409, 'Already waiting for a reply')
            now = int(time.time())
            conn.execute('DELETE FROM limits WHERE expires<=?', (now,))
            conn.execute('INSERT INTO limits VALUES(?,1,?) ON CONFLICT(key) DO UPDATE SET count=count+1',
                         ('live-tutor', now+600))
            if one('SELECT count FROM limits WHERE key=?', 'live-tutor')['count']>20:
                abort(429, 'Please try again in a few minutes')
            conn.execute('INSERT INTO jobs(id,uid,attempt_id,block_id,revision,snapshot) VALUES(?,?,?,?,?,?)',
                         (jid, g.uid, aid, bid, rev, json.dumps(snap)))
        return jsonify(id=jid), 201

    @app.post('/api/agent/tutor/claim')
    def claim_tutor():
        tutor_auth()
        uid = tutor_owner()
        sql = ("SELECT * FROM jobs WHERE uid=? AND substr(id,1,2)='h-' AND proposal IS NULL "
               "AND (until IS NULL OR until<=?) ORDER BY rowid LIMIT 1")
        now = int(time.time())
        if not one(sql, uid, now):
            return jsonify(request=None)
        with write() as conn:
            row = one(sql, uid, now)
            if not row:
                return jsonify(request=None)
            conn.execute('UPDATE jobs SET until=? WHERE id=?', (now+300, row['id']))
            snap = json.loads(row['snapshot'])
            previous = thread(uid, row['attempt_id'], row['block_id'])
            history = [{k:t[k] for k in ('question','answer','reply','revision')}
                       for t in previous if t['reply'] is not None][-8:]
            return jsonify(request=dict(id=row['id'], snapshot=snap, history=history,
                                        revision=row['revision']))

    @app.post('/api/agent/tutor/reply')
    def tutor_reply():
        tutor_auth()
        jid = field_id('id')
        text = tutor_text(request.json.get('text'), 32000)
        if not text or not jid.startswith('h-'):
            abort(400)
        with write() as conn:
            result = conn.execute('UPDATE jobs SET proposal=? WHERE id=? AND uid=? AND proposal IS NULL AND until>?',
                                  (text, jid, tutor_owner(), int(time.time())))
            if result.rowcount != 1:
                abort(409, 'Request closed or lease expired')
        return jsonify(id=jid), 201

    @app.post("/api/agent/claim")
    def claim():
        agent = authorize("assist")
        now = int(time.time())
        with write() as conn:
            row = one(
                "SELECT * FROM jobs WHERE uid=? AND substr(id,1,2)<>'h-' AND proposal IS NULL AND (claim IS NULL OR until<=?) ORDER BY rowid LIMIT 1",
                agent["uid"],
                now,
            )
            if not row:
                return jsonify(request=None)
            conn.execute(
                "UPDATE jobs SET claim=?,until=? WHERE id=?",
                (agent["hash"], now + 900, row["id"]),
            )
            result = {
                "id": row["id"],
                "block_id": row["block_id"],
                "revision": row["revision"],
                "snapshot": json.loads(row["snapshot"]),
            }
        return jsonify(request=result)

    @app.post("/api/agent/requests/<jid>/proposal")
    def submit(jid):
        agent = authorize("assist")
        text = request.json.get("text")
        if not isinstance(text, str) or "\x00" in text or not text.strip() or len(text) > 32000:
            abort(400, "Invalid proposal text")
        with write() as conn:
            row = one(
                "SELECT * FROM jobs WHERE id=? AND uid=? AND claim=?",
                jid,
                agent["uid"],
                agent["hash"],
            )
            if not row:
                abort(404)
            if row["proposal"] is not None or row["until"] <= time.time():
                abort(409, "Closed or expired claim")
            conn.execute("UPDATE jobs SET proposal=? WHERE id=?", (text, jid))
        return jsonify(id=jid), 201

    @app.post("/api/agent/lessons")
    def publish():
        agent = authorize("publish")
        lesson = validated_lesson(request.json)
        series = lesson["id"]
        with write() as conn:
            row = one(
                "SELECT count(*) AS n FROM lessons WHERE uid=? AND json_extract(body,'$.series_id')=?",
                agent["uid"],
                series,
            )
            lesson.update(
                id=secrets.token_hex(16), series_id=series, version=row["n"] + 1
            )
            conn.execute(
                "INSERT INTO lessons VALUES(?,?,?)",
                (lesson["id"], agent["uid"], json.dumps(lesson)),
            )
        return jsonify(lesson=lesson), 201

    return app


def authorize(scope):
    auth = request.headers.get("Authorization", "")
    if not auth.startswith("Bearer "):
        abort(401, "Bearer token required")
    row = one("SELECT * FROM agents WHERE hash=?", digest(auth[7:]))
    if not row:
        abort(401, "Invalid bearer token")
    if scope not in row["scopes"].split(","):
        abort(403, "Insufficient scope")
    return row


def validated_lesson(lesson):
    fields = {"id", "title", "status", "topic"}

    def texts(obj, keys):
        return isinstance(obj, dict) and all(isinstance(obj.get(k), str) for k in keys)

    def strings(values):
        return isinstance(values, list) and all(isinstance(x, str) for x in values)

    def identifier(value):
        return re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", value
        ) and value not in ("constructor", "prototype")

    if (
        not texts(lesson, fields)
        or not identifier(lesson["id"])
        or set(lesson) != fields | {"blocks"}
    ):
        abort(400, "Invalid lesson fields")
    blocks = lesson["blocks"]
    if not isinstance(blocks, list) or not 1 <= len(blocks) <= 128:
        abort(400, "Invalid blocks")
    seen = set()
    for block in blocks:
        req = {"id", "title", "prompt", "type", "starter"}
        if (
            not texts(block, req)
            or not identifier(block["id"])
            or block["id"] in seen
            or set(block) - req - {"tests", "options", "hints"}
        ):
            abort(400, "Invalid block")
        if (
            not strings(block.get("hints"))
            or not strings(block.get("options", []))
            or not isinstance(block.get("tests", ""), str)
        ):
            abort(400, "Invalid block content")
        seen.add(block["id"])
    return dict(lesson)


def field_id(key):
    value = request.json.get(key)
    if not isinstance(value, str) or not 1 <= len(value) <= 150:
        abort(400, "Invalid " + key)
    return value


def revision():
    rev = request.json.get("revision")
    if type(rev) is not int or rev < 0:
        abort(400, "Invalid revision")
    return rev


# Only refresh original wording that assumed a retired lecture example.
_PRIOR_PROMPTS = {
    ('course-04', 'optimal', 'math'): 'Keep the two success probabilities fixed but let 0 < p < 1 vary. Expand D and N by first action, cancel their common factor and find the p where b★ equals J.',
    ('course-07', 'support', 'text'): 'Two batches of 50 contain no R. One sampler flips a fair coin. The other masks R. Which sampling design admits unbiased IS for arbitrary terminal rewards? Explain what the observed ESS can and cannot tell you.',
    ('course-07', 'prefix', 'math'): 'Use an auxiliary reward r₁ equal to one for L and zero for R. Show the conditional sum that removes ρ₂, then find the expected terminal estimate if you incorrectly erase ρ₁ instead. Keep x fixed.',
    ('course-07', 'decision', 'quiz'): 'A new policy changes only how often it selects L. Old logs cover all paths. Which weight gives an unbiased estimate of the new terminal success rate without modeling rewards? Explain why.',
}


def refresh_prompt(lid, block):
    key = (lid, block["id"], block["type"])
    if key not in _PRIOR_PROMPTS or block["prompt"] != _PRIOR_PROMPTS[key]:
        return
    current = current_app.extensions["published_blocks"].get(key[:2])
    if current and current["type"] == block["type"]:
        block["prompt"] = current["prompt"]


def owned(aid, rev=None):
    if aid.startswith(LECTURE_PREFIX):
        abort(404)
    row = one(
        "SELECT a.*,l.body FROM attempts a JOIN lessons l ON l.id=a.lesson_id WHERE a.id=? AND a.uid=?",
        aid,
        g.uid,
    )
    if not row:
        abort(404)
    if rev is not None and row["revision"] != rev:
        abort(409, "Attempt revision has changed")
    blocks = json.loads(row["body"])["blocks"]
    for block in blocks:
        refresh_prompt(row["lesson_id"], block)
    return row, {b["id"]: b for b in blocks}


def attempt(row):
    return {
        "id": row["id"],
        "lesson_id": row["lesson_id"],
        "revision": row["revision"],
        "data": json.loads(row["data"]),
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    commands = p.add_subparsers(dest="command", required=True)
    commands.add_parser("create-user").add_argument("email")
    issue = commands.add_parser("issue-token")
    issue.add_argument("email")
    issue.add_argument(
        "--scope", action="append", choices=("assist", "publish"), required=True
    )
    commands.add_parser("revoke-tokens").add_argument("email")
    serve = commands.add_parser("serve")
    serve.add_argument("--port", type=int, default=8000)
    args = p.parse_args()
    app = create_app()
    if args.command == "serve":
        app.run(
            host="127.0.0.1",
            port=args.port,
            debug=False,
            use_reloader=False,
            threaded=True,
        )
        return
    with app.app_context():
        try:
            if args.command == "create-user":
                pw = getpass.getpass("New password: ")
                if pw != getpass.getpass("Confirm password: "):
                    raise ValueError("Passwords differ")
                create_user(args.email, pw)
            elif args.command == "issue-token":
                print(issue_token(args.email, args.scope))
            else:
                user = one(
                    "SELECT id FROM users WHERE email=?", args.email.strip().lower()
                )
                if not user:
                    raise ValueError("Unknown user")
                with write() as conn:
                    conn.execute(
                        "UPDATE jobs SET claim=NULL,until=NULL WHERE uid=?",
                        (user["id"],),
                    )
                    conn.execute("DELETE FROM agents WHERE uid=?", (user["id"],))
        except (ValueError, sqlite3.IntegrityError) as err:
            p.exit(2, str(err) + "\n")


if __name__ == "__main__":
    main()
