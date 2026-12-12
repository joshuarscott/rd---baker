"""Verify default CLI/web storage in a disposable clean Git checkout."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

import httpx
from llm.storage import writer_lock

ROOT=Path(__file__).resolve().parents[1]


@unittest.skipUnless(os.environ.get('RELIEFDESK_HTTP_TEST') == '1', 'opt-in loopback default-storage check')
class RuntimeDefaultsTests(unittest.TestCase):
    def test_rd04_both_entrypoints_keep_runtime_out_of_git(self):
        with TemporaryDirectory() as directory:
            checkout=Path(directory)
            for folder in ('llm','web'):
                shutil.copytree(ROOT/folder,checkout/folder,ignore=shutil.ignore_patterns('__pycache__'))
            for name in ('main.py','.gitignore'):
                shutil.copyfile(ROOT/name,checkout/name)
            def git(*args):
                return subprocess.check_output(['git',*args],cwd=checkout,text=True)
            git('init','-q');git('add','-A')
            before=git('diff','--cached','--name-only')
            patches="""
from unittest.mock import patch
from contextlib import ExitStack
import main
stack=ExitStack()
stack.enter_context(patch('main.process_post',side_effect=lambda text:{'english':text,'language':'English'}))
stack.enter_context(patch('main.redact',side_effect=lambda text,**kwargs:{'redacted_text':text,'removed_by_type':{}}))
stack.enter_context(patch('main.triage_post',return_value={'route':'unusual'}))
"""
            cli=patches+"""
stack.enter_context(patch('builtins.input',side_effect=['SAFE DEFAULT CLI','quit']))
main.main([])
stack.close()
"""
            result=subprocess.run([sys.executable,'-c',cli],cwd=checkout,capture_output=True,text=True,timeout=10)
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertIn('Logged #1',result.stdout)
            web=patches+"""
import sys
from web.server import main as web_main
sys.argv=['server.py','--port','0']
web_main()
"""
            server=subprocess.Popen([sys.executable,'-u','-c',web],cwd=checkout,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
            try:
                address=server.stdout.readline().strip().removeprefix('ReliefDesk dashboard: ')
                self.assertTrue(address.startswith('http://127.0.0.1:'),address)
                with writer_lock(checkout/'data'):
                    busy=httpx.post(address+'/api/intake',json={'message':'RETRY AFTER BUSY'},timeout=10)
                    self.assertEqual(busy.status_code,409,busy.text)
                    self.assertIn('data directory',busy.json()['error'])
                response=httpx.post(address+'/api/intake',json={'message':'SAFE DEFAULT WEB'},timeout=10)
                self.assertEqual(response.status_code,200,response.text)
                self.assertEqual(response.json()['id'],2)
            finally:
                server.terminate();server.communicate(timeout=5)
            runtime=checkout/'data'
            self.assertEqual([p['id'] for p in json.loads((runtime/'posts.json').read_text())],[1,2])
            self.assertTrue((runtime/'report.txt').is_file())
            self.assertTrue((runtime/'side_note.txt').is_file())
            (runtime/'.reliefdesk-tmp-interrupted').write_text('PRIVATE RECOVERY')
            git('add','-A')
            self.assertEqual(git('diff','--cached','--name-only'),before)
            self.assertEqual(git('ls-files','data/report.txt'),'')
            self.assertEqual(git('ls-files','data/posts.json'),'')
