"""sc-book-upload tags の試験。運営 MCP は手元の偽物で置き換える(書き込みの道具は呼ばれないことも見る)。"""

from __future__ import annotations

import csv
import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'plugins' / 'sc-ops' / 'scripts' / 'sc_book_upload.py'
spec = importlib.util.spec_from_file_location('sc_book_upload_tags_mod', SCRIPT)
assert spec and spec.loader
sbu = importlib.util.module_from_spec(spec)
sys.modules['sc_book_upload_tags_mod'] = sbu
spec.loader.exec_module(sbu)

COMPANY = {'items': [{'label': '法務'}, {'label': '契約'}, {'label': 'ＡＩ'}, {'label': '生成  AI'}], 'truncated': False}


def pdf(n: int) -> bytes:
    return b'%PDF-1.7\n1 0 obj << /Type /Page >> endobj\n' + f'book {n}'.encode() + b'\n%%EOF\n'


class FakeOps:
    """start_book_upload(check_only だけ)と list_book_ingests の偽物。"""

    def __init__(self) -> None:
        self.received: dict[str, str] = {}  # sha -> book
        self.duplicate: dict[str, str] = {}  # sha -> 既にある本
        self.started_only: dict[str, str] = {}  # sha -> 棚はあるが上がっていない本
        self.scope: dict[str, tuple[str, Any]] = {}
        self.busy: set[str] = set()
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def call(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        self.calls.append((name, json.loads(json.dumps(args))))
        if name == sbu.TOOL_START:
            assert args['check_only'] is True, 'tags は書かない'
            rows = []
            seen: set[str] = set()
            for item in args['books']:
                assert 'tags' not in item, 'start_book_upload にタグを渡さない'
                sha = item['sha256']
                if sha in seen:  # サーバーと同じ: 1 回の呼び出しに同じ sha256 が 2 冊なら 2 冊目を断る
                    rows.append({'sha256': sha, 'status': 'failed', 'reason': 'invalid_item'})
                    continue
                seen.add(sha)
                if sha in self.busy:
                    rows.append({'sha256': sha, 'status': 'not_run', 'reason': 'busy'})
                elif sha in self.received:
                    rows.append({'sha256': sha, 'status': 'received', 'state': 'done', 'book': self.received[sha]})
                elif sha in self.duplicate:
                    rows.append({'sha256': sha, 'status': 'failed', 'reason': 'duplicate_content',
                                 'existing': {'book': self.duplicate[sha], 'title': 'Old'}})
                elif sha in self.started_only:
                    rows.append({'sha256': sha, 'status': 'upload', 'state': 'not_uploaded', 'book': self.started_only[sha]})
                else:
                    rows.append({'sha256': sha, 'status': 'upload'})
            return {'endpoint': None, 'chunk_size': None, 'bucket': None, 'check_only': True, 'books': rows}
        if name == sbu.TOOL_LIST:
            assert 1 <= len(args['books']) <= 50
            items = []
            for book in args['books']:
                sc, targets = self.scope.get(book, ('none', 0))
                items.append({'book': book, 'title': 't', 'state': 'done', 'scope': sc, 'targets': targets})
            return {'items': items, 'truncated': False, 'next_cursor': None}
        raise AssertionError(f'呼んではいけない道具: {name}')


class TagsCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.ops = FakeOps()
        self.company = sbu.load_company_tags(self._json('company.json', COMPANY))

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _json(self, name: str, data: Any) -> Path:
        p = self.dir / name
        p.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
        return p

    def catalog(self, rows: list[dict[str, Any]]) -> list[Any]:
        """rows: {n, tags, received?|duplicate?|...}。n が同じなら同じ PDF。"""
        path = self.dir / 'catalog.csv'
        with path.open('w', encoding='utf-8', newline='') as f:
            w = csv.writer(f)
            w.writerow(['title', 'published', 'file', 'rights', 'tags'])
            for i, r in enumerate(rows):
                pdf_path = self.dir / f'b{r["n"]}.pdf'
                pdf_path.write_bytes(pdf(r['n']))
                w.writerow([r.get('title', f'本 {i}'), r.get('published', '2020'), pdf_path.name, r.get('rights', '山田 2026-12-02'), r.get('tags', '')])
        books = sbu.read_catalog(path)
        for b in books:
            sbu.inspect_file(b)
        return books

    def plan(self, books: list[Any]) -> dict[str, Any]:
        return sbu.plan_tags(books, self.ops.call, self.company, sleep=lambda _s: None)

    def receive(self, books: list[Any], start: int = 0) -> None:
        for i, b in enumerate(books):
            self.ops.received.setdefault(b.sha256, f'lib-{start + i:04d}')


class TagsOutput(TagsCase):
    def test_items_come_30_per_proposal(self) -> None:
        books = self.catalog([{'n': i, 'tags': '法務;契約'} for i in range(31)])
        self.receive(books)
        out = self.plan(books)
        self.assertEqual([len(p['items']) for p in out['proposals']], [30, 1])
        self.assertEqual(out['proposals'][0]['items'][0], {'op': 'shelf.tags', 'shelf': {'id': 'lib-0000'}, 'tags': ['法務', '契約']})
        self.assertEqual(out['summary']['issues'], 0)
        self.assertEqual({n for n, _ in self.ops.calls}, {sbu.TOOL_START, sbu.TOOL_LIST})

    def test_two_runs_give_the_same_output(self) -> None:
        rows = [{'n': i, 'tags': '契約；法務' if i % 2 else 'ai'} for i in range(12)] + [{'n': 99, 'tags': '無い'}]
        books = self.catalog(rows)
        self.receive(books[:12])
        first = json.dumps(self.plan(books), ensure_ascii=False, sort_keys=True)
        second = json.dumps(self.plan(self.catalog(rows)), ensure_ascii=False, sort_keys=True)
        self.assertEqual(first, second)

    def test_company_label_is_used_and_names_compare_like_the_server(self) -> None:
        books = self.catalog([{'n': 1, 'tags': ' ai ; 法務;法務 '}])
        self.receive(books)
        out = self.plan(books)
        self.assertEqual(out['proposals'][0]['items'][0]['tags'], ['ＡＩ', '法務'])

    def test_empty_tags_rows_give_no_item_and_are_not_looked_up(self) -> None:
        books = self.catalog([{'n': 1, 'tags': ''}, {'n': 2, 'tags': '法務'}])
        self.receive(books)
        out = self.plan(books)
        self.assertEqual([it['shelf']['id'] for p in out['proposals'] for it in p['items']], ['lib-0001'])
        looked = [it['sha256'] for n, a in self.ops.calls if n == sbu.TOOL_START for it in a['books']]
        self.assertEqual(looked, [books[1].sha256])
        self.assertEqual(out['summary']['rows_with_tags'], 1)

    def test_no_proposals_when_nothing_matches(self) -> None:
        books = self.catalog([{'n': 1, 'tags': '法務'}])
        out = self.plan(books)
        self.assertEqual(out['proposals'], [])
        self.assertEqual(out['issues']['unmatched'][0]['reason'], 'not_in_library')


class TagsIssues(TagsCase):
    def test_unknown_tags_are_listed_and_hold_back_the_item(self) -> None:
        books = self.catalog([{'n': 1, 'tags': '法務;新しい分野'}, {'n': 2, 'tags': '契約'}])
        self.receive(books)
        out = self.plan(books)
        self.assertEqual(out['issues']['unknown_tags'], [{'book': 'lib-0000', 'rows': [2], 'tags': ['新しい分野']}])
        self.assertEqual([it['shelf']['id'] for it in out['proposals'][0]['items']], ['lib-0001'])

    def test_rows_without_a_shelf_are_listed(self) -> None:
        books = self.catalog([{'n': 1, 'tags': '法務'}, {'n': 2, 'tags': '法務'}])
        self.ops.started_only[books[1].sha256] = 'lib-x'
        (self.dir / 'b1.pdf').unlink()
        books[0].problems.clear()
        books[0].sha256 = None
        out = self.plan(books)
        self.assertEqual(
            [(x['row'], x['reason']) for x in out['issues']['unmatched']],
            [(2, 'file_missing'), (3, 'not_uploaded')],
        )
        self.assertEqual(out['proposals'], [])

    def test_rows_on_the_same_shelf_merge_and_disagreeing_tags_are_listed(self) -> None:
        books = self.catalog([
            {'n': 1, 'tags': '法務;契約'},
            {'n': 1, 'tags': '契約;法務'},  # 同じ PDF・同じタグ → 1 つにまとめる
            {'n': 2, 'tags': '法務'},
            {'n': 3, 'tags': '契約'},  # 同じ中身が別の棚(duplicate_content)にある → 2 と同じ棚
        ])
        self.ops.received[books[0].sha256] = 'lib-a'
        self.ops.received[books[2].sha256] = 'lib-b'
        self.ops.duplicate[books[3].sha256] = 'lib-b'
        out = self.plan(books)
        self.assertEqual(out['proposals'][0]['items'], [{'op': 'shelf.tags', 'shelf': {'id': 'lib-a'}, 'tags': ['法務', '契約']}])
        self.assertEqual(
            out['issues']['conflicts'],
            [{'book': 'lib-b', 'rows': [{'row': 4, 'tags': ['法務']}, {'row': 5, 'tags': ['契約']}]}],
        )

    def test_distributed_books_are_console_only(self) -> None:
        books = self.catalog([{'n': i, 'tags': '法務'} for i in range(4)])
        self.receive(books)
        self.ops.scope.update({'lib-0000': ('all_tenants', 'all'), 'lib-0001': ('tenants', 2), 'lib-0002': ('tenants', 0)})
        out = self.plan(books)
        self.assertEqual(
            [(x['book'], x['scope'], x['console_only']) for x in out['issues']['distributed']],
            [('lib-0000', 'all_tenants', True), ('lib-0001', 'tenants', True)],
        )
        self.assertEqual([it['shelf']['id'] for it in out['proposals'][0]['items']], ['lib-0002', 'lib-0003'])

    def test_busy_rows_are_listed_for_rereading(self) -> None:
        books = self.catalog([{'n': 1, 'tags': '法務'}, {'n': 2, 'tags': '法務'}])
        self.receive(books)
        self.ops.busy.add(books[0].sha256)
        out = self.plan(books)
        self.assertEqual(out['issues']['retry'], [{'row': 2, 'file': 'b1.pdf', 'reason': 'not_run:busy'}])
        self.assertEqual([it['shelf']['id'] for it in out['proposals'][0]['items']], ['lib-0001'])

    def test_too_many_or_bad_tags(self) -> None:
        many = ';'.join(f't{i}' for i in range(11))
        books = self.catalog([{'n': 1, 'tags': many}, {'n': 2, 'tags': 'x' * 81}])
        out = self.plan(books)
        self.assertEqual([x['reason'] for x in out['issues']['bad_tags']], ['tags_too_many', 'tag_format'])
        self.assertEqual(self.ops.calls, [])

    def test_more_than_50_shelves_are_listed_in_chunks(self) -> None:
        books = self.catalog([{'n': i, 'tags': '法務'} for i in range(51)])
        self.receive(books)
        out = self.plan(books)
        sizes = [len(a['books']) for n, a in self.ops.calls if n == sbu.TOOL_LIST]
        self.assertEqual(sizes, [50, 1])
        self.assertEqual(out['summary']['items'], 51)


class SamePdfRows(TagsCase):
    """独立レビュー r1 の 1: 同じ PDF の行が同じ束に入っても、サーバーに 1 回だけ聞いてまとめる。"""

    def test_same_pdf_rows_with_the_same_tags_merge(self) -> None:
        books = self.catalog([{'n': 1, 'tags': '法務;契約'}, {'n': 1, 'tags': '契約;法務'}])
        self.receive(books[:1])
        out = self.plan(books)
        self.assertEqual(out['proposals'], [{'items': [{'op': 'shelf.tags', 'shelf': {'id': 'lib-0000'}, 'tags': ['法務', '契約']}]}])
        self.assertEqual(out['summary']['issues'], 0)
        looked = [it['sha256'] for n, a in self.ops.calls if n == sbu.TOOL_START for it in a['books']]
        self.assertEqual(looked, [books[0].sha256])

    def test_same_pdf_rows_with_different_tags_are_a_conflict(self) -> None:
        books = self.catalog([{'n': 1, 'tags': '法務'}, {'n': 1, 'tags': '契約'}])
        self.receive(books[:1])
        out = self.plan(books)
        self.assertEqual(out['proposals'], [])
        self.assertEqual(out['issues']['unmatched'], [])
        self.assertEqual([x['row'] for x in out['issues']['conflicts'][0]['rows']], [2, 3])

    def test_same_pdf_busy_rows_are_all_retried(self) -> None:
        books = self.catalog([{'n': 1, 'tags': '法務'}, {'n': 1, 'tags': '法務'}])
        self.ops.busy.add(books[0].sha256)
        out = self.plan(books)
        self.assertEqual([x['row'] for x in out['issues']['retry']], [2, 3])


class RowProblems(TagsCase):
    def test_inner_spaces_of_a_tag_are_kept(self) -> None:
        # 独立レビュー r1 の 2: 中の空白を詰めると、会社にあるタグが「無い」と出る。
        books = self.catalog([{'n': 1, 'tags': ' 生成  AI '}])
        self.receive(books)
        out = self.plan(books)
        self.assertEqual(out['proposals'][0]['items'][0]['tags'], ['生成  AI'])

    def test_bibliography_errors_are_not_sent(self) -> None:
        # 独立レビュー r1 の 4: 書誌の誤りの行は聞かずに当たらないとする。rights が空でも棚は引く。
        books = self.catalog([{'n': 1, 'tags': '法務', 'published': '20xx'}, {'n': 2, 'tags': '法務', 'rights': ''}])
        self.receive(books)
        out = self.plan(books)
        self.assertEqual([(x['row'], x['reason']) for x in out['issues']['unmatched']], [(2, 'bibliography:published_format')])
        self.assertEqual([it['shelf']['id'] for it in out['proposals'][0]['items']], ['lib-0001'])

    def test_unreadable_file_is_an_issue_not_a_crash(self) -> None:
        # 独立レビュー r1 の 5。
        books = self.catalog([{'n': 1, 'tags': '法務'}])
        books[0].problems.clear()
        original = sbu.inspect_file

        def deny(b: Any) -> None:
            raise PermissionError('denied')

        sbu.inspect_file = deny
        try:
            out = self.plan(books)
        finally:
            sbu.inspect_file = original
        self.assertEqual(out['issues']['unmatched'][0]['reason'], 'file_unreadable')


class CompanyTagsFile(TagsCase):
    def test_pages_and_plain_names(self) -> None:
        pages = [{'items': [{'label': '法務'}], 'truncated': True, 'next_cursor': 'c'}, {'items': [{'label': '契約'}], 'truncated': False}]
        self.assertEqual(set(sbu.load_company_tags(self._json('p.json', pages)).values()), {'法務', '契約'})
        self.assertEqual(sbu.load_company_tags(self._json('n.json', ['法務'])), {'法務': '法務'})

    def test_missing_next_page_is_an_error(self) -> None:
        with self.assertRaises(ValueError):
            sbu.load_company_tags(self._json('t.json', {'items': [{'label': '法務'}], 'truncated': True}))


class UploadPathKeepsTagsOut(TagsCase):
    def test_start_book_upload_item_has_no_tags(self) -> None:
        books = self.catalog([{'n': 1, 'tags': '法務'}])
        self.assertEqual(books[0].tags, ['法務'])
        self.assertNotIn('tags', books[0].item())

    def test_tags_subcommand_needs_company_tags(self) -> None:
        with self.assertRaises(SystemExit):
            sbu.main(['tags', str(self.dir / 'catalog.csv')])


if __name__ == '__main__':
    unittest.main()
