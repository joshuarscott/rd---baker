"""Opt-in real Chrome checks for dashboard state, search, and printable output.

RELIEFDESK_BROWSER_TEST=1 python -m unittest discover -s tests -p test_dashboard_browser.py -v
Requires Playwright and an installed Chrome; no model calls are made.
"""

from functools import partial
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch

import main
from web.server import DashboardHandler


@unittest.skipUnless(os.environ.get('RELIEFDESK_BROWSER_TEST') == '1', 'opt-in local Chrome checks')
class DashboardBrowserTests(unittest.TestCase):
    def test_demo_navigation_filters_timeline_and_spanish(self):
        from playwright.sync_api import sync_playwright, expect
        with TemporaryDirectory() as directory:
            server=ThreadingHTTPServer(('127.0.0.1',0),partial(DashboardHandler,data_dir=Path(directory),demo=True))
            worker=Thread(target=server.serve_forever,daemon=True);worker.start()
            try:
                with sync_playwright() as playwright:
                    browser=playwright.chromium.launch(channel='chrome',headless=True)
                    page=browser.new_page(viewport={'width':390,'height':844})
                    page.goto(f'http://127.0.0.1:{server.server_port}')
                    expect(page.locator('.incident')).to_have_count(3)
                    page.locator('#search').fill('#2')
                    expect(page.locator('.incident')).to_have_count(1)
                    page.locator('.incident summary').click()
                    expect(page.locator('.timeline > li')).to_have_count(2)
                    expect(page.locator('.timeline')).to_contain_text('Spanish')
                    page.get_by_role('button',name='Check missing details for message #1',exact=True).click()
                    expect(page.locator('.tool-output')).to_contain_text('30 people')
                    page.locator('#need').select_option('medical')
                    expect(page.locator('.incident')).to_have_count(0)
                    page.locator('#search').fill('')
                    expect(page.locator('.incident')).to_have_count(1)
                    page.locator('#need').select_option('food_water')
                    page.locator('#urgency').select_option('high')
                    expect(page.locator('.incident')).to_have_count(1)
                    page.locator('#report-language').select_option('spanish')
                    expect(page.locator('#report')).to_contain_text('BORRADOR')
                    page.get_by_text('Privacy audit',exact=True).click()
                    expect(page.locator('#privacy-audit')).to_contain_text('Phone numbers')
                    self.assertFalse(page.evaluate('document.documentElement.scrollWidth > innerWidth'))
                    browser.close()
            finally:
                server.shutdown();server.server_close();worker.join(timeout=2)

    def test_rd21_rd22_rd24_search_state_translation_retry_and_printable(self):
        from playwright.sync_api import sync_playwright, expect
        with TemporaryDirectory() as directory:
            path=Path(directory)
            source='DRAFT situation report\n\nPINE MALL\nIncident (1 message: #1)\nNeeds: We need 6 doses of insulin at Pine Mall.\n'
            main.write_file(path/'posts.json',json.dumps([{
                'id':1,'text':'We need 6 doses of insulin at Pine Mall.','area':'Pine Mall',
                'kind':'request','route':'incident','need_type':'medical','urgency':'high',
                'privacy_audit':{'status':'completed','removed_by_type':{}},'duplicate_of':None}]))
            main.write_file(path/'report.txt',source)
            with patch('main.translate_report',return_value='مسودہ\nاصل: report.txt\n\nPINE MALL\nواقعہ (1 پیغام: #1)\nضروریات:\n  - [ترجمہ دستیاب نہیں، انگریزی متن کا جائزہ لیں] We need 6 doses of insulin at Pine Mall.\n'):
                main.save_localized_report(source,'urdu',path)
            handler=partial(DashboardHandler,data_dir=path,demo=False)
            server=ThreadingHTTPServer(('127.0.0.1',0),handler)
            worker=Thread(target=server.serve_forever,daemon=True);worker.start()
            try:
                with sync_playwright() as playwright:
                    browser=playwright.chromium.launch(channel='chrome',headless=True)
                    page=browser.new_page(viewport={'width':390,'height':844})
                    errors=[];page.on('pageerror',lambda error:errors.append(str(error)))
                    page.goto(f'http://127.0.0.1:{server.server_port}')
                    expect(page.locator('.incident')).to_have_count(1)
                    page.locator('.incident summary').click()
                    pending=[]
                    page.route('**/api/check-details',lambda route:pending.append(route))
                    page.get_by_role('button',name='Check missing details for message #1',exact=True).click()
                    expect(page.locator('.incident .tool-status')).to_contain_text('Checking request')
                    page.locator('#search').fill('#1')
                    page.get_by_role('button',name='Refresh',exact=True).click()
                    expect(page.get_by_role('button',name='Check missing details for message #1',exact=True)).to_be_disabled()
                    self.assertEqual(len(pending),1)
                    pending[0].fulfill(json={'text':'KNOWN SIX DOSES; ASK WHEN'})
                    expect(page.locator('.tool-output')).to_contain_text('KNOWN SIX DOSES')
                    page.locator('#search').fill('insulin')
                    expect(page.locator('.incident')).to_have_count(1)
                    expect(page.locator('.tool-output')).to_contain_text('KNOWN SIX DOSES')
                    page.locator('#search').fill('#1')
                    page.get_by_role('button',name='Refresh',exact=True).click()
                    expect(page.locator('.tool-output')).to_contain_text('KNOWN SIX DOSES')
                    page.locator('#report-language').select_option('urdu')
                    expect(page.locator('#translate')).to_have_text('Retry translation')
                    expect(page.locator('#printable-report')).to_be_visible()
                    with patch('main.translate_report',return_value='مسودہ\nاصل: report.txt\n\nPINE MALL\nواقعہ (1 پیغام: #1)\nضروریات:\n  - Pine Mall میں انسولین کی 6 خوراکیں درکار ہیں۔\n'):
                        page.locator('#translate').click()
                        expect(page.locator('#translate')).to_be_hidden()
                    expect(page.locator('#printable-report')).to_be_visible()
                    url=page.locator('#printable-report').get_attribute('href')
                    response=page.request.get(f'http://127.0.0.1:{server.server_port}'+url)
                    self.assertEqual(response.status,200)
                    self.assertIn('dir="rtl"',response.text())
                    self.assertEqual(page.request.get(f'http://127.0.0.1:{server.server_port}/reports/posts.json').status,404)
                    self.assertFalse(page.evaluate('document.documentElement.scrollWidth > innerWidth'))
                    offline=browser.new_context(offline=True)
                    printed=offline.new_page();printed.goto((path/'report.urdu.html').as_uri())
                    self.assertEqual(printed.locator('html').get_attribute('dir'),'rtl')
                    self.assertEqual(printed.locator('.refs').get_attribute('dir'),'ltr')
                    self.assertEqual(errors,[])
                    browser.close()
            finally:
                server.shutdown();server.server_close();worker.join(timeout=2)
