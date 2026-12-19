#!/usr/bin/env python3
"""sc-book-upload — 目録の表から、中央図書館へ本をまとめて入れる手元の命令。

運営者本人がブラウザでログインし(2 段階認証)、運営 MCP の道具
``start_book_upload`` / ``complete_book_upload`` を呼んで、PDF を券で Storage に直接上げる。
PDF の中身は MCP を通らない。券・アクセスの券・refresh は、この命令のメモリの中だけを通り、
画面・ファイル・ログには出さない。

使い方::

    sc-book-upload 目録.csv                       # 確かめるだけ(サーバーには何も聞かない)
    sc-book-upload 目録.csv --check-server        # サーバーの今の状態も並べる(何も作らない)
    sc-book-upload 目録.csv --go --limit 3        # 流す(この目録で同時に進行中は 3 冊まで)
    sc-book-upload tags 目録.csv --company-tags タグ.json  # 本の棚に付けるタグの案の材料を出す(書かない)

接続先は ``--server`` か環境変数 ``SC_OPS_MCP_URL``(運営 MCP の入口の origin)。
標準ライブラリだけで動く(Python 3.10 以上)。ブラウザのある機械で動かす。

終了コード: 0 = すべて済んだか待ち、1 = 入らなかった本がある、2 = 途中で全体を止めた、
64 = 使い方・目録の誤り。
"""

from __future__ import annotations

import argparse
import base64
import csv
import hashlib
import http.server
import json
import os
import re
import secrets
import socket
import sys
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Callable

VERSION = '0.2.0'

# ---------------------------------------------------------------------------
# 決まり(サーバーの書誌の決まりと揃える)
# ---------------------------------------------------------------------------

MAX_BYTES = 100 * 1024 * 1024
BATCH = 8
DEFAULT_LIMIT = 20
NOT_RUN_MAX = 3
NOT_RUN_WAIT_SECONDS = 15.0
TITLE_MAX = 200
TEXT_MAX = 100
AUTHORS_MAX = 10
PRIORITY_MAX = 9999
_PUBLISHED_RE = re.compile(r'^([0-9]{4})(?:-([0-9]{2})(?:-([0-9]{2}))?)?$')
_ISBN_RE = re.compile(r'^(?:[0-9]{9}[0-9X]|[0-9]{13})$')
_AUTHOR_SPLIT_RE = re.compile(r'[、,，;；]')
_TAG_SPLIT_RE = re.compile(r'[;；]')
#: 管理 MCP の shelf.tags の決まり(1 棚 10 個まで・1 つ 80 文字まで・案 1 つに 30 件まで)。
TAGS_PER_SHELF = 10
TAG_CHARS = 80
PROPOSAL_ITEMS = 30
#: list_book_ingests の books に渡せる本の数。
LIST_BOOKS_MAX = 50

COLUMNS = ('title', 'published', 'authors', 'publisher', 'isbn', 'file', 'priority', 'rights', 'tags')
REQUIRED_COLUMNS = ('title', 'published', 'file', 'rights')

#: 道具の返りの 4 つの語。
UPLOAD, RECEIVED, FAILED, NOT_RUN = 'upload', 'received', 'failed', 'not_run'
#: 本の状態の 6 つの語。進行中として数えるのは waiting と moving。
IN_PROGRESS_STATES = frozenset({'waiting', 'moving'})
#: この命令だけが付ける状態(サーバーの語と混ぜない)。
SKIPPED = 'skipped'  # 目録の段で流さない
HELD = 'held'  # 今回は --limit の外(次に流す)
STOPPED = 'stopped'  # この本だけ止めた
CHECKED = 'checked'  # 確かめだけ

TOOL_START = 'start_book_upload'
TOOL_COMPLETE = 'complete_book_upload'
TOOL_LIST = 'list_book_ingests'

EXIT_OK, EXIT_SOME_FAILED, EXIT_ABORTED, EXIT_USAGE = 0, 1, 2, 64

SERVER_ENV = 'SC_OPS_MCP_URL'
CLIENT_NAME = f'sc-book-upload {VERSION}'
TUS_VERSION = '1.0.0'
HTTP_TIMEOUT = 60
TUS_RETRY_DELAYS = (0.0, 1.0, 3.0, 8.0)


class Abort(Exception):
    """全体を止める(quota・ログイン・接続)。"""

    def __init__(self, reason: str, detail: str) -> None:
        super().__init__(detail)
        self.reason = reason
        self.detail = detail


def log(msg: str) -> None:
    """進みを標準エラーへ。**券・トークン・コードを渡さないこと。**"""
    print(msg, file=sys.stderr, flush=True)


# ---------------------------------------------------------------------------
# 目録
# ---------------------------------------------------------------------------


@dataclass
class Book:
    row: int
    title: str
    published: str
    authors: list[str]
    publisher: str
    isbn: str
    file: str
    path: Path
    priority: int | None
    rights: str
    problems: list[str] = field(default_factory=list)
    #: 目録の tags(書いた順、重なりは除く)。流す道(--go)では使わない(start_book_upload に渡さない)。
    tags: list[str] = field(default_factory=list)
    tag_problems: list[str] = field(default_factory=list)
    byte_size: int | None = None
    sha256: str | None = None
    pages: int | None = None
    pdf_title: str | None = None
    # サーバーの返り
    status: str = CHECKED
    reason: str | None = None
    state: str | None = None
    book: str | None = None
    note: str | None = None

    def item(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            'title': self.title,
            'published': self.published,
            'filename': self.path.name,
            'byte_size': self.byte_size,
            'sha256': self.sha256,
        }
        if self.authors:
            out['authors'] = self.authors
        if self.publisher:
            out['publisher'] = self.publisher
        if self.isbn:
            out['isbn'] = self.isbn
        if self.priority is not None:
            out['priority'] = self.priority
        return out


def _text(value: str | None) -> str:
    return ' '.join((value or '').split())


def _has_control(text: str) -> bool:
    return any(ord(c) < 0x20 or ord(c) == 0x7F for c in text)


def check_bibliography(b: Book) -> None:
    """書誌の形をサーバーと同じ決まりで確かめる(誤りは problems に足す)。"""
    for name, value in (('title', b.title), ('publisher', b.publisher), ('file', b.file)):
        if _has_control(value):
            b.problems.append(f'{name}_control_char')
    if not b.title:
        b.problems.append('title_missing')
    elif len(b.title) > TITLE_MAX:
        b.problems.append('title_too_long')
    m = _PUBLISHED_RE.fullmatch(b.published)
    if m is None:
        b.problems.append('published_format')
    else:
        try:
            date(int(m[1]), int(m[2] or 1), int(m[3] or 1))
            if not 1000 <= int(m[1]) <= datetime.now().year + 1:
                b.problems.append('published_year')
        except ValueError:
            b.problems.append('published_not_a_date')
    if len(b.authors) > AUTHORS_MAX or any(len(a) > TEXT_MAX for a in b.authors):
        b.problems.append('authors_too_long')
    if len(b.publisher) > TEXT_MAX:
        b.problems.append('publisher_too_long')
    if b.isbn and not _ISBN_RE.fullmatch(b.isbn):
        b.problems.append('isbn_format')
    if not b.rights:
        b.problems.append('rights_missing')


