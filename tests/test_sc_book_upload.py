"""sc-book-upload の試験。サーバーと Storage は手元の偽物で置き換える。"""

from __future__ import annotations

import contextlib
import csv
import importlib.util
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'plugins' / 'sc-ops' / 'scripts' / 'sc_book_upload.py'
spec = importlib.util.spec_from_file_location('sc_book_upload', SCRIPT)
assert spec and spec.loader
sbu = importlib.util.module_from_spec(spec)
sys.modules['sc_book_upload'] = sbu
spec.loader.exec_module(sbu)

TOKEN = 'TICKET-SECRET-should-never-be-printed'
CHUNK = 1024


def pdf_bytes(title: str, pages: int, pad: int = 0) -> bytes:
    body = b'%PDF-1.7\n1 0 obj << /Title (' + title.encode() + b') >> endobj\n'
    body += b'2 0 obj << /Type /Pages /Count %d >> endobj\n' % pages
    for i in range(pages):
        body += b'%d 0 obj << /Type /Page /Parent 2 0 R >> endobj\n' % (3 + i)
    return body + b'x' * pad + b'\n%%EOF\n'


class FakeServer:
    """start_book_upload / complete_book_upload の偽物。棚と受付を数える。"""

    def __init__(self) -> None:
        self.shelves: dict[str, dict[str, Any]] = {}  # sha -> {book, state, uploaded}
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.not_run_left: dict[str, int] = {}
        self.quota_at: int | None = None
        self.storage: dict[str, bytes] = {}
        self.bucket: str | None = 'books'
        self.stored: set[str] = set()
        self.duplicates: set[str] = set()

    def call(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        self.calls.append((name, json.loads(json.dumps(args))))
        if name == sbu.TOOL_START:
            rows = []
            for item in args['books']:
                sha = item['sha256']
                if self.not_run_left.get(sha, 0) > 0:
                    self.not_run_left[sha] -= 1
                    rows.append({'sha256': sha, 'status': 'not_run', 'reason': 'busy'})
                    continue
                shelf = self.shelves.get(sha)
                if shelf and shelf['state'] != 'not_uploaded':
                    rows.append({'sha256': sha, 'status': 'received', 'state': shelf['state'], 'book': shelf['book']})
                    continue
                if args['check_only']:
                    row = {'sha256': sha, 'status': 'upload'}
                    if shelf:
                        row.update(state='not_uploaded', book=shelf['book'])
                    rows.append(row)
                    continue
                if sha in self.duplicates:
                    rows.append({'sha256': sha, 'status': 'failed', 'reason': 'duplicate_content',
                                 'detail': 'same pdf', 'existing': {'book': 'g_old', 'title': 'Old'}})
                    continue
                if shelf is None:
                    if self.quota_at is not None and len(self.shelves) >= self.quota_at:
                        rows.append({'sha256': sha, 'status': 'failed', 'reason': 'quota'})
                        continue
                    shelf = {'book': f'g_{len(self.shelves):04d}', 'state': 'not_uploaded'}
                    self.shelves[sha] = shelf
                ticket = {
                    'upload_id': f'u-{shelf["book"]}',
                    'object_name': f'obj/{sha}.pdf',
                    'token': TOKEN,
                    'expires_at': '2099-01-01T00:00:00+00:00',
                    'upload_required': sha not in self.stored,
                }
                if self.bucket:
                    ticket['bucket'] = self.bucket
                rows.append(
                    {'n': len(rows) + 1, 'sha256': sha, 'status': 'upload', 'book': shelf['book'],
                     'title': item['title'], 'state': 'not_uploaded', 'ticket': ticket}
                )
            return {
                'endpoint': 'https://x.storage.supabase.co/storage/v1/upload/resumable',
                'chunk_size': CHUNK,
                'check_only': args['check_only'],
                'books': rows,
            }
        if name == sbu.TOOL_COMPLETE:
            out = []
            for n, it in enumerate(args['items'], 1):
                for sha, shelf in self.shelves.items():
                    if shelf['book'] == it['book']:
                        shelf['state'] = 'moving'
                        out.append({'n': n, 'book': it['book'], 'upload_id': it['upload_id'],
                                    'status': 'received', 'state': 'moving'})
            return {'items': out}
        raise AssertionError(name)


class FakeTus:
    """Storage の TUS の偽物。fail_after_patches で途中で落とせる。"""

    def __init__(self) -> None:
        self.uploads: dict[str, dict[str, Any]] = {}
        self.fail_after_patches: int | None = None
        self.patches = 0
        self.headers_seen: list[dict[str, str]] = []

    def __call__(self, url: str, method: str, headers: dict[str, str], data: bytes | None = None):
        self.headers_seen.append(dict(headers))
        if method == 'POST':
            assert url.endswith('/upload/resumable/sign')
            loc = f'https://x.storage.supabase.co/storage/v1/upload/resumable/id{len(self.uploads)}'
            self.uploads[loc] = {'length': int(headers['Upload-Length']), 'data': b''}
            return 201, {'location': loc}
        up = self.uploads.get(url)
        if up is None:
            return 404, {}
        if method == 'HEAD':
            return 200, {'upload-offset': str(len(up['data']))}
        if method == 'PATCH':
            if self.fail_after_patches is not None and self.patches >= self.fail_after_patches:
                raise sbu.UploadError('network down')
            self.patches += 1
            assert int(headers['Upload-Offset']) == len(up['data'])
            up['data'] += data or b''
            return 204, {'upload-offset': str(len(up['data']))}
        raise AssertionError(method)


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.store = sbu.ResumeStore(self.dir / 'cache' / 'uploads.json')
        self.server = FakeServer()
        self.tus = FakeTus()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def catalog(self, rows: list[dict[str, str]]) -> Path:
        path = self.dir / 'catalog.csv'
        with path.open('w', encoding='utf-8', newline='') as f:
            w = csv.DictWriter(f, fieldnames=list(sbu.COLUMNS))
            w.writeheader()
            for r in rows:
                w.writerow({k: r.get(k, '') for k in sbu.COLUMNS})
        return path

    def book(self, name: str, title: str, *, pages: int = 3, pad: int = 3000, rights: str = 'yuyama 2026-12-02', **extra: str) -> dict[str, str]:
        (self.dir / name).write_bytes(pdf_bytes(title, pages, pad))
        return {'title': title, 'published': '2020-03', 'file': name, 'rights': rights, **extra}

    def runner(self) -> Any:
        return sbu.Runner(self.server.call, sbu.TusUploader(self.store, self.tus), sleep=lambda s: None)

    def load(self, path: Path) -> list[Any]:
        books = sbu.read_catalog(path)
        sbu.prepare(books)
        return books


class CatalogTests(Base):
    def test_rights_missing_too_large_not_pdf_are_not_sent(self) -> None:
        rows = [
            self.book('a.pdf', 'A'),
            self.book('b.pdf', 'B', rights=''),
        ]
        (self.dir / 'c.pdf').write_bytes(b'hello, not a pdf')
        rows.append({'title': 'C', 'published': '2020', 'file': 'c.pdf', 'rights': 'r'})
        big = self.dir / 'd.pdf'
        with big.open('wb') as f:
            f.write(b'%PDF-1.7\n')
            f.truncate(sbu.MAX_BYTES + 1)
        rows.append({'title': 'D', 'published': '2020', 'file': 'd.pdf', 'rights': 'r'})
        rows.append(self.book('e.pdf', 'E', published='2020/03'))
        books = self.load(self.catalog(rows))
        reasons = {b.title: b.reason for b in books}
        self.assertIsNone(reasons['A'])
        self.assertEqual(reasons['B'], 'rights_missing')
        self.assertEqual(reasons['C'], 'not_pdf')
        self.assertEqual(reasons['D'], 'too_large')
        self.assertEqual(reasons['E'], 'published_format')
        self.runner().run(books, limit=20)
        sent = [it['title'] for name, a in self.server.calls if name == sbu.TOOL_START for it in a['books']]
        self.assertEqual(set(sent), {'A'})

    def test_duplicates_in_catalog_and_pdf_details(self) -> None:
        rows = [self.book('a.pdf', 'Alpha', pages=4)]
        (self.dir / 'a2.pdf').write_bytes((self.dir / 'a.pdf').read_bytes())
        rows.append({'title': 'Alpha copy', 'published': '2021', 'file': 'a2.pdf', 'rights': 'r'})
        rows.append(self.book('b.pdf', 'alpha'))
        books = self.load(self.catalog(rows))
        self.assertEqual(books[0].pages, 4)
        self.assertEqual(books[0].pdf_title, 'Alpha')
        self.assertEqual(books[1].reason, 'same_content_as_row_2')
        self.assertEqual(books[2].reason, 'same_title_as_row_2')


class NoGoTests(Base):
    def test_without_go_nothing_reaches_the_server(self) -> None:
        path = self.catalog([self.book('a.pdf', 'A')])
        with mock.patch.object(sbu, 'Session', side_effect=AssertionError('no server')), \
             mock.patch.object(sbu.urllib.request, 'urlopen', side_effect=AssertionError('no network')):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = sbu.main([str(path), '--server', 'https://ops.example'])
        self.assertEqual(code, 0)
        self.assertIn('checked', out.getvalue())

    def test_check_only_creates_nothing(self) -> None:
        books = self.load(self.catalog([self.book('a.pdf', 'A'), self.book('b.pdf', 'B')]))
        self.runner().check(books)
        self.assertEqual(self.server.shelves, {})
        self.assertTrue(all(a['check_only'] for _, a in self.server.calls))


class RunTests(Base):
    def test_three_books_upload_and_complete(self) -> None:
        path = self.catalog([self.book(f'{i}.pdf', f'T{i}') for i in range(3)])
        books = self.load(path)
        self.runner().run(books, limit=3)
        self.assertEqual([b.status for b in books], ['received'] * 3)
        self.assertEqual({b.state for b in books}, {'moving'})
        for b in books:
            data = next(u['data'] for u in self.tus.uploads.values() if u['length'] == b.byte_size and u['data'] == b.path.read_bytes())
            self.assertEqual(data, b.path.read_bytes())
        names = [n for n, _ in self.server.calls]
        self.assertEqual(names, [sbu.TOOL_START, sbu.TOOL_START, sbu.TOOL_COMPLETE])

    def test_rerun_creates_no_more_shelves(self) -> None:
        path = self.catalog([self.book(f'{i}.pdf', f'T{i}') for i in range(3)])
        self.runner().run(self.load(path), limit=20)
        shelves = dict(self.server.shelves)
        uploads = len(self.tus.uploads)
        self.server.calls.clear()
        books = self.load(path)
        self.runner().run(books, limit=20)
        self.assertEqual(self.server.shelves.keys(), shelves.keys())
        self.assertEqual(len(self.tus.uploads), uploads)
        self.assertTrue(all(a['check_only'] for n, a in self.server.calls if n == sbu.TOOL_START))
        self.assertEqual({b.status for b in books}, {'received'})

    def test_interrupted_upload_resumes_from_offset(self) -> None:
        path = self.catalog([self.book('a.pdf', 'A', pad=5000)])
        self.tus.fail_after_patches = 2
        books = self.load(path)
        self.runner().run(books, limit=20)
        self.assertEqual(books[0].status, sbu.STOPPED)
        self.assertTrue(books[0].reason.startswith('upload_error'))
        self.assertEqual(len(self.tus.uploads), 1)
        loc = next(iter(self.tus.uploads))
        self.assertEqual(len(self.tus.uploads[loc]['data']), 2 * CHUNK)
        # 流し直す: 新しく作らず、同じ場所の続きから
        self.tus.fail_after_patches = None
        books = self.load(path)
        self.runner().run(books, limit=20)
        self.assertEqual(len(self.tus.uploads), 1)
        self.assertEqual(self.tus.uploads[loc]['data'], (self.dir / 'a.pdf').read_bytes())
        self.assertEqual(books[0].status, 'received')
        self.assertEqual(len(self.server.shelves), 1)

    def test_limit_counts_in_progress_books(self) -> None:
        rows = [self.book(f'{i}.pdf', f'T{i}') for i in range(6)]
        path = self.catalog(rows)
        self.runner().run(self.load(path), limit=2)
        self.assertEqual(len(self.server.shelves), 2)
        # 2 冊が進行中のまま、もう一度流しても増えない
        books = self.load(path)
        self.runner().run(books, limit=2)
        self.assertEqual(len(self.server.shelves), 2)
        self.assertEqual(sum(1 for b in books if b.status == sbu.HELD), 4)
        # 1 冊が終われば 1 冊だけ足す
        next(iter(self.server.shelves.values()))['state'] = 'done'
        self.runner().run(self.load(path), limit=2)
        self.assertEqual(len(self.server.shelves), 3)
        moving = sum(1 for s in self.server.shelves.values() if s['state'] in sbu.IN_PROGRESS_STATES)
        self.assertLessEqual(moving, 2)

    def test_priority_then_row_order(self) -> None:
        rows = [self.book('a.pdf', 'A', priority='5'), self.book('b.pdf', 'B'), self.book('c.pdf', 'C', priority='1')]
        self.runner().run(self.load(self.catalog(rows)), limit=2)
        started = [it['title'] for n, a in self.server.calls if n == sbu.TOOL_START and not a['check_only'] for it in a['books']]
        self.assertEqual(started, ['C', 'A'])

    def test_not_run_three_times_stops_that_book(self) -> None:
        books = self.load(self.catalog([self.book('a.pdf', 'A'), self.book('b.pdf', 'B')]))
        self.server.not_run_left[books[0].sha256] = 99
        self.runner().run(books, limit=20)
        self.assertEqual(books[0].status, sbu.STOPPED)
        self.assertEqual(books[0].reason, 'not_run:busy')
        self.assertEqual(books[1].status, 'received')

    def test_quota_stops_everything(self) -> None:
        path = self.catalog([self.book(f'{i}.pdf', f'T{i}') for i in range(3)])
        self.server.quota_at = 1
        with mock.patch.object(sbu, 'Session'), mock.patch.object(sbu, 'Mcp') as m, \
             mock.patch.object(sbu, 'TusUploader', return_value=sbu.TusUploader(self.store, self.tus)):
            m.return_value.call.side_effect = self.server.call
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = sbu.main([str(path), '--go', '--server', 'https://ops.example'])
        self.assertEqual(code, sbu.EXIT_ABORTED)
        self.assertIn('quota', out.getvalue())

    def test_ticket_never_leaves_memory(self) -> None:
        path = self.catalog([self.book('a.pdf', 'A', pad=5000)])
        self.tus.fail_after_patches = 1
        with mock.patch.object(sbu, 'Session'), mock.patch.object(sbu, 'Mcp') as m, \
             mock.patch.object(sbu, 'TusUploader', return_value=sbu.TusUploader(self.store, self.tus)):
            m.return_value.call.side_effect = self.server.call
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                sbu.main([str(path), '--go', '--json', '--server', 'https://ops.example'])
        self.assertNotIn(TOKEN, out.getvalue())
        self.assertNotIn(TOKEN, err.getvalue())
        self.assertTrue(self.store.path.exists())
        self.assertNotIn(TOKEN, self.store.path.read_text())
        self.assertEqual(self.store.path.stat().st_mode & 0o777, 0o600)
        # 券は Storage への要求の x-signature にだけ載る
        self.assertTrue(all(h.get('x-signature') == TOKEN for h in self.tus.headers_seen))


class ShapeTests(Base):
    def test_missing_bucket_stops_the_book_without_uploading(self) -> None:
        self.server.bucket = None
        books = self.load(self.catalog([self.book('a.pdf', 'A')]))
        self.runner().run(books, limit=20)
        self.assertEqual(books[0].status, sbu.STOPPED)
        self.assertEqual(books[0].reason, 'ticket_incomplete:bucket')
        self.assertEqual(self.tus.uploads, {})

    def test_upload_not_required_goes_straight_to_complete(self) -> None:
        books = self.load(self.catalog([self.book('a.pdf', 'A')]))
        self.server.stored.add(books[0].sha256)
        self.runner().run(books, limit=20)
        self.assertEqual(self.tus.uploads, {})
        self.assertEqual((books[0].status, books[0].state), ('received', 'moving'))

    def test_duplicate_content_counts_as_already_in_library(self) -> None:
        books = self.load(self.catalog([self.book('a.pdf', 'A')]))
        self.server.duplicates.add(books[0].sha256)
        self.runner().run(books, limit=20)
        self.assertEqual((books[0].status, books[0].reason, books[0].book), ('failed', 'duplicate_content', 'g_old'))
        self.assertEqual(sbu.summary(books)['counts'], {'already_in_library': 1})
        self.assertEqual(sbu.exit_code(books, None), sbu.EXIT_OK)


class ProtocolTests(unittest.TestCase):
    def test_tool_error_text(self) -> None:
        with self.assertRaises(sbu.Abort) as e:
            sbu.tool_payload('t', {'isError': True, 'content': [{'type': 'text', 'text': 'not_permitted: この操作は許可された運営者だけが使えます。'}]})
        self.assertEqual(e.exception.reason, 'login')
        with self.assertRaises(sbu.Abort) as e:
            sbu.tool_payload('t', {'isError': True, 'content': [{'type': 'text', 'text': 'invalid_item: books は 1〜8 冊の列です。'}]})
        self.assertEqual((e.exception.reason, 'invalid_item' in e.exception.detail), ('unavailable', True))

    def test_tool_payload_reads_structured_and_text(self) -> None:
        self.assertEqual(sbu.tool_payload('t', {'structuredContent': {'a': 1}}), {'a': 1})
        self.assertEqual(sbu.tool_payload('t', {'structuredContent': {'result': {'a': 1}}}), {'a': 1})
        self.assertEqual(sbu.tool_payload('t', {'content': [{'type': 'text', 'text': '{"a": 2}'}]}), {'a': 2})
        with self.assertRaises(sbu.Abort) as e:
            sbu.tool_payload('t', {'structuredContent': {'error': 'mfa_required'}})
        self.assertEqual(e.exception.reason, 'login')

    def test_sse_last_response(self) -> None:
        body = b'event: message\ndata: {"jsonrpc":"2.0","method":"notify"}\n\nevent: message\ndata: {"jsonrpc":"2.0","id":3,"result":{}}\n\n'
        self.assertEqual(sbu._parse_sse(body)['id'], 3)

    def test_signed_endpoint(self) -> None:
        self.assertEqual(
            sbu.signed_create_endpoint('https://p.storage.supabase.co/storage/v1/upload/resumable'),
            'https://p.storage.supabase.co/storage/v1/upload/resumable/sign',
        )


if __name__ == '__main__':
    unittest.main()


class LoginAndMcpTests(unittest.TestCase):
    """手元の偽の入口(OAuth・MCP)で、ログイン → initialize → 道具を呼ぶ → refresh を通す。"""

    def setUp(self) -> None:
        import http.server
        import threading
        import urllib.parse as up

        state: dict[str, Any] = {'codes': {}, 'access': set(), 'refresh_calls': 0, 'tool_calls': []}
        self.state = state

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a: Any) -> None:
                return

            def _json(self, code: int, body: Any, headers: dict[str, str] | None = None) -> None:
                raw = json.dumps(body).encode()
                self.send_response(code)
                self.send_header('Content-Type', 'application/json')
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.send_header('Content-Length', str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:  # noqa: N802
                base = f'http://127.0.0.1:{self.server.server_address[1]}'
                u = up.urlsplit(self.path)
                if u.path == '/.well-known/oauth-authorization-server':
                    return self._json(200, {
                        'authorization_endpoint': base + '/oauth/authorize',
                        'token_endpoint': base + '/oauth/token',
                        'registration_endpoint': base + '/oauth/register',
                    })
                if u.path == '/oauth/authorize':
                    q = dict(up.parse_qsl(u.query))
                    assert q['code_challenge_method'] == 'S256'
                    assert q['redirect_uri'] in state['redirects']
                    code = 'code-1'
                    state['codes'][code] = q['code_challenge']
                    self.send_response(302)
                    self.send_header('Location', q['redirect_uri'] + '?' + up.urlencode({'code': code, 'state': q['state']}))
                    self.end_headers()
                    return
                self.send_response(404)
                self.end_headers()

            def do_POST(self) -> None:  # noqa: N802
                n = int(self.headers.get('Content-Length') or 0)
                raw = self.rfile.read(n)
                if self.path == '/oauth/register':
                    body = json.loads(raw)
                    assert body['token_endpoint_auth_method'] == 'none'
                    state['redirects'] = body['redirect_uris']
                    return self._json(201, {'client_id': 'c-1', 'redirect_uris': body['redirect_uris']})
                if self.path == '/oauth/token':
                    import base64 as b64
                    import hashlib as hl
                    form = dict(up.parse_qsl(raw.decode()))
                    if form['grant_type'] == 'authorization_code':
                        ch = state['codes'].pop(form['code'])
                        calc = b64.urlsafe_b64encode(hl.sha256(form['code_verifier'].encode()).digest()).rstrip(b'=').decode()
                        assert ch == calc
                        state['access'].add('acc-1')
                        return self._json(200, {'access_token': 'acc-1', 'refresh_token': 'ref-1', 'expires_in': 3600})
                    assert form['refresh_token'] == 'ref-1'
                    state['refresh_calls'] += 1
                    state['access'].add('acc-2')
                    return self._json(200, {'access_token': 'acc-2', 'expires_in': 3600})
                if self.path == '/mcp':
                    tok = (self.headers.get('Authorization') or '').removeprefix('Bearer ')
                    if tok not in state['access']:
                        return self._json(401, {'error': 'invalid_token'})
                    msg = json.loads(raw)
                    if 'id' not in msg:
                        self.send_response(202)
                        self.end_headers()
                        return
                    if msg['method'] == 'initialize':
                        return self._json(200, {'jsonrpc': '2.0', 'id': msg['id'], 'result': {}}, {'Mcp-Session-Id': 's-1'})
                    assert self.headers.get('Mcp-Session-Id') == 's-1'
                    state['tool_calls'].append(msg['params'])
                    # 一度だけ「切れた」と答え、refresh させる
                    if len(state['tool_calls']) == 1:
                        state['access'].discard('acc-1')
                        return self._json(401, {'error': 'invalid_token'})
                    return self._json(200, {'jsonrpc': '2.0', 'id': msg['id'], 'result': {
                        'content': [{'type': 'text', 'text': '{"books": []}'}],
                        'structuredContent': {'books': []}, 'isError': False}})
                self.send_response(404)
                self.end_headers()

        self.httpd = http.server.ThreadingHTTPServer(('127.0.0.1', 0), H)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.origin = f'http://127.0.0.1:{self.httpd.server_address[1]}'

    def tearDown(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()

    def test_login_call_refresh(self) -> None:
        import threading
        import urllib.request as ur

        def browser(url: str) -> None:
            threading.Thread(target=lambda: ur.urlopen(url, timeout=10).read(), daemon=True).start()

        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            s = sbu.Session(self.origin, open_browser=browser)
            s.login(timeout=10)
            m = sbu.Mcp(s)
            m.initialize()
            out = m.call(sbu.TOOL_START, {'books': [], 'check_only': True})
        self.assertEqual(out, {'books': []})
        self.assertEqual(self.state['refresh_calls'], 1)
        self.assertEqual(len(self.state['tool_calls']), 2)
        for secret in ('acc-1', 'acc-2', 'ref-1', 'code-1'):
            self.assertNotIn(secret, err.getvalue())
