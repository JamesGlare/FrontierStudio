import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import app


class CourseAPI(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        block = dict(id="section-0", type="code", starter="private", title="Practice",
                     prompt="Exercise", hints=[])
        lessons = [dict(id=lid, title=lid, topic="Demo", status="ready", blocks=[block])
                   for lid in ("course-01", "course-02", "other")]
        sections = [dict(title="Intro", prompt="Server text"), dict(title="Next", prompt="More")]
        (root / "seed.json").write_text(json.dumps(lessons))
        (root / "lectures.json").write_text(json.dumps({l["id"]: sections for l in lessons[:2]}))
        with patch.object(app, "ROOT", root):
            self.app = app.create_app(root / "db", secure=False)
        self.app.config.update(TESTING=True, TUTOR_HASH=app.digest("worker"))
        self.owner, self.other = self.app.test_client(), self.app.test_client()
        with self.app.app_context():
            for i, client in enumerate((self.owner, self.other), 1):
                app.db().execute("INSERT INTO users VALUES(?,?,?)", (i, f"{i}@example.test", "unused"))
                app.db().execute("INSERT INTO sessions VALUES(?,?,?)", (app.digest(str(i)), i, 9999999999))
                client.set_cookie("frontier_session", str(i))
        self.target = dict(lesson_id="course-01", block_id="section-0")
        self.ask = dict(self.target, question="Why?", share_output=False)

    def post(self, path, body, client=None):
        return (client or self.owner).post("/api/" + path, json=body, headers={"Origin": "http://localhost"})

    def test_progress(self):
        for done in (True, True, False):
            body = dict(lesson_id="course-01", done=done)
            self.assertEqual(self.post("progress", body).status_code, 200)
            library = self.owner.get("/api/library").json
            self.assertEqual(library["completed"], ["course-01"] if done else [])
            self.assertEqual(library["attempts"], [])
            self.assertEqual(self.other.get("/api/library").json["completed"], [])
        self.assertEqual(self.post("progress", dict(body, done=1)).status_code, 400)
        for lid in ("other", "missing"):
            self.assertEqual(self.post("progress", dict(body, lesson_id=lid)).status_code, 404)

    def test_hidden_attempt_cannot_be_used_as_practice(self):
        self.post("progress", dict(lesson_id="course-01", done=True))
        with self.app.app_context():
            aid = app.one("SELECT id FROM attempts")["id"]
        target = dict(attempt_id=aid, block_id="section-0")
        save = self.owner.put("/api/attempts/" + aid, json=dict(revision=0, data={}),
                              headers={"Origin": "http://localhost"})
        self.assertEqual(save.status_code, 404)
        for path in ("proposals", "tutor"):
            self.assertEqual(self.owner.get("/api/" + path, query_string=target).status_code, 404)
        for path in ("requests", "tutor"):
            payload = dict(target, revision=0, question="Why?", share_output=True)
            self.assertEqual(self.post(path, payload).status_code, 404)

    def test_lecture_thread(self):
        def turns(client, **changes):
            return client.get("/api/tutor", query_string=dict(self.target, **changes)).json["turns"]

        def worker(path, **body):
            return self.owner.post("/api/agent/tutor/" + path, json=body,
                                   headers={"Authorization": "Bearer worker"}).json

        self.assertEqual(self.owner.get("/api/tutor", query_string=self.target).status_code, 200)
        self.assertEqual(turns(self.owner), [])
        response = self.post("tutor", self.ask)
        self.assertEqual(response.status_code, 201)
        self.assertEqual(self.post("tutor", self.ask).status_code, 409)
        job = worker("claim")["request"]
        self.assertEqual(job["id"], response.json["id"])
        self.assertEqual(job["snapshot"], dict(question="Why?", answer="", lesson="course-01",
                         lesson_id="course-01", block=dict(title="Intro", prompt="Server text", type="reading")))
        worker("reply", id=job["id"], text="Because")
        self.post("progress", dict(lesson_id="course-01", done=True))
        self.assertEqual(turns(self.owner)[0]["reply"], "Because")
        self.assertEqual(turns(self.other), [])
        self.assertEqual(turns(self.owner, block_id="section-1"), [])
        self.assertEqual(turns(self.owner, lesson_id="course-02"), [])
        self.assertEqual(self.post("tutor", self.ask, self.other).status_code, 403)
        self.assertEqual(self.post("tutor", self.ask).status_code, 201)
        self.assertEqual(worker("claim")["request"]["history"], [
            dict(question="Why?", answer="", revision=0, reply="Because")])
        library = self.owner.get("/api/library").json
        self.assertEqual(library["completed"], ["course-01"])
        self.assertEqual(library["attempts"], [])

    def test_strict_lecture_inputs(self):
        for extra in (dict(attempt_id="fake"), dict(revision=0), dict(prompt="fake"),
                      dict(output="fake"), dict(share_output=True), dict(question="  "),
                      dict(block_id="section-00"), dict(block_id="section-2")):
            with self.subTest(extra=extra):
                self.assertEqual(self.post("tutor", dict(self.ask, **extra)).status_code, 400)
        for extra in (dict(attempt_id="fake"), dict(revision=0), dict(block_id="section--1")):
            query = dict(self.target, **extra)
            self.assertEqual(self.owner.get("/api/tutor", query_string=query).status_code, 400)
        with self.app.app_context():
            self.assertIsNone(app.one("SELECT id FROM attempts"))
