#!/usr/bin/env python3
from http.server import BaseHTTPRequestHandler, HTTPServer
import os, time, urllib.parse, json

DIR = '/workspace/cruise_monitor/raw'
os.makedirs(DIR, exist_ok=True)
STATUS = '/workspace/cruise_monitor/raw/_last_save.json'

class H(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        open('/workspace/cruise_monitor/raw/_saver.log','a').write(time.strftime('%H:%M:%S ')+ (fmt%args) + '\n')
    def _ok(self, body, typ='text/plain; charset=utf-8', code=200):
        data = body if isinstance(body, bytes) else body.encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type', typ)
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Access-Control-Allow-Origin', '*')
        self.end_headers()
        self.wfile.write(data)
    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header('Access-Control-Allow-Origin', '*')
        self.send_header('Access-Control-Allow-Methods', 'GET,POST,OPTIONS')
        self.send_header('Access-Control-Allow-Headers', 'Content-Type, X-Name')
        self.end_headers()
    def do_GET(self):
        path = self.path.split('?',1)[0]
        if path == '/form':
            html = '''<!doctype html><meta charset="utf-8"><title>saver</title>
<form method="POST" action="/save" accept-charset="utf-8">
<input name="name" id="name" value="capture.txt">
<textarea name="data" id="data" rows="10" cols="80"></textarea>
<button type="submit" id="go">save</button>
</form>'''
            return self._ok(html, 'text/html; charset=utf-8')
        if path == '/last':
            if os.path.exists(STATUS):
                return self._ok(open(STATUS,encoding='utf-8').read(), 'application/json')
            return self._ok('{}', 'application/json')
        if path == '/health':
            return self._ok('ok')
        self._ok('not found', code=404)
    def do_POST(self):
        n = int(self.headers.get('Content-Length') or 0)
        raw = self.rfile.read(n)
        ctype = (self.headers.get('Content-Type') or '')
        name = self.headers.get('X-Name') or ''
        data = raw
        if 'application/x-www-form-urlencoded' in ctype:
            qs = urllib.parse.parse_qs(raw.decode('utf-8', 'replace'), keep_blank_values=True)
            name = (qs.get('name') or [name])[0]
            data = (qs.get('data') or [''])[0].encode('utf-8')
        name = os.path.basename(name) or ('capture_%d.txt' % int(time.time()))
        if not name.endswith('.txt') and not name.endswith('.json'):
            name += '.txt'
        path = os.path.join(DIR, name)
        open(path,'wb').write(data)
        meta = {'name': name, 'path': path, 'bytes': len(data), 'ts': time.time()}
        open(STATUS,'w').write(json.dumps(meta))
        self._ok(json.dumps(meta), 'application/json')

HTTPServer(('127.0.0.1', 8765), H).serve_forever()
