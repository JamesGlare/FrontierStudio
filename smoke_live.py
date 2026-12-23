"""Run with python -m unittest smoke_live. Real Chrome, loopback server and tutor HTTP client."""
import secrets
import unittest
from hashlib import sha256

from playwright.sync_api import expect, sync_playwright

import test_app


class LiveTutor(unittest.TestCase):
    def setUp(self):
        self.server = test_app.Platform()
        self.addCleanup(self.server.doCleanups)
        self.server.setUp()
        self.token = secrets.token_urlsafe(32)
        self.server.app.config['TUTOR_HASH'] = sha256(self.token.encode()).hexdigest()
        pw = sync_playwright().start()
        self.addCleanup(pw.stop)
        browser = pw.chromium.launch(channel='chrome', chromium_sandbox=True)
        self.addCleanup(browser.close)
        self.page = browser.new_page()
        self.page.set_default_timeout(5000)
        self.page.goto(self.server.origin)
        self.login()
        self.page.get_by_text('Start attempt', exact=True).click()
        self.panel = self.page.locator('article details').first
        self.question = self.panel.get_by_label('Question (optional)')
        self.ask = self.panel.get_by_role('button', name='Ask Hecate', exact=True)

    def login(self):
        self.page.fill('#email', 'one@example.test')
        self.page.fill('#password', self.server.pw)
        self.page.click('#form button')
        self.page.click('#nav button')

    def agent(self, path, body):
        status, data, _ = self.server.call('POST', 'agent/tutor/' + path, body,
                                           token=self.token, origin=False)
        self.assertIn(status, (200, 201), data)
        return data

    def test_draft(self):
        self.page.context.set_offline(True)
        self.panel.locator('summary').click()
        expect(self.panel.get_by_text('Unable to load replies', exact=False)).to_be_visible()
        expect(self.ask).to_be_disabled()
        self.page.context.set_offline(False)
        expect(self.ask).to_be_visible()
        self.question.fill('Keep until logout')
        self.page.fill('#answer-0', 'x = 2')
        self.page.get_by_text('Save attempt', exact=True).click()
        self.page.get_by_text('Attempt saved').wait_for()
        self.panel.locator('summary').click()
        expect(self.question).to_have_value('Keep until logout')
        self.page.click('#logout')
        self.login()
        self.panel.locator('summary').click()
        expect(self.question).to_have_value('')

    def test_follow_up(self):
        page, panel = self.page, self.panel
        with page.expect_response('**/api/tutor?*') as history:
            panel.locator('summary').click()
        self.assertEqual(history.value.status, 200)
        answer = page.locator('#answer-0')
        answer.fill('x = 42')
        page.fill('#answer-1', 'unrelated private answer')
        self.question.fill('Why <b>this</b>?')
        share = panel.get_by_label('Include this exercise’s output')
        expect(share).not_to_be_checked()
        with page.expect_response('**/api/tutor') as sent:
            self.ask.click()
        self.assertEqual(sent.value.status, 201)
        self.assertFalse(sent.value.request.post_data_json['share_output'])
        expect(panel.get_by_text('Why <b>this</b>?', exact=True)).to_be_visible()
        expect(panel.get_by_text('x = 42', exact=True)).to_be_visible()
        expect(self.ask).to_be_disabled()
        job = self.agent('claim', {})['request']
        self.assertEqual(job['id'], sent.value.json()['id'])
        self.assertNotIn('unrelated private answer', str(job))
        answer.fill('Unsaved edit')
        self.question.fill('What next?')
        text = 'Try <img src=x>\n= x^2\n= y^2'
        self.agent('reply', {'id': job['id'], 'text': text})
        expect(panel.get_by_text('Try <img src=x>', exact=True)).to_be_visible(timeout=10000)
        expect(panel.locator('img')).to_have_count(0)
        expect(panel.locator('.formula')).to_have_count(2)
        if page.evaluate('!!window.katex'):
            expect(panel.locator('.katex-display')).to_have_count(2)
        else:
            expect(panel.locator('.formula').first).to_have_text('x^2')
        expect(self.question).to_be_focused()
        expect(self.question).to_have_value('What next?')
        expect(answer).to_have_value('Unsaved edit')
        share.check()
        with page.expect_response('**/api/tutor') as follow:
            self.ask.click()
        self.assertEqual(follow.value.status, 201)
        self.assertTrue(follow.value.request.post_data_json['share_output'])
        expect(share).not_to_be_checked()
        expect(panel.get_by_text('What next?', exact=True)).to_be_visible()
        expect(panel.get_by_text('Older revision', exact=False)).to_be_visible()
        page.reload()
        page.click('#nav button')
        panel.locator('summary').click()
        expect(panel.get_by_text('What next?', exact=True)).to_be_visible()
        expect(self.ask).to_be_disabled()


if __name__ == '__main__':
    unittest.main()
