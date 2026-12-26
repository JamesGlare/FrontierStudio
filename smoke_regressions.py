"""Local Chrome regressions: python -m unittest smoke_regressions."""
import unittest

from playwright.sync_api import sync_playwright, expect

import test_app


class Browser(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        cls.browser = pw.chromium.launch(channel="chrome", chromium_sandbox=True)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.server = test_app.Platform()
        self.addCleanup(self.server.doCleanups)
        self.server.setUp()
        self.page = self.browser.new_page()
        self.addCleanup(self.page.close)
        self.page.set_default_timeout(4000)
        self.page.route("https://cdn.jsdelivr.net/**", lambda route: route.abort())
        self.page.on("dialog", lambda dialog: dialog.accept())
        self.page.goto(self.server.origin)
        self.answer = self.page.locator("#answer-0")

    def login(self, who="one"):
        self.page.fill("#email", who + "@example.test")
        self.page.fill("#password", self.server.pw)
        self.page.click("#form button")
        expect(self.page.locator("#workspace")).to_be_visible()

    def start(self):
        self.login()
        self.page.click("#nav button")
        self.page.get_by_text("Start attempt", exact=True).click()
        expect(self.answer).to_have_value("x = 1")

    def test_feedback_receipt(self):
        def changed_lesson(route):
            response = route.fetch()
            library = response.json()
            library["lessons"][0]["blocks"][0].update(title="Changed", prompt="New prompt")
            route.fulfill(response=response, json=library)

        self.page.route("**/api/library", changed_lesson)
        self.start()
        self.answer.fill('First draft')
        panel = self.page.locator('article details').first
        panel.locator('summary').click()
        panel.get_by_text('Request feedback', exact=True).click()
        expect(panel.get_by_text('Saved to the queue', exact=False)).to_be_visible(timeout=2000)
        self.answer.fill('Private edit')
        panel.get_by_text('Check proposals').click()
        preview = panel.get_by_label('Message for Hecate')
        expect(preview).to_be_visible()
        self.assertIn('First draft', preview.input_value())
        self.assertNotIn('Private edit', preview.input_value())
        self.assertNotIn('Output:', preview.input_value())
        expect(self.answer).to_have_value('Private edit')
        self.assertIn('· B\nDo it', preview.input_value())
        expect(panel.get_by_role('status')).to_contain_text('unsaved draft')
        self.page.get_by_text('Save attempt', exact=True).click()
        self.page.get_by_text('Attempt saved', exact=False).wait_for()
        panel.locator('summary').click()
        panel.get_by_text('Check proposals').click()
        expect(panel.get_by_role('status')).to_contain_text('older revision')

    def test_immediate_feedback_receipt(self):
        self.start()
        server = self.server

        def reply_before_get(route):
            response = route.fetch()
            job = server.call("POST", "agent/claim", {}, token=server.token)[1]["request"]
            self.assertEqual(job["id"], response.json()["id"])
            path = "agent/requests/" + job["id"] + "/proposal"
            server.call("POST", path, {"text": "Already reviewed"}, token=server.token)
            route.fulfill(response=response)

        self.page.route("**/api/requests", reply_before_get)
        panel = self.page.locator("article details").first
        panel.locator("summary").click()
        panel.get_by_text("Request feedback", exact=True).click()
        expect(panel.get_by_text("Already reviewed")).to_be_visible()
        expect(panel.get_by_role("status")).to_contain_text("Proposal received")
        self.assertIn("x = 1", panel.get_by_label("Message for Hecate").input_value())

    def test_python_comments(self):
        self.start()
        block = self.page.locator("article").first
        block.get_by_text("Reveal next hint").click()
        block.get_by_text("Append hint").click()
        suffix = "\n\n# one\n# two\n# three\n# four"
        self.assertEqual(self.answer.input_value(), "x = 1" + suffix)
        block.locator("summary").click()
        block.get_by_text("Request feedback", exact=True).click()
        self.page.get_by_text("Feedback requested.").wait_for()
        server = self.server
        job = server.call("POST", "agent/claim", {}, token=server.token)[1]["request"]
        path = "agent/requests/" + job["id"] + "/proposal"
        body = {"text": "one\rtwo\r\nthree\nfour"}
        self.assertEqual(server.call("POST", path, body, token=server.token)[0], 201)
        block.get_by_text("Check proposals").click()
        block.get_by_text("Append proposal").click()
        self.page.get_by_text("Proposal appended and saved.").wait_for()
        self.assertEqual(self.answer.input_value(), "x = 1" + suffix * 2)

    def test_lecture_precedes_practice(self):
        self.page.unroute("https://cdn.jsdelivr.net/**")
        self.page.reload()
        import json
        import sqlite3
        from pathlib import Path

        lessons = json.loads(Path(__file__).with_name("seed.json").read_text())
        chapters = [lesson for lesson in lessons if lesson["id"].startswith("rl-")]
        self.assertEqual(len(chapters), 6)
        stored = json.loads(json.dumps(chapters))
        for lesson in stored:
            lesson["title"] = "Old title"
            for block in lesson["blocks"]:
                if block["type"] == "reading":
                    block["title"] = "Old reading"
                    block["prompt"] = "Old reading text"
        with sqlite3.connect(self.server.db) as db:
            db.executemany("INSERT INTO lessons(id, body) VALUES (?, ?)",
                           [(l["id"], json.dumps(l)) for l in stored])
        self.login()
        for chapter in chapters:
            if chapter['id'] == 'rl-06-v1':
                expect(self.page.locator('[data-lesson="rl-06-v1"]')).to_have_text('06 · PPO', timeout=2000)
                self.assertEqual(chapter['title'], '06 · PPO')
            self.page.get_by_role("button", name=chapter["title"]).click()
            editor = self.page.locator("#editor")
            expect(editor.locator(":scope > .essay .formula").first).to_be_visible()
            titles = editor.locator(":scope > .essay h3").all_text_contents()
            self.assertGreaterEqual(len(titles), 3)
            self.assertNotIn('Old reading text', editor.inner_text())
            key = editor.locator(':scope > details').first
            key.locator('summary').click()
            expect(key).to_contain_text('ρ (rho)', timeout=1000)
            key.locator('summary').click()
            prose = editor.locator(':scope > .essay').all_text_contents()
            if chapter['id'] in ('rl-03-v1', 'rl-06-v1'):
                self.assertIn('ρ (rho)', ' '.join(prose))
                self.assertIn('Group Relative Policy Optimisation', ' '.join(prose))
            if chapter['id'] == 'rl-06-v1':
                penalty, reuse = prose[3:5]
                self.assertLess(penalty.index('wrong key'), penalty.index('subtract the mean'))
                self.assertLess(reuse.index('saved tokens'), reuse.index('ρ (rho)'))
                self.assertIn('same prefix', reuse)
                self.assertEqual(editor.locator('.essay .formula').count(), editor.locator('.essay .katex').count())
                self.assertEqual(editor.locator('.katex-error').count(), 0)
            if chapter['id'] == 'rl-03-v1':
                self.assertTrue(titles[0].startswith('GRPO ·'))
                self.assertTrue(any(t.startswith('RLOO, GRPO and Dr GRPO') for t in titles))
            editor.get_by_text("Skip to practice", exact=True).click()
            expect(editor.get_by_role("heading", name="Practice")).to_be_focused()
            editor.get_by_text("Start attempt", exact=True).click()
            expect(self.answer).to_be_focused()
            self.assertEqual(editor.locator(":scope > .essay h3").all_text_contents(), titles)
            self.assertTrue(editor.locator(":scope > .essay ~ article").count())
            self.assertEqual(editor.locator(":scope > article ~ .essay").count(), 0)

    def test_proposal_after_readings(self):
        import json
        import sqlite3
        from pathlib import Path

        server = self.server
        lessons = json.loads(Path(__file__).with_name("seed.json").read_text())
        chapter = next(l for l in lessons if l["id"] == "rl-02-v1")
        with sqlite3.connect(server.db) as db:
            db.execute("INSERT INTO lessons(id, body) VALUES (?, ?)",
                       (chapter["id"], json.dumps(chapter)))
        self.login()
        self.page.get_by_role("button", name=chapter["title"]).click()
        self.page.get_by_text("Start attempt", exact=True).click()
        block = self.page.locator("article").filter(has=self.page.locator("#answer-3"))
        block.locator("summary").click()
        block.get_by_text("Request feedback", exact=True).click()
        self.page.get_by_text("Feedback requested.").wait_for()
        job = server.call("POST", "agent/claim", {}, token=server.token)[1]["request"]
        path = "agent/requests/" + job["id"] + "/proposal"
        body = {"text": "Check the baseline."}
        self.assertEqual(server.call("POST", path, body, token=server.token)[0], 201)
        block.get_by_text("Check proposals").click()
        expect(block.get_by_text(body["text"], exact=True)).to_be_visible()

    def expire(self):
        self.answer.fill("private draft")
        self.page.context.clear_cookies()
        self.page.get_by_text("Save attempt", exact=True).click()
        expect(self.page.locator("#login")).to_be_visible()
        self.assertEqual(self.page.locator("#editor").inner_html(), "")

    def test_expired_draft(self):
        self.start()
        self.expire()
        server = self.server
        cookie = server.login()
        server.call("POST", "attempts", {"lesson_id": "seed"}, cookie)
        self.page.fill("#password", "wrong")
        self.page.click("#form button")
        expect(self.page.locator("#status.error")).to_be_visible()
        self.assertEqual(self.page.locator("#editor").inner_html(), "")
        self.login()
        self.assertEqual(self.answer.count(), 1)
        self.assertEqual(self.answer.input_value(), "private draft")
        expect(self.page.locator("#saveState")).to_have_text("Unsaved changes")
        self.page.get_by_text("Save attempt", exact=True).click()
        self.page.get_by_text("Attempt saved").wait_for()
        records = server.call("GET", "library", cookie=cookie)[1]["attempts"]
        self.assertEqual(records[0]["data"]["b"]["answer"], "private draft")
        self.assertEqual(records[1]["data"], {})

    def test_different_account(self):
        self.start()
        self.expire()
        self.login("two")
        self.assertEqual(self.answer.count(), 0)
        self.page.click("#nav button")
        self.page.get_by_text("Start attempt", exact=True).click()
        expect(self.answer).to_have_value("x = 1")

    def test_expired_stale_draft(self):
        self.start()
        self.expire()
        server = self.server
        cookie = server.login()
        aid = server.call("GET", "library", cookie=cookie)[1]["attempts"][0]["id"]
        body = {"revision": 0, "data": {"b": {"answer": "newer"}}}
        self.assertEqual(server.call("PUT", "attempts/" + aid, body, cookie)[0], 200)
        self.login()
        self.assertEqual(self.answer.count(), 1)
        self.assertEqual(self.answer.input_value(), "private draft")
        expect(self.page.locator("#status")).to_contain_text("changed elsewhere")
        self.page.get_by_text("Save attempt", exact=True).click()
        expect(self.page.locator("#status")).to_contain_text("changed elsewhere")
        current = server.call("GET", "library", cookie=cookie)[1]["attempts"][0]
        self.assertEqual(current["data"], body["data"])

    def test_missing_attempt(self):
        self.start()
        self.expire()
        server = self.server
        cookie = server.login()
        server.call("POST", "attempts", {"lesson_id": "seed"}, cookie)

        def omit_original(route):
            response = route.fetch()
            library = response.json()
            library["attempts"].pop(0)
            route.fulfill(response=response, json=library)

        self.page.route("**/api/library", omit_original)
        self.login()
        self.assertEqual(self.answer.count(), 0)
        self.page.click("#nav button")
        expect(self.answer).to_have_value("x = 1")

    def test_login_without_script(self):
        page = self.browser.new_page(java_script_enabled=False)
        self.addCleanup(page.close)
        page.route("https://cdn.jsdelivr.net/**", lambda route: route.abort())
        page.goto(self.server.origin)
        self.assertEqual(page.locator("#form").get_attribute("method"), "post")
        for control in page.locator("#form input, #form button").all():
            self.assertTrue(control.is_disabled())
