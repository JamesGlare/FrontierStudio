"""Disposable authenticated course reader, practice and tutor smoke tests."""
import json
import secrets
import sqlite3
import unittest
from hashlib import sha256
from pathlib import Path
from playwright.sync_api import expect, Page
import test_app
import smoke_regressions


class Course(unittest.TestCase):
    page: Page
    server: test_app.Platform
    setUpClass = classmethod(smoke_regressions.Browser.setUpClass.__func__)
    login = smoke_regressions.Browser.login
    def setUp(self):
        smoke_regressions.Browser.setUp(self)
        self.page.unroute('https://cdn.jsdelivr.net/**')
        self.token = secrets.token_urlsafe(32)
        self.server.app.config['TUTOR_HASH'] = sha256(self.token.encode()).hexdigest()
        self.chapters = [l for l in json.loads(Path('seed.json').read_text()) if l['id'].startswith('course-')]
        for chapter in self.chapters:
            if chapter['id'] == 'course-07':
                chapter['blocks'][1]['prompt'] = 'Use an auxiliary reward r₁ equal to one for L and zero for R. Show the conditional sum that removes ρ₂, then find the expected terminal estimate if you incorrectly erase ρ₁ instead. Keep x fixed.'
            if chapter['id'] == 'course-04':
                chapter['blocks'][1]['prompt'] = "Keep the two success probabilities fixed but let 0 < p < 1 vary. Expand D and N by first action, cancel their common factor and find the p where b★ equals J."
            if 'Rₜ' in chapter.get('glossary', {}):
                chapter['glossary']['Gₜ'] = chapter['glossary'].pop('Rₜ')
        with sqlite3.connect(self.server.db) as db:
            db.executemany('INSERT INTO lessons(id,body) VALUES(?,?)', [(l['id'],json.dumps(dict(l, title='Earlier title') if l['id'] in ('course-15','course-16') else l)) for l in self.chapters])
        self.page.reload()
        self.login()

    def test_reader(self):
        g = self.page
        expect(g.locator('#editor h1')).to_have_text('Reinforcement learning for language models',timeout=1200)
        g.get_by_text('Research library',exact=True).click()
        expect(g.locator('#references a[href*="1707.06347"]').first).to_be_visible()
        g.get_by_text('Close',exact=True).click()
        g.get_by_text('Notation index',exact=True).click()
        g.get_by_label('Search notation').fill('Flat fraction')
        g.locator('#references').get_by_text('Flat fraction',exact=True).click()
        expect(g.locator('#editor h1')).to_contain_text('14 ·')
        expect(g.locator('.discuss').first).to_be_visible()
        expect(g.locator('article')).to_have_count(0)
        expect(g.locator('.essay .katex').first).to_be_visible()

    def test_kimi_sharding(self):
        g = self.page
        g.locator('[data-lesson="course-17"]').click()
        case = g.locator('#editor > .essay').filter(has_text='Kimi K3.1 Pro')
        boards = case.locator('svg.design')
        expect(boards).to_have_count(2, timeout=2200)
        expect(case.locator('a[href^="https://"]')).to_have_count(4)
        for term in ('838', '93.13', 'TP8', 'EP16', '8,192', '112', '56'):
            expect(case).to_contain_text(term)
        for width in (390, 1280):
            g.set_viewport_size(dict(width=width,height=870))
            self.assertTrue(boards.evaluate_all('els=>els.every(e=>[...e.querySelectorAll("text")].every(t=>t.getComputedTextLength()<326))'))
            self.assertTrue(g.evaluate('document.documentElement.scrollWidth <= innerWidth'))
        case.locator('details > summary').filter(has_text='Check').click()
        expect(case.locator('details').filter(has_text='10.74 ms').first).to_be_visible()

    def test_behaviour_atlas(self):
        g = self.page
        g.locator('[data-lesson="course-18"]').click(timeout=2000)
        essays = g.locator('#editor > .essay')
        expect(essays).to_have_count(12)
        self.assertTrue(essays.evaluate_all('els=>els.every(e=>e.querySelector("a") && e.textContent.includes("Test ·"))'))
        g.get_by_text('Research library',exact=True).click()
        g.locator('#references input').fill('citation')
        expect(g.locator('#references a').first).to_be_visible()
        g.get_by_text('Close',exact=True).click()
        g.get_by_text('Start attempt',exact=True).click()
        for i, answer in enumerate(['Fewer attempts','Compare at equal coverage','A paired intervention']):
            b = g.locator('article').nth(i)
            b.get_by_text(answer,exact=True).click()
            b.get_by_text('Check answer',exact=True).click()
            expect(b.get_by_role('status').filter(has_text='Correct.')).to_be_visible()
        g.get_by_text('Save attempt',exact=True).click()
        expect(g.locator('#saveState')).to_contain_text('Saved')
        g.reload()
        expect(g.locator('#answer-0')).to_have_value('Fewer attempts')

    def test_compute(self):
        g = self.page
        g.locator('[data-lesson="course-17"]').click()
        expect(g.locator('#editor .essay a[href*="dwarkesh.com"]')).to_have_count(2)
        expect(g.locator('#editor .essay .katex').first).to_be_visible()
        g.get_by_text('Start attempt',exact=True).click()
        expect(g.locator('article')).to_have_count(3)
        for i, answer in enumerate(['6ND', '160B', '658 TFLOP/s']):
            block = g.locator('article').nth(i)
            block.get_by_text(answer,exact=True).click()
            block.get_by_text('Check answer',exact=True).click()
            expect(block.get_by_role('status').filter(has_text='Correct.')).to_be_visible()
        g.get_by_text('Save attempt',exact=True).click()
        expect(g.locator('#saveState')).to_contain_text('Saved')
        g.reload()
        expect(g.locator('#answer-0')).to_have_value('6ND')

    def test_method_headings(self):
        g = self.page
        g.locator('#find').fill('Dr GRPO')
        g.locator('#editor .contents').filter(has_text='09 · GRPO').click(timeout=3000)
        headings = g.locator('#editor > .essay h3').all_text_contents()
        for term in ('GRPO', 'RLOO', 'Dr GRPO'):
            self.assertTrue(any(term in h for h in headings))
        self.assertIn('Dr GRPO', headings[4])
        first = g.locator('#editor > .essay').first
        expect(first).to_contain_text('behaviour policy')
        expect(first).to_contain_text('group mean reward')
        expect(first.locator('.katex annotation').filter(has_text='pi_{\\mathrm{old}}').first).to_be_attached()

    def test_return_notation(self):
        g = self.page
        g.get_by_text('Notation index', exact=True).click()
        g.get_by_label('Search notation').fill('Rₜ')
        expect(g.locator('#references').get_by_text('Rₜ', exact=True).first).to_be_visible(timeout=2000)
        g.get_by_text('Close', exact=True).click()
        for lid in ('course-01','course-02','course-03','course-05','course-06'):
            g.locator(f'[data-lesson="{lid}"]').click()
            prose = ' '.join(g.locator('#editor > .essay').all_text_contents())
            self.assertIn('Rₜ', prose)
            self.assertNotIn('Gₜ', prose)
            self.assertNotIn('G_t', prose)

    def test_general_reinforce(self):
        g = self.page
        g.locator('[data-lesson="course-03"]').click()
        essay = g.locator('#editor > .essay')
        text = ' '.join(essay.all_text_contents())
        self.assertIn('variable-length', text)
        self.assertNotIn('two-token', text)
        math = ' '.join(essay.locator('.katex annotation').all_text_contents())
        for term in (r'\prod_{t=1}^{T(y)}', r'\sum_{t=1}^{T(y)}', r'R_t', r'\frac{1}{T_i}'):
            self.assertIn(term, math)
        self.assertLess(math.index(r'\prod_{t=1}^{T(y)}'), math.index(r'\frac{1}{T_i}'))

    def test_general_baselines(self):
        g = self.page
        g.locator('[data-lesson="course-04"]').click()
        essay = g.locator('#editor > .essay')
        text = ' '.join(essay.all_text_contents())
        self.assertIn('variable-length', text)
        self.assertNotIn('two-token', text)
        self.assertNotIn('0.75', text)
        math = ' '.join(essay.locator('.katex annotation').all_text_contents())
        for term in (r'\|z_t\|', r'\widehat g_0', r'\operatorname{Cov}', r'G-1'):
            self.assertIn(term, math)
        self.assertIn('RLOO', text)
        g.get_by_text('Start attempt',exact=True).click()
        expect(g.locator('article').nth(1)).to_contain_text('distinct constants q₁ and q₂')

    def test_async_importance(self):
        g = self.page
        g.locator('[data-lesson="course-07"]').click()
        essay = g.locator('#editor > .essay')
        titles = essay.locator('h3').all_text_contents()
        self.assertIn('Async RL', titles[0])
        prose = ' '.join(essay.all_text_contents())
        for word in ('support', 'V-trace', 'AReaL', 'effective sample size', 'terminal reward'):
            self.assertIn(word, prose)
        self.assertIn('same positive support', essay.nth(1).inner_text())
        math = ' '.join(essay.locator('.katex annotation').all_text_contents())
        for term in (r'\prod', r'\chi', r'\nabla_\theta', r'W_{1:t}'):
            self.assertIn(term, math)
        for ref in ('1910.06508','1802.01561','2505.24298'):
            expect(essay.locator(f'a[href*="{ref}"]').first).to_be_visible()
        g.get_by_text('Start attempt',exact=True).click()
        expect(g.locator('article').nth(1)).to_contain_text('conditional probabilities')

    def test_gae_dialogue(self):
        g = self.page
        g.locator('[data-lesson="course-05"]').click()
        essay = g.locator('#editor > .essay').filter(has_text='like the baseline in grpo is wrong')
        expect(essay).to_contain_text('like infra failure even', timeout=2500)
        expect(essay).to_contain_text('credit-assignment mechanism')
        expect(essay.locator('.katex').first).to_be_visible()
        expect(essay.locator('.katex-error')).to_have_count(0)

    def test_critic_evidence(self):
        g = self.page
        g.locator('[data-lesson="course-08"]').click()
        essay = g.locator('#editor > .essay')
        for idx, ref, result in [(8,'2611.32013','342'),(9,'2611.35388','29.27%'),(10,'2609.39247','18.5%')]:
            section = essay.nth(idx)
            expect(section.locator(f'a[href*="{ref}"]')).to_be_visible(timeout=2000)
            expect(section).to_contain_text(result)
        expect(essay.nth(8).locator('.katex').first).to_be_visible()
        expect(g.locator('article')).to_have_count(0)

    def test_framework_design(self):
        g = self.page
        g.locator('[data-lesson="course-13"]').click()
        boards = g.locator('.essay > svg.design')
        expect(boards).to_have_count(10, timeout=2200)
        for width in (390, 1280):
            g.set_viewport_size(dict(width=width, height=850))
            self.assertTrue(g.evaluate('document.documentElement.scrollWidth <= innerWidth'))
            self.assertTrue(boards.evaluate_all('els=>els.every(e=>[...e.querySelectorAll("text")].every(t=>t.getComputedTextLength()<326))'))
        for term in ('time.sleep', 'parent_id', 'compaction', 'pairwise', 'StalenessManager'):
            expect(g.locator('.essay').filter(has_text=term).first).to_be_visible()
        expect(g.locator('.essay a[href*="L814-L831"]')).to_be_visible()
        audit = g.locator('.essay > details').filter(has_text='two-answer audit')
        audit.locator('summary').click()
        expect(audit.locator('.katex').first).to_be_visible()

    def test_tracker(self):
        g = self.page
        g.locator('[data-lesson="course-14"]').click()
        g.get_by_text('Mark as read', exact=True).click(timeout=1500)
        expect(g.locator('[data-lesson="course-14"]')).to_have_class('read')
        g.reload()
        expect(g.get_by_text('Mark as unread',exact=True)).to_be_visible()
        expect(g.locator('article')).to_have_count(0)

    def test_capstone(self):
        g = self.page
        g.locator('[data-lesson="course-14"]').click()
        g.get_by_text('Start attempt',exact=True).click()
        first = g.locator('article').first
        first.get_by_text('Run tests',exact=True).click()
        expect(first.locator('pre')).to_contain_text('12 checks passed', timeout=65000)
        g.get_by_text('Save attempt',exact=True).click()
        expect(g.locator('#saveState')).to_contain_text('Saved')
        g.reload()
        expect(first.locator('pre')).to_contain_text('12 checks passed')

    def test_discuss(self):
        g = self.page
        g.locator('[data-lesson="course-14"]').click()
        panel = g.locator('.discuss').nth(2)
        panel.locator('summary').click()
        panel.locator('textarea').fill('Why use the realised bit?')
        with g.expect_response('**/api/tutor') as response:
            panel.get_by_role('button',name='Ask Hecate').click()
        self.assertEqual(response.value.status,201)
        def agent(path,body):
            code, data, _ = self.server.call('POST','agent/tutor/'+path,body,token=self.token,origin=False)
            self.assertIn(code,(200,201))
            return data
        job=agent('claim',{})['request']
        self.assertIn('bit',job['snapshot']['block']['prompt'])
        self.assertFalse(job['snapshot'].get('answer'))
        agent('reply',{'id':job['id'],'text':'The probability of that event.\n= x^2'})
        expect(panel.locator('.turn .katex')).to_be_visible(timeout=10000)
        g.reload()
        panel.locator('summary').click()
        expect(panel.locator('.turn')).to_contain_text('The probability')
        expect(g.locator('article')).to_have_count(0)

    def test_curriculum(self):
        g = self.page
        self.assertEqual(sorted(l['id'] for l in self.chapters),[f'course-{i:02}' for i in range(1,19)])
        for chapter in self.chapters:
            with self.subTest(chapter=chapter['id']):
                g.locator('[data-lesson="'+chapter['id']+'"]').click()
                g.set_viewport_size(dict(width=390,height=844))
                expect(g.locator('#editor h1')).to_have_text(chapter['title'])
                self.assertTrue(g.evaluate('document.documentElement.scrollWidth <= 390'))
                self.assertGreaterEqual(g.locator('.discuss').count(),5)
                self.assertEqual(g.locator('.essay .formula').count(),g.locator('.essay .katex').count())
                self.assertEqual(g.locator('.katex-error').all_text_contents(),[])
                self.assertFalse(g.locator('.essay p').filter(has_text='@https://github.com').count())
                g.set_viewport_size(dict(width=1280,height=900))
                g.get_by_text('Start attempt',exact=True).click()
                expect(g.locator('#answer-0')).to_be_visible()
                self.assertGreaterEqual(g.locator('article').count(),3)
                self.assertEqual(g.locator('.katex-error').all_text_contents(),[])
                self.assertEqual(g.get_by_text('Request feedback',exact=True).count(),0)