def norm_label(value: str) -> str:
    """タグの名前の比べ方(管理 MCP と同じ: NFKC・前後の空白を除く・小文字)。"""
    return unicodedata.normalize('NFKC', value).strip(' ').lower()


def parse_tags(raw: str | None) -> tuple[list[str], list[str]]:
    """目録の tags の欄(「;」区切り、タグの名前だけ)。同じ名前は 1 つにする。"""
    out: list[str] = []
    seen: set[str] = set()
    problems: list[str] = []
    for part in _TAG_SPLIT_RE.split(raw or ''):
        label = part.strip()  # 中の空白は詰めない(管理 MCP は前後だけを除いて比べる)
        if not label:
            continue
        if _has_control(label) or len(label) > TAG_CHARS:
            problems.append('tag_format')
            continue
        key = norm_label(label)
        if key not in seen:
            seen.add(key)
            out.append(label)
    if len(out) > TAGS_PER_SHELF:
        problems.append('tags_too_many')
    return out, problems


def read_catalog(path: Path) -> list[Book]:
    try:
        with path.open(encoding='utf-8-sig', newline='') as f:
            reader = csv.DictReader(f)
            header = [h.strip().lower() for h in (reader.fieldnames or [])]
            missing = [c for c in REQUIRED_COLUMNS if c not in header]
            if missing:
                raise ValueError(f'目録に欄がありません: {", ".join(missing)}')
            rows = list(reader)
    except (OSError, UnicodeDecodeError, csv.Error) as e:
        raise ValueError(f'目録を読めません: {e}') from None
    books: list[Book] = []
    for i, raw in enumerate(rows, start=2):  # 1 行目は見出し
        r = {str(k).strip().lower(): (v or '') for k, v in raw.items() if k is not None}
        if not any(str(v).strip() for v in r.values()):
            continue
        authors = [a for a in (_text(p) for p in _AUTHOR_SPLIT_RE.split(r.get('authors', ''))) if a]
        isbn = _text(r.get('isbn')).replace('-', '').replace(' ', '').upper()
        file = r.get('file', '').strip()
        p = Path(file).expanduser()
        if not p.is_absolute():
            p = (path.parent / p).resolve()
        tags, tag_problems = parse_tags(r.get('tags', ''))
        prio_raw = _text(r.get('priority'))
        priority: int | None = None
        problems: list[str] = []
        if prio_raw:
            if prio_raw.isdigit() and 0 <= int(prio_raw) <= PRIORITY_MAX:
                priority = int(prio_raw)
            else:
                problems.append('priority_format')
        b = Book(
            row=i,
            title=_text(r.get('title')),
            published=_text(r.get('published')),
            authors=authors,
            publisher=_text(r.get('publisher')),
            isbn=isbn,
            file=file,
            path=p,
            priority=priority,
            rights=_text(r.get('rights')),
            problems=problems,
            tags=tags,
            tag_problems=tag_problems,
        )
        check_bibliography(b)
        books.append(b)
    return books


# ---------------------------------------------------------------------------
# PDF を読む(頁数と PDF に書かれた題は「読めたら」。読めなければ空)
# ---------------------------------------------------------------------------

_PAGE_RE = re.compile(rb'/Type\s*/Page(?![a-zA-Z])')
_TITLE_RE = re.compile(rb'/Title\s*(\((?:\\.|[^\\)])*\)|<[0-9A-Fa-f\s]*>)')


def _pdf_string(token: bytes) -> str | None:
    if token.startswith(b'<'):
        try:
            raw = bytes.fromhex(re.sub(rb'\s', b'', token[1:-1]).decode('ascii'))
        except ValueError:
            return None
    else:
        body = token[1:-1]
        out = bytearray()
        i = 0
        escapes = {b'n': b'\n', b'r': b'\r', b't': b'\t', b'b': b'\b', b'f': b'\f'}
        while i < len(body):
            c = body[i : i + 1]
            if c == b'\\' and i + 1 < len(body):
                n = body[i + 1 : i + 2]
                if n in escapes:
                    out += escapes[n]
                    i += 2
                    continue
                m = re.match(rb'[0-7]{1,3}', body[i + 1 : i + 4])
                if m:
                    out.append(int(m.group(0), 8) & 0xFF)
                    i += 1 + len(m.group(0))
                    continue
                out += n
                i += 2
                continue
            out += c
            i += 1
        raw = bytes(out)
    if raw.startswith(b'\xfe\xff'):
        text = raw[2:].decode('utf-16-be', errors='replace')
    elif raw.startswith(b'\xef\xbb\xbf'):
        text = raw[3:].decode('utf-8', errors='replace')
    else:
        text = raw.decode('latin-1')
    text = ' '.join(''.join(ch for ch in text if ch.isprintable()).split())
    return text[:TITLE_MAX] or None


def inspect_file(b: Book) -> None:
    """大きさ・sha256・PDF かどうか・頁数・PDF に書かれた題。"""
    if not b.path.is_file():
        b.problems.append('file_missing')
        return
    b.byte_size = b.path.stat().st_size
    if b.byte_size > MAX_BYTES:
        b.problems.append('too_large')
    if b.path.suffix.lower() != '.pdf':
        b.problems.append('not_pdf')
    digest = hashlib.sha256()
    pages = 0
    title: str | None = None
    head = b''
    tail = b''
    with b.path.open('rb') as f:
        first = True
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            if first:
                head = chunk[:1024]
                first = False
            digest.update(chunk)
            window = tail + chunk
            pages += len(_PAGE_RE.findall(window)) - len(_PAGE_RE.findall(tail))
            if title is None:
                m = _TITLE_RE.search(window)
                if m:
                    title = _pdf_string(m.group(1))
            tail = chunk[-512:]
    b.sha256 = digest.hexdigest()
    if not head.lstrip()[:5] == b'%PDF-':
        if 'not_pdf' not in b.problems:
            b.problems.append('not_pdf')
        return
    b.pages = pages or None  # 0 は「読めなかった」(中身が圧縮された一覧にある PDF)
    b.pdf_title = title


