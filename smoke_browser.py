"""Local integration smoke: real browser + independent HTTP tutor. Disposable account only."""
import json, tempfile, threading, secrets, urllib.request
from pathlib import Path
from werkzeug.serving import make_server
from playwright.sync_api import sync_playwright
from app import create_app, create_user, issue_token

def main():
 with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
    app=create_app(database=str(Path(tmp)/'demo.sqlite'),secure=False); email='smoke@example.test'; password=secrets.token_urlsafe(24)
    with app.app_context():
        create_user(email,password);token=issue_token(email,['assist'])
    server=make_server('127.0.0.1',0,app,threaded=True);threading.Thread(target=server.serve_forever,daemon=True).start();base=f'http://127.0.0.1:{server.server_port}'
    def agent(path,body):
        req=urllib.request.Request(base+'/api/agent/'+path,data=json.dumps(body).encode(),headers={'Content-Type':'application/json','Authorization':'Bearer '+token});return json.load(urllib.request.urlopen(req,timeout=10))
    browser=pw.chromium.launch(executable_path='/opt/google/chrome/chrome',chromium_sandbox=True,headless=False);g=browser.new_page();g.on('dialog',lambda d:d.accept());g.goto(base);g.fill('#email',email);g.fill('#password',password);g.locator('#form button').click();g.get_by_role('button',name='The Missing Arm').click();g.get_by_text('Start attempt',exact=True).click();b=g.locator('article').first;b.locator('textarea').fill('Selection is not coverage.');hint_block=g.locator('article').nth(2);hint_block.get_by_text('Reveal next hint',exact=False).click();hint_block.get_by_text('Append hint 1 to answer').click();assert b.locator('textarea').input_value().startswith('Selection is not coverage.');g.locator('#answer-1').fill(r'\hat V=1/n');assert g.locator('.katex').count()>0
    code=g.locator('article').nth(2);code.locator('textarea').fill('print(6 * 7)');code.get_by_text('Run Python',exact=True).click();code.locator('pre').get_by_text('42',exact=True).wait_for(timeout=90000);g.get_by_text('Save attempt',exact=True).click();b.locator('summary').click();b.get_by_role('button',name='Request feedback',exact=True).click();g.get_by_text('Feedback requested.',exact=False).wait_for();job=agent('claim',{})['request'];assert 'Selection is not coverage.' in json.dumps(job['snapshot']);agent('requests/'+job['id']+'/proposal',{'text':'What if some prompts have zero support?'});b.locator('summary').click();b.get_by_text('Check proposals').click();b.get_by_text('What if some prompts have zero support?',exact=True).wait_for();g.reload();g.get_by_role('button',name='The Missing Arm').click();assert g.locator('#answer-1').input_value()==r'\hat V=1/n';print('PASS: login, two editors, rendered math, consented hint, actual Python, save/reload and independent tutor roundtrip');browser.close();server.shutdown()
if __name__=='__main__':main()
