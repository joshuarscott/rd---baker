"""Opt-in loopback reproduction of a stalled model and dashboard lock recovery."""

from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import time
import unittest
from unittest.mock import patch

import httpx
import ollama

import main
from web.server import DashboardHandler


@unittest.skipUnless(os.environ.get('RELIEFDESK_HTTP_TEST') == '1', 'opt-in loopback HTTP check')
class StalledModelTests(unittest.TestCase):
    def test_rd23_stall_is_bounded_and_next_action_can_proceed(self):
        class StalledHandler(BaseHTTPRequestHandler):
            def do_POST(self):
                time.sleep(.5)
                self.send_response(200)
                self.end_headers()
            def log_message(self,*args): pass
        with TemporaryDirectory() as directory:
            path=Path(directory)
            stub=ThreadingHTTPServer(('127.0.0.1',0),StalledHandler)
            dashboard=ThreadingHTTPServer(('127.0.0.1',0),partial(DashboardHandler,data_dir=path,demo=False))
            workers=[Thread(target=server.serve_forever,daemon=True) for server in (stub,dashboard)]
            for worker in workers:worker.start()
            original=ollama.Client
            def client(**kwargs):return original(host=f'http://127.0.0.1:{stub.server_port}',**kwargs)
            try:
                with patch('llm.model.CALL_TIMEOUT_SECONDS',.1),patch('llm.model.ollama.Client',side_effect=client):
                    started=time.monotonic()
                    response=httpx.post(f'http://127.0.0.1:{dashboard.server_port}/api/intake',json={'message':'PRIVATE REQUEST'},timeout=3)
                    self.assertEqual(response.status_code,200,response.text)
                    self.assertLess(time.monotonic()-started,2)
                    self.assertEqual(response.json()['route'],'processing_error')
                    saved=main.read_posts(path)[0]
                    self.assertEqual(saved['_private_original'],'PRIVATE REQUEST')
                    following=httpx.post(f'http://127.0.0.1:{dashboard.server_port}/api/check-details',json={'message_id':1},timeout=2)
                    self.assertEqual(following.status_code,400)
                    data=httpx.get(f'http://127.0.0.1:{dashboard.server_port}/api/dashboard').text
                    self.assertNotIn('PRIVATE REQUEST',data)
            finally:
                for server in (stub,dashboard):server.shutdown();server.server_close()
                for worker in workers:worker.join(timeout=2)