def mark_catalog_duplicates(books: list[Book]) -> None:
    """目録の中の重なり(書名・中身)。2 つ目以降を流さない。"""
    seen_sha: dict[str, int] = {}
    seen_title: dict[str, int] = {}
    for b in books:
        if b.sha256:
            if b.sha256 in seen_sha:
                b.problems.append(f'same_content_as_row_{seen_sha[b.sha256]}')
            else:
                seen_sha[b.sha256] = b.row
        key = b.title.casefold()
        if key:
            if key in seen_title:
                b.problems.append(f'same_title_as_row_{seen_title[key]}')
            else:
                seen_title[key] = b.row


def prepare(books: list[Book]) -> None:
    for b in books:
        inspect_file(b)
    mark_catalog_duplicates(books)
    for b in books:
        if b.problems:
            b.status = SKIPPED
            b.reason = b.problems[0]


# ---------------------------------------------------------------------------
# 運営者のログイン(OAuth 2.1 の公開 client・PKCE S256・loopback)
# ---------------------------------------------------------------------------


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b'=').decode('ascii')


def _http_json(
    url: str,
    *,
    data: bytes | None = None,
    headers: dict[str, str] | None = None,
    method: str | None = None,
    timeout: float = HTTP_TIMEOUT,
) -> tuple[int, dict[str, str], Any]:
    req = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read()
            status = resp.status
            hdrs = {k.lower(): v for k, v in resp.headers.items()}
    except urllib.error.HTTPError as e:
        body = e.read()
        status = e.code
        hdrs = {k.lower(): v for k, v in (e.headers or {}).items()}
    ctype = hdrs.get('content-type', '')
    if 'text/event-stream' in ctype:
        return status, hdrs, _parse_sse(body)
    try:
        return status, hdrs, json.loads(body.decode('utf-8')) if body else None
    except (ValueError, UnicodeDecodeError):
        return status, hdrs, None


def _parse_sse(body: bytes) -> Any:
    """SSE の最後の JSON-RPC の応答(id のあるもの)を返す。"""
    last: Any = None
    for block in body.decode('utf-8', errors='replace').split('\n\n'):
        data = '\n'.join(
            line[5:].lstrip() for line in block.splitlines() if line.startswith('data:')
        )
        if not data:
            continue
        try:
            msg = json.loads(data)
        except ValueError:
            continue
        if isinstance(msg, dict) and 'id' in msg:
            last = msg
    return last


class _CallbackHandler(http.server.BaseHTTPRequestHandler):
    result: dict[str, str] = {}

    def do_GET(self) -> None:  # noqa: N802
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
        if urllib.parse.urlsplit(self.path).path != '/callback':
            self.send_response(404)
            self.end_headers()
            return
        type(self).result = {k: v[0] for k, v in q.items() if v}
        self.send_response(200)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(
            'ログインできました。このタブを閉じて、端末に戻ってください。'.encode('utf-8')
        )

    def log_message(self, *args: Any) -> None:  # コードを含む URL をログに出さない
        return


class Session:
    """ログインの結果をメモリにだけ持つ。ディスクに書かない。"""

    def __init__(self, origin: str, *, open_browser: Callable[[str], Any] = webbrowser.open):
        self.origin = origin.rstrip('/')
        self._open_browser = open_browser
        self._access: str | None = None
        self._refresh: str | None = None
        self._expires_at = 0.0
        self._client_id: str | None = None
        self._meta: dict[str, Any] = {}

    def _metadata(self) -> dict[str, Any]:
        if not self._meta:
            status, _, body = _http_json(f'{self.origin}/.well-known/oauth-authorization-server')
            if status != 200 or not isinstance(body, dict) or 'token_endpoint' not in body:
                raise Abort('login', f'運営 MCP の入口を確かめられません(HTTP {status})。')
            self._meta = body
        return self._meta

    def login(self, timeout: float = 300.0) -> None:
        meta = self._metadata()
        server = http.server.HTTPServer(('127.0.0.1', 0), _CallbackHandler)
        port = server.server_address[1]
        redirect_uri = f'http://127.0.0.1:{port}/callback'
        status, _, reg = _http_json(
            meta['registration_endpoint'],
            data=json.dumps(
                {
                    'client_name': CLIENT_NAME,
                    'redirect_uris': [redirect_uri],
                    'grant_types': ['authorization_code', 'refresh_token'],
                    'response_types': ['code'],
                    'token_endpoint_auth_method': 'none',
                }
            ).encode(),
            headers={'Content-Type': 'application/json'},
        )
        if status not in (200, 201) or not isinstance(reg, dict) or not reg.get('client_id'):
            server.server_close()
            raise Abort('login', f'client の登録が通りません(HTTP {status})。')
        self._client_id = str(reg['client_id'])
        verifier = _b64url(secrets.token_bytes(48))
        challenge = _b64url(hashlib.sha256(verifier.encode()).digest())
        state = _b64url(secrets.token_bytes(16))
        url = meta['authorization_endpoint'] + '?' + urllib.parse.urlencode(
            {
                'response_type': 'code',
                'client_id': self._client_id,
                'redirect_uri': redirect_uri,
                'code_challenge': challenge,
                'code_challenge_method': 'S256',
                'state': state,
            }
        )
        _CallbackHandler.result = {}
        server.timeout = 1.0
        log('ブラウザでログインしてください(運営の会社・2 段階認証)。開かなければ次の URL を開きます:')
        log(url)
        try:
            self._open_browser(url)
        except Exception:  # noqa: BLE001  開けなくても URL は出してある
            pass
        deadline = time.monotonic() + timeout
        try:
            while not _CallbackHandler.result and time.monotonic() < deadline:
                server.handle_request()
        finally:
            server.server_close()
        got = _CallbackHandler.result
        _CallbackHandler.result = {}
        if not got:
            raise Abort('login', 'ログインが時間内に終わりませんでした。')
        if got.get('state') != state:
            raise Abort('login', 'ログインの戻りが合いません(state)。')
        if 'code' not in got:
            raise Abort('login', f'ログインが通りませんでした({got.get("error", "unknown")})。')
        self._token({
            'grant_type': 'authorization_code',
            'code': got['code'],
            'redirect_uri': redirect_uri,
            'client_id': self._client_id,
            'code_verifier': verifier,
        })
        log('ログインできました。')

    def _token(self, form: dict[str, str]) -> None:
        status, _, body = _http_json(
            self._metadata()['token_endpoint'],
            data=urllib.parse.urlencode(form).encode(),
            headers={'Content-Type': 'application/x-www-form-urlencoded'},
        )
        if status != 200 or not isinstance(body, dict) or not body.get('access_token'):
            err = body.get('error') if isinstance(body, dict) else None
            raise Abort('login', f'ログインの券を受け取れません(HTTP {status} {err or ""})。')
        self._access = str(body['access_token'])
        if body.get('refresh_token'):
            self._refresh = str(body['refresh_token'])
        self._expires_at = time.monotonic() + float(body.get('expires_in') or 3600)

    def refresh(self) -> None:
        if not self._refresh or not self._client_id:
            raise Abort('login', 'ログインが切れました。もう一度流してください。')
        self._token(
            {'grant_type': 'refresh_token', 'refresh_token': self._refresh, 'client_id': self._client_id}
        )

    def bearer(self) -> str:
        if self._access is None:
            raise Abort('login', 'ログインしていません。')
        if time.monotonic() > self._expires_at - 120:
            self.refresh()
        return f'Bearer {self._access}'


# ---------------------------------------------------------------------------
# MCP(streamable HTTP の JSON-RPC。道具を呼ぶだけ)
# ---------------------------------------------------------------------------


class Mcp:
    def __init__(self, session: Session) -> None:
        self.session = session
        self.url = f'{session.origin}/mcp'
        self._sid: str | None = None
        self._id = 0

    def _post(self, payload: dict[str, Any], *, retry_auth: bool = True) -> tuple[int, Any]:
        headers = {
            'Content-Type': 'application/json',
            'Accept': 'application/json, text/event-stream',
            'Authorization': self.session.bearer(),
            'MCP-Protocol-Version': '2025-06-18',
        }
        if self._sid:
            headers['Mcp-Session-Id'] = self._sid
        try:
            status, hdrs, body = _http_json(
                self.url, data=json.dumps(payload).encode(), headers=headers, method='POST'
            )
        except (urllib.error.URLError, TimeoutError, socket.timeout) as e:
            raise Abort('unavailable', f'運営 MCP につながりません({type(e).__name__})。') from None
        if hdrs.get('mcp-session-id'):
            self._sid = hdrs['mcp-session-id']
        if status == 401 and retry_auth:
            self.session.refresh()
            return self._post(payload, retry_auth=False)
        if status in (401, 403):
            raise Abort('login', f'運営 MCP が通しません(HTTP {status})。許可の一覧と 2 段階認証を確かめてください。')
        return status, body

    def initialize(self) -> None:
        self._id += 1
        status, body = self._post(
            {
                'jsonrpc': '2.0',
                'id': self._id,
                'method': 'initialize',
                'params': {
                    'protocolVersion': '2025-06-18',
                    'capabilities': {},
                    'clientInfo': {'name': 'sc-book-upload', 'version': VERSION},
                },
            }
        )
        if status != 200 or not isinstance(body, dict) or 'result' not in body:
            raise Abort('unavailable', f'運営 MCP を始められません(HTTP {status})。')
        self._post({'jsonrpc': '2.0', 'method': 'notifications/initialized'})

    def call(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        self._id += 1
        status, body = self._post(
            {
                'jsonrpc': '2.0',
                'id': self._id,
                'method': 'tools/call',
                'params': {'name': name, 'arguments': arguments},
            }
        )
        if status != 200 or not isinstance(body, dict):
            raise Abort('unavailable', f'{name} の返りがありません(HTTP {status})。')
        if 'error' in body:
            msg = body['error'].get('message') if isinstance(body['error'], dict) else None
            raise Abort('unavailable', f'{name} が断りました({msg or "error"})。')
        return tool_payload(name, body.get('result') or {})


def tool_payload(name: str, result: dict[str, Any]) -> dict[str, Any]:
    """道具の返りの dict(structuredContent か、text の JSON)。"""
    data: Any = result.get('structuredContent')
    if isinstance(data, dict) and set(data) == {'result'} and isinstance(data['result'], dict):
        data = data['result']
    if not isinstance(data, dict):
        for c in result.get('content') or []:
            if isinstance(c, dict) and c.get('type') == 'text':
                try:
                    data = json.loads(c.get('text') or '')
                    break
                except ValueError:
                    continue
    if result.get('isError') and not isinstance(data, dict):
        text = ' '.join(
            str(c.get('text') or '') for c in result.get('content') or [] if isinstance(c, dict)
        )
        m = re.search(r'(not_permitted|mfa_required|invalid_item|temporarily_unavailable|[a-z_]+)\s*:', text)
        code = m.group(1) if m else 'error'
        if code in ('not_permitted', 'mfa_required'):
            raise Abort('login', f'{name} が通りません({code})。許可の一覧と 2 段階認証を確かめてください。')
        raise Abort('unavailable', f'{name} が断りました({code})。')
    if not isinstance(data, dict):
        raise Abort('unavailable', f'{name} の返りを読めません。')
    err = data.get('error')
    if result.get('isError') or (isinstance(err, str) and err):
        if err in ('not_permitted', 'mfa_required'):
            raise Abort('login', f'{name} が通りません({err})。許可の一覧と 2 段階認証を確かめてください。')
        raise Abort('unavailable', f'{name} が断りました({err or "error"})。')
    return data


# ---------------------------------------------------------------------------
# TUS で Storage に直接上げる(Console の画面と同じ作法)
# ---------------------------------------------------------------------------


class TicketExpired(Exception):
    pass


class UploadError(Exception):
    pass


def _resume_path() -> Path:
    base = os.environ.get('XDG_CACHE_HOME') or str(Path.home() / '.cache')
    return Path(base) / 'sc-book-upload' / 'uploads.json'


class ResumeStore:
    """上げ途中の場所(TUS の Location)だけを覚える。**券は書かない。**

    Location は Storage の上げ途中の名前で、券(x-signature)が無ければ読めも書けもしない。
    """

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or _resume_path()

    def _load(self) -> dict[str, Any]:
        try:
            return json.loads(self.path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return {}

    def get(self, sha256: str, object_name: str) -> str | None:
        rec = self._load().get(sha256)
        if isinstance(rec, dict) and rec.get('object_name') == object_name:
            url = rec.get('upload_url')
            return url if isinstance(url, str) else None
        return None

    def put(self, sha256: str, object_name: str, upload_url: str | None) -> None:
        data = self._load()
        if upload_url is None:
            data.pop(sha256, None)
        else:
            data[sha256] = {'object_name': object_name, 'upload_url': upload_url}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix('.tmp')
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(data, f)
        os.replace(tmp, self.path)


def signed_create_endpoint(endpoint: str) -> str:
    u = urllib.parse.urlsplit(endpoint)
    if u.scheme == 'https' and u.path.endswith('/storage/v1/upload/resumable'):
        return urllib.parse.urlunsplit(u._replace(path=u.path + '/sign'))
    return endpoint


def _md(value: str) -> str:
    return base64.b64encode(value.encode('utf-8')).decode('ascii')


def _tus(url: str, method: str, headers: dict[str, str], data: bytes | None = None) -> tuple[int, dict[str, str]]:
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
            resp.read()
            return resp.status, {k.lower(): v for k, v in resp.headers.items()}
    except urllib.error.HTTPError as e:
        e.read()
        return e.code, {k.lower(): v for k, v in (e.headers or {}).items()}


class TusUploader:
    def __init__(self, store: ResumeStore, http: Callable[..., tuple[int, dict[str, str]]] = _tus):
        self.store = store
        self.http = http

    def _head(self, url: str, token: str) -> int | None:
        status, hdrs = self.http(url, 'HEAD', {'Tus-Resumable': TUS_VERSION, 'x-signature': token})
        if status in (404, 410):
            return None
        if status in (401, 403):
            raise TicketExpired()
        if status >= 300:
            raise UploadError(f'TUS HEAD {status}')
        try:
            return int(hdrs.get('upload-offset', ''))
        except ValueError:
            raise UploadError('TUS offset missing') from None

    def _create(self, b: Book, t: dict[str, Any]) -> str | None:
        """新しく作る。Storage が「もう在る」と答えたら None(上がったものとして扱う)。"""
        meta = {
            'bucketName': t['bucket'],
            'objectName': t['object_name'],
            'contentType': 'application/pdf',
            'cacheControl': '3600',
        }
        endpoint = signed_create_endpoint(t['endpoint'])
        status, hdrs = self.http(
            endpoint,
            'POST',
            {
                'Tus-Resumable': TUS_VERSION,
                'Upload-Length': str(b.byte_size),
                'Upload-Metadata': ','.join(f'{k} {_md(v)}' for k, v in meta.items()),
                'x-signature': t['token'],
            },
        )
        if status == 409:
            return None
        if status in (401, 403):
            raise TicketExpired()
        if status >= 300 or not hdrs.get('location'):
            raise UploadError(f'TUS create {status}')
        return urllib.parse.urljoin(endpoint, hdrs['location'])

    def upload(self, b: Book, t: dict[str, Any], progress: Callable[[int, int], None] | None = None) -> None:
        assert b.sha256 and b.byte_size is not None
        token = t['token']
        chunk = int(t['chunk_size'])
        if chunk <= 0:
            raise UploadError('chunk_size')
        url = self.store.get(b.sha256, t['object_name'])
        offset: int | None = None
        if url:
            try:
                offset = self._head(url, token)
            except UploadError:
                offset = None
        if offset is None:
            url = self._create(b, t)
            if url is None:
                self.store.put(b.sha256, t['object_name'], None)
                return
            offset = 0
            self.store.put(b.sha256, t['object_name'], url)
        assert url is not None
        with b.path.open('rb') as f:
            while offset < b.byte_size:
                f.seek(offset)
                body = f.read(chunk)
                sent = False
                last = 'TUS PATCH failed'
                for delay in TUS_RETRY_DELAYS:
                    if delay:
                        time.sleep(delay)
                    status, hdrs = self.http(
                        url,
                        'PATCH',
                        {
                            'Tus-Resumable': TUS_VERSION,
                            'Upload-Offset': str(offset),
                            'Content-Type': 'application/offset+octet-stream',
                            'x-signature': token,
                        },
                        body,
                    )
                    if status in (401, 403):
                        raise TicketExpired()
                    if 200 <= status < 300:
                        try:
                            nxt = int(hdrs.get('upload-offset', ''))
                        except ValueError:
                            raise UploadError('TUS offset missing') from None
                        if nxt <= offset:
                            raise UploadError('TUS offset did not advance')
                        offset = nxt
                        sent = True
                        break
                    if status not in (409, 423, 429) and status < 500:
                        raise UploadError(f'TUS PATCH {status}')
                    last = f'TUS PATCH {status}'
                    resumed = self._head(url, token)
                    if resumed is not None and resumed > offset:
                        offset = resumed
                        sent = True
                        break
                if not sent:
                    raise UploadError(last)
                if progress:
                    progress(min(offset, b.byte_size), b.byte_size)
        self.store.put(b.sha256, t['object_name'], None)


# ---------------------------------------------------------------------------
# 流す
# ---------------------------------------------------------------------------


def _chunks(items: list[Any], n: int = BATCH) -> list[list[Any]]:
    return [items[i : i + n] for i in range(0, len(items), n)]


def _apply(b: Book, r: dict[str, Any]) -> None:
    b.status = str(r.get('status') or '')
    b.reason = r.get('reason')
    b.state = r.get('state')
    if r.get('book'):
        b.book = str(r['book'])
    if r.get('detail'):
        b.note = str(r['detail'])[:200]
    existing = r.get('existing')
    if b.reason == 'duplicate_content' and isinstance(existing, dict):
        b.book = str(existing.get('book') or existing.get('id') or b.book or '') or None
        b.note = f'既にある本: {existing.get("title", "")}'.strip()


class Runner:
    def __init__(
        self,
        call: Callable[[str, dict[str, Any]], dict[str, Any]],
        uploader: TusUploader,
        *,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.call = call
        self.uploader = uploader
        self.sleep = sleep

    def start(self, books: list[Book], *, check_only: bool) -> list[tuple[Book, dict[str, Any], dict[str, Any]]]:
        """start_book_upload を 8 冊ずつ。not_run は少しおいて 3 回まで。

        返りは (本, 本ごとの返り, 頭の endpoint と chunk_size)。quota は全体を止める。
        """
        out: list[tuple[Book, dict[str, Any], dict[str, Any]]] = []
        tries: dict[int, int] = {}
        pending = list(books)
        while pending:
            retry: list[Book] = []
            for batch in _chunks(pending):
                res = self.call(TOOL_START, {'books': [b.item() for b in batch], 'check_only': check_only})
                head = {k: res.get(k) for k in ('endpoint', 'chunk_size', 'bucket')}
                rows = res.get('books')
                if not isinstance(rows, list) or len(rows) != len(batch):
                    raise Abort('unavailable', f'{TOOL_START} の返りの冊数が合いません。')
                by_sha = {r.get('sha256'): r for r in rows if isinstance(r, dict) and r.get('sha256')}
                for i, b in enumerate(batch):
                    r = by_sha.get(b.sha256) or rows[i]
                    if not isinstance(r, dict):
                        raise Abort('unavailable', f'{TOOL_START} の返りを読めません。')
                    st = r.get('status')
                    if st == FAILED and r.get('reason') == 'quota':
                        _apply(b, r)
                        raise Abort('quota', '中央図書館の棚の上限に当たりました。全体を止めます。')
                    if st == NOT_RUN:
                        tries[b.row] = tries.get(b.row, 0) + 1
                        if tries[b.row] >= NOT_RUN_MAX:
                            _apply(b, r)
                            b.status = STOPPED
                            b.reason = f'not_run:{r.get("reason") or "unknown"}'
                        else:
                            retry.append(b)
                        continue
                    if st not in (UPLOAD, RECEIVED, FAILED):
                        raise Abort('unavailable', f'{TOOL_START} が知らない語を返しました({st})。')
                    out.append((b, r, head))
            if retry:
                log(f'今回は手を付けなかった本が {len(retry)} 冊あります。少しおいて呼び直します。')
                self.sleep(NOT_RUN_WAIT_SECONDS)
            pending = retry
        return out

    def complete(self, done: list[tuple[Book, str]]) -> None:
        """complete_book_upload を 8 件ずつ。not_run は少しおいて 3 回まで(2 回目は今の状態を返す)。"""
        tries: dict[int, int] = {}
        pending = list(done)
        while pending:
            retry: list[tuple[Book, str]] = []
            for batch in _chunks(pending):
                res = self.call(
                    TOOL_COMPLETE, {'items': [{'book': b.book, 'upload_id': uid} for b, uid in batch]}
                )
                rows = res.get('items')
                if not isinstance(rows, list) or len(rows) != len(batch):
                    raise Abort('unavailable', f'{TOOL_COMPLETE} の返りの冊数が合いません。')
                for (b, uid), r in zip(batch, rows):
                    if not isinstance(r, dict):
                        raise Abort('unavailable', f'{TOOL_COMPLETE} の返りを読めません。')
                    if r.get('status') == NOT_RUN:
                        tries[b.row] = tries.get(b.row, 0) + 1
                        if tries[b.row] < NOT_RUN_MAX:
                            retry.append((b, uid))
                            continue
                        _apply(b, r)
                        b.status, b.reason = STOPPED, f'not_run:{r.get("reason") or "unknown"}'
                        continue
                    _apply(b, r)
            if retry:
                self.sleep(NOT_RUN_WAIT_SECONDS)
            pending = retry

    def check(self, books: list[Book]) -> None:
        for b, r, _ in self.start(books, check_only=True):
            _apply(b, r)

    def run(self, books: list[Book], limit: int) -> None:
        eligible = [b for b in books if b.status != SKIPPED]
        # 1. 今の状態を読む(何も作らない)
        self.check(eligible)
        in_progress = sum(1 for b in eligible if b.status == RECEIVED and b.state in IN_PROGRESS_STATES)
        # 2. 足りない分だけ始める。上げ途中の続きを先に、次に優先度(小さい順)・目録の順。
        todo = [b for b in eligible if b.status == UPLOAD]
        todo.sort(key=lambda b: (b.state != 'not_uploaded', b.priority if b.priority is not None else PRIORITY_MAX + 1, b.row))
        slots = max(0, limit - in_progress)
        log(f'この目録で進行中 {in_progress} 冊、上限 {limit} 冊。今回始めるのは最大 {slots} 冊。')
        for b in todo[slots:]:
            b.status = HELD
            b.reason = 'limit'
        todo = todo[:slots]
        if not todo:
            return
        started = self.start(todo, check_only=False)
        finished: list[tuple[Book, str]] = []
        for b, r, head in started:
            _apply(b, r)
            if b.status != UPLOAD:
                continue
            uid = self._upload_one(b, r, head)
            if uid is not None:
                finished.append((b, uid))
        # 3. 上げ終わり
        self.complete(finished)

    def _upload_one(self, b: Book, r: dict[str, Any], head: dict[str, Any]) -> str | None:
        for attempt in range(2):
            t = r.get('ticket') if isinstance(r.get('ticket'), dict) else {}
            if t.get('upload_required') is False:
                # Storage に同じ中身が在る。上げずに上げ終わりへ。
                return str(t.get('upload_id') or '') or None
            ticket = {
                'endpoint': head.get('endpoint'),
                'chunk_size': head.get('chunk_size'),
                'bucket': t.get('bucket') or head.get('bucket'),
                'object_name': t.get('object_name'),
                'token': t.get('token'),
            }
            missing = [k for k, v in ticket.items() if not v]
            if missing:
                b.status, b.reason = STOPPED, f'ticket_incomplete:{",".join(missing)}'
                return None
            log(f'上げています: {b.path.name}')
            try:
                self.uploader.upload(b, ticket)
                return str(t.get('upload_id') or '') or None
            except TicketExpired:
                if attempt == 1:
                    break
                log('券が切れたので、出し直してもらって続きから上げます。')
                again = self.start([b], check_only=False)
                if not again or again[0][1].get('status') != UPLOAD:
                    if again:
                        _apply(b, again[0][1])
                    return None
                r, head = again[0][1], again[0][2]
                _apply(b, r)
            except (UploadError, OSError, urllib.error.URLError, TimeoutError) as e:
                b.status, b.reason = STOPPED, f'upload_error:{type(e).__name__}:{str(e)[:80]}'
                return None
        b.status, b.reason = STOPPED, 'ticket_expired'
        return None


# ---------------------------------------------------------------------------
# 表と終わりの出力(券は出さない)
# ---------------------------------------------------------------------------


def _size(n: int | None) -> str:
    if n is None:
        return '-'
    return f'{n / 1024 / 1024:.1f}MiB'


def summary(books: list[Book]) -> dict[str, Any]:
    counts: dict[str, int] = {}
    for b in books:
        key = b.status if b.status != RECEIVED else f'received:{b.state or "?"}'
        if b.status == FAILED and b.reason == 'duplicate_content':
            key = 'already_in_library'
        counts[key] = counts.get(key, 0) + 1
    ok = [b for b in books if b.status != SKIPPED]
    return {
        'books': len(books),
        'eligible': len(ok),
        'bytes': sum(b.byte_size or 0 for b in ok),
        'pages_known': sum(b.pages or 0 for b in ok),
        'pages_unknown_books': sum(1 for b in ok if not b.pages),
        'counts': counts,
    }


def as_json(books: list[Book], aborted: Abort | None) -> dict[str, Any]:
    return {
        'version': VERSION,
        'aborted': {'reason': aborted.reason, 'detail': aborted.detail} if aborted else None,
        'summary': summary(books),
        'books': [
            {
                'row': b.row,
                'file': b.file,
                'title': b.title,
                'pdf_title': b.pdf_title,
                'pages': b.pages,
                'byte_size': b.byte_size,
                'sha256': b.sha256,
                'book': b.book,
                'status': b.status,
                'reason': b.reason,
                'state': b.state,
                'problems': b.problems,
                'note': b.note,
            }
            for b in books
        ],
    }


def print_table(books: list[Book], aborted: Abort | None) -> None:
    s = summary(books)
    print(
        f'冊数 {s["books"]}(流せる {s["eligible"]})・大きさの合計 {_size(s["bytes"])}'
        f'・頁数 {s["pages_known"]}(頁数を読めなかった本 {s["pages_unknown_books"]} 冊)'
    )
    print('行\tファイル\t書名\t頁\tPDF に書かれた題\t状態\t理由\tbook')
    for b in books:
        state = b.status + (f':{b.state}' if b.state else '')
        print(
            '\t'.join(
                [
                    str(b.row),
                    b.path.name,
                    b.title,
                    str(b.pages or '-'),
                    b.pdf_title or '-',
                    state,
                    (b.reason or '') + (f' {b.note}' if b.note else ''),
                    b.book or '-',
                ]
            )
        )
    print('状態ごとの冊数: ' + '、'.join(f'{k} {v}' for k, v in sorted(s['counts'].items())))
    if aborted:
        print(f'全体を止めました: {aborted.reason} — {aborted.detail}')


def exit_code(books: list[Book], aborted: Abort | None) -> int:
    if aborted:
        return EXIT_ABORTED
    bad = [
        b
        for b in books
        if b.status in (STOPPED, SKIPPED)
        or (b.status == FAILED and b.reason != 'duplicate_content')
        or (b.status == RECEIVED and b.state == 'attention')
    ]
    return EXIT_SOME_FAILED if bad else EXIT_OK


# ---------------------------------------------------------------------------
# tags: 本の棚に付けるタグの案の材料(管理 MCP の shelf.tags の item)を出す。書き込みはしない。
# ---------------------------------------------------------------------------


def load_company_tags(path: Path) -> dict[str, str]:
    """管理 MCP の list_company_tags の返り(1 ページか、ページの列)か、名前の列の JSON を読む。

    返りは「比べ方の名前 → 会社のタグの名前」。続きのページがあるのに渡されていなければ誤り。
    """
    try:
        data = json.loads(path.read_text(encoding='utf-8-sig'))
    except (OSError, ValueError, UnicodeDecodeError) as e:
        raise ValueError(f'会社のタグの JSON を読めません: {e}') from None
    pages = data if isinstance(data, list) and all(isinstance(x, dict) for x in data) and data else [data]
    labels: list[str] = []
    for page in pages:
        if isinstance(page, list):
            items: Any = page
        elif isinstance(page, dict) and isinstance(page.get('items'), list):
            items = page['items']
        else:
            raise ValueError('会社のタグの JSON は list_company_tags の返り(items の列)か、名前の列です。')
        for t in items:
            label = t.get('label') if isinstance(t, dict) else t
            if not isinstance(label, str) or not label.strip():
                raise ValueError('会社のタグの JSON に名前(label)の無い行があります。')
            labels.append(label)
    last = pages[-1]
    if isinstance(last, dict) and last.get('truncated') is True:
        raise ValueError('会社のタグの一覧に続きのページがあります。next_cursor で最後まで読み、ページの列で渡してください。')
    return {norm_label(x): x for x in labels}


def _issue_key(x: dict[str, Any]) -> tuple[int, str]:
    """一覧の並び(目録の行の順。2 回流して同じものが出るように)。"""
    row = x.get('row')
    if row is None and x.get('rows'):
        first = x['rows'][0]
        row = first['row'] if isinstance(first, dict) else first
    return int(row or 0), str(x.get('book') or '')


#: tags の道で、サーバーに聞かずに「当たらない」とする目録の誤り(rights と priority は棚を引くのに要らない)。
_LOOKUP_IGNORED = frozenset({'rights_missing', 'priority_format'})
_FILE_PROBLEMS = ('file_unreadable', 'file_missing', 'file_control_char', 'not_pdf', 'too_large')


def _lookup_problem(b: Book) -> str | None:
    for word in _FILE_PROBLEMS:
        if word in b.problems:
            return word
    if b.sha256 is None:
        return 'file_missing'
    bib = [p for p in b.problems if p not in _LOOKUP_IGNORED]
    return f'bibliography:{bib[0]}' if bib else None


def _tag_set(labels: list[str]) -> list[str]:
    return sorted(norm_label(x) for x in labels)


def plan_tags(
    books: list[Book],
    call: Callable[[str, dict[str, Any]], dict[str, Any]],
    company: dict[str, str],
    *,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """目録の tags から、shelf.tags の item を 30 件ずつ出す。

    棚の id は、行ごとに PDF の sha256 で start_book_upload の check_only を呼んで引き直す(手元に状態を
    持たない)。同じ PDF が別の棚にあれば duplicate_content の棚を使う。配っている本は list_book_ingests で見る。
    **書き込みはしない。**問題のある棚は item を出さず、issues に出す。
    """
    issues: dict[str, list[dict[str, Any]]] = {
        'unknown_tags': [],
        'unmatched': [],
        'conflicts': [],
        'distributed': [],
        'retry': [],
        'bad_tags': [],
    }
    lookup: list[Book] = []
    for b in books:
        if not b.tags and not b.tag_problems:
            continue  # tags が空の行は付けない(今のタグのまま)
        if b.tag_problems:
            issues['bad_tags'].append({'row': b.row, 'reason': b.tag_problems[0], 'tags': b.tags})
            continue
        try:
            inspect_file(b)
        except OSError:
            b.problems.insert(0, 'file_unreadable')
        reason = _lookup_problem(b)
        if reason is not None:
            issues['unmatched'].append({'row': b.row, 'file': b.file, 'reason': reason})
            continue
        lookup.append(b)

    # サーバーは 1 回の呼び出しに同じ sha256 が 2 冊あると 2 冊目を断るので、PDF ごとに 1 回だけ聞き、
    # 返りを同じ PDF の行すべてに配る(同じ棚の行のまとめと食い違いの一覧は、その後で行う)。
    first_of: dict[str, Book] = {}
    for b in lookup:
        first_of.setdefault(str(b.sha256), b)
    runner = Runner(call, TusUploader(ResumeStore()), sleep=sleep)
    answers: dict[str, dict[str, Any]] = {
        str(b.sha256): r for b, r, _ in runner.start(list(first_of.values()), check_only=True)
    }
    for b in lookup:
        rep_b = first_of[str(b.sha256)]
        if rep_b is not b:
            b.status, b.reason = rep_b.status, rep_b.reason
    shelves: dict[str, list[Book]] = {}
    for b in lookup:
        r = answers.get(str(b.sha256))
        if r is None:
            continue  # 読み直し(下の retry)
        _apply(b, r)
        found = b.status == RECEIVED or (b.status == FAILED and b.reason == 'duplicate_content')
        if found and b.book:
            shelves.setdefault(b.book, []).append(b)
        else:
            reason = b.reason or (f'{b.status}:{b.state}' if b.state else b.status)
            if b.status == UPLOAD:
                reason = 'not_in_library' if not b.book else 'not_uploaded'
            issues['unmatched'].append({'row': b.row, 'file': b.file, 'reason': reason})
    for b in lookup:
        if b.status == STOPPED:
            issues['retry'].append({'row': b.row, 'file': b.file, 'reason': b.reason})

    scope: dict[str, dict[str, Any]] = {}
    ids = sorted(shelves)
    for i in range(0, len(ids), LIST_BOOKS_MAX):
        res = call(TOOL_LIST, {'books': ids[i : i + LIST_BOOKS_MAX], 'limit': LIST_BOOKS_MAX})
        rows = res.get('items')
        if not isinstance(rows, list):
            raise Abort('unavailable', f'{TOOL_LIST} の返りを読めません。')
        for row in rows:
            if isinstance(row, dict) and row.get('book'):
                scope[str(row['book'])] = row

    items: list[tuple[int, dict[str, Any]]] = []
    for book in ids:
        rows = sorted(shelves[book], key=lambda x: x.row)
        first = rows[0]
        row_nums = [x.row for x in rows]
        if any(_tag_set(x.tags) != _tag_set(first.tags) for x in rows[1:]):
            issues['conflicts'].append({'book': book, 'rows': [{'row': x.row, 'tags': x.tags} for x in rows]})
            continue
        missing = [x for x in first.tags if norm_label(x) not in company]
        if missing:
            issues['unknown_tags'].append({'book': book, 'rows': row_nums, 'tags': missing})
        seen = scope.get(book)
        if seen is None:
            issues['unmatched'].append({'row': first.row, 'file': first.file, 'book': book, 'reason': 'not_listed'})
            continue
        sc = str(seen.get('scope') or '')
        targets = seen.get('targets')
        if sc not in ('', 'none') and targets not in (0, '0'):
            issues['distributed'].append({'book': book, 'rows': row_nums, 'scope': sc, 'console_only': True})
            continue
        if missing:
            continue
        items.append(
            (first.row, {'op': 'shelf.tags', 'shelf': {'id': book}, 'tags': [company[norm_label(x)] for x in first.tags]})
        )
    items.sort(key=lambda x: x[0])
    flat = [it for _, it in items]
    proposals = [{'items': flat[i : i + PROPOSAL_ITEMS]} for i in range(0, len(flat), PROPOSAL_ITEMS)]
    for v in issues.values():
        v.sort(key=_issue_key)
    return {
        'summary': {
            'rows': len(books),
            'rows_with_tags': sum(1 for b in books if b.tags or b.tag_problems),
            'shelves': len(ids),
            'items': len(flat),
            'proposals': len(proposals),
            'issues': sum(len(v) for v in issues.values()),
        },
        'proposals': proposals,
        'issues': issues,
    }


def parse_tags_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog='sc-book-upload tags',
        description='目録の tags から、管理 MCP の shelf.tags に渡す item を 30 件ずつの JSON で出す(書き込みはしない)。',
    )
    p.add_argument('catalog', type=Path, help='目録の CSV(tags の欄は「;」区切りのタグの名前)')
    p.add_argument(
        '--company-tags',
        type=Path,
        required=True,
        help='管理 MCP の list_company_tags の返りを保存した JSON(続きのページがあればページの列)',
    )
    p.add_argument('--server', default=os.environ.get(SERVER_ENV, ''), help=f'運営 MCP の入口(既定は環境変数 {SERVER_ENV})')
    return p.parse_args(argv)


def tags_main(argv: list[str]) -> int:
    a = parse_tags_args(argv)
    try:
        books = read_catalog(a.catalog)
        company = load_company_tags(a.company_tags)
    except ValueError as e:
        log(str(e))
        return EXIT_USAGE
    origin = a.server.strip()
    if not origin.startswith('https://') and not origin.startswith('http://127.0.0.1'):
        log(f'運営 MCP の入口を --server か {SERVER_ENV} で https:// から渡してください。')
        return EXIT_USAGE
    aborted: Abort | None = None
    out: dict[str, Any] = {}
    try:
        session = Session(origin)
        session.login()
        mcp = Mcp(session)
        mcp.initialize()
        out = plan_tags(books, mcp.call, company)
    except Abort as e:
        aborted = e
    except KeyboardInterrupt:
        aborted = Abort('interrupted', '止めました。同じ命令をもう一度流すと、同じものを出し直します。')
    print(
        json.dumps(
            {'version': VERSION, 'aborted': {'reason': aborted.reason, 'detail': aborted.detail} if aborted else None, **out},
            ensure_ascii=False,
            indent=2,
        )
    )
    if aborted:
        return EXIT_ABORTED
    return EXIT_SOME_FAILED if out['summary']['issues'] else EXIT_OK


# ---------------------------------------------------------------------------


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog='sc-book-upload',
        description='目録の表から、中央図書館へ本をまとめて入れる(運営者のログインで運営 MCP を呼ぶ)。',
    )
    p.add_argument('catalog', type=Path, help='目録の CSV(title・published・authors・publisher・isbn・file・priority・rights。tags は「sc-book-upload tags」で使う)')
    p.add_argument('--go', action='store_true', help='流す。付けなければ確かめるだけ')
    p.add_argument('--check-server', action='store_true', help='確かめるだけのときに、サーバーの今の状態も読む(何も作らない)')
    p.add_argument('--limit', type=int, default=DEFAULT_LIMIT, help=f'この目録の本で同時に進行中にしてよい冊数(既定 {DEFAULT_LIMIT})')
    p.add_argument('--server', default=os.environ.get(SERVER_ENV, ''), help=f'運営 MCP の入口(既定は環境変数 {SERVER_ENV})')
    p.add_argument('--json', action='store_true', help='機械が読める形で出す')
    p.add_argument('--version', action='version', version=VERSION)
    a = p.parse_args(argv)
    if a.limit < 1:
        p.error('--limit は 1 以上にしてください。')
    return a


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else list(argv)
    if args[:1] == ['tags']:
        return tags_main(args[1:])
    a = parse_args(args)
    try:
        books = read_catalog(a.catalog)
    except ValueError as e:
        log(str(e))
        return EXIT_USAGE
    prepare(books)
    aborted: Abort | None = None
    if a.go or a.check_server:
        origin = a.server.strip()
        if not origin.startswith('https://') and not origin.startswith('http://127.0.0.1'):
            log(f'運営 MCP の入口を --server か {SERVER_ENV} で https:// から渡してください。')
            return EXIT_USAGE
        try:
            session = Session(origin)
            session.login()
            mcp = Mcp(session)
            mcp.initialize()
            runner = Runner(mcp.call, TusUploader(ResumeStore()))
            if a.go:
                runner.run(books, a.limit)
            else:
                runner.check([b for b in books if b.status != SKIPPED])
        except Abort as e:
            aborted = e
        except KeyboardInterrupt:
            aborted = Abort('interrupted', '止めました。同じ命令をもう一度流すと続きから進みます。')
    if a.json:
        print(json.dumps(as_json(books, aborted), ensure_ascii=False, indent=2))
    else:
        print_table(books, aborted)
    return exit_code(books, aborted)


if __name__ == '__main__':
    sys.exit(main())
