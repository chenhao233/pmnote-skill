import copy
import importlib.util
import json
import os
from html.parser import HTMLParser
from pathlib import Path
import unittest
from unittest.mock import patch

ROOT = Path(__file__).parents[1]
spec = importlib.util.spec_from_file_location('index', ROOT / 'scripts/index.py')
index = importlib.util.module_from_spec(spec)
spec.loader.exec_module(index)
reader = index.public


class Thoughts(unittest.TestCase):
    def setUp(self):
        self.work = {'id': 'thought-259', 'title': '工作思考 #259', 'date': '2026-11-03',
                     'dateBasis': 'archive-content-match', 'thought': {'issue': 259,
                     'sourceUrl': 'https://example.com/wiki#heading', 'bodyHash': 'a' * 64,
                     'bodyHtml': '<h3>第一段思考</h3><p>' + '这是一段用于验证完整正文和日期语义的公开测试文字。' * 4 + '</p><hr /><blockquote><p>The main thing.</p></blockquote><p>参考：<a href="https://example.com/?a=1&amp;b=2">原文</a>。</p>'}}

    def test_body_keeps_issue_number_quote_links_and_hides_archive_day(self):
        text = reader.thought_markdown(self.work)
        self.assertTrue(text.startswith('# 工作思考 · 第259期\n'))
        self.assertNotIn('2026-11-03', text)
        self.assertNotIn('写于', text)
        self.assertNotIn('发布于', text)
        self.assertNotIn('最早已知发布', text)
        self.assertIn('## 第一段思考', text)
        self.assertIn('> The main thing.', text)
        self.assertIn('[原文](https://example.com/?a=1&b=2)', text)
        self.assertIn('https://example.com/wiki#heading', text)
        self.assertNotIn('<h3>', text)

    def test_listing_keeps_issue_when_source_title_changes_to_date(self):
        row = {'id': 'thought-259', 'title': '工作思考 2026-11-03', 'publishedAt': '2026-11-03',
               'targets': [{'url': '/community/library/?thought=thought-259', 'local': True, 'mediaType': 'article'}]}
        text = reader.work_listing_markdown(row)
        self.assertIn('[工作思考 · 第259期](https://pmnote.ai/community/library/?thought=thought-259)', text)
        self.assertNotIn('2026-11-03', text)
        self.work['title'] = row['title']
        self.assertTrue(reader.thought_markdown(self.work).startswith('# 工作思考 · 第259期\n'))

    def test_missing_body_identity_date_and_active_html_fail(self):
        changes = [lambda w: w['thought'].update(issue=258), lambda w: w.update(date='2026-02-30'),
                   lambda w: w.update(dateBasis='mtime'), lambda w: w['thought'].update(bodyHtml='<p>摘要</p>'),
                   lambda w: w['thought'].update(bodyHtml='<script>alert(1)</script>'),
                   lambda w: w['thought'].update(bodyHtml='<p><a href="javascript:alert(1)">危险</a></p>')]
        for change in changes:
            work = copy.deepcopy(self.work)
            change(work)
            with self.subTest(change=change), self.assertRaises(ValueError):
                reader.thought_markdown(work)

    def test_unknown_day_requires_unknown_basis_and_is_never_displayed(self):
        for day in (None, ''):
            work = copy.deepcopy(self.work)
            work.update(date=day, dateBasis='unknown')
            self.assertIn('第259期', reader.thought_markdown(work))
            self.assertNotIn('发布于', reader.thought_markdown(work))
            work['dateBasis'] = 'archive-content-match'
            with self.assertRaises(ValueError): reader.thought_markdown(work)
        work = copy.deepcopy(self.work)
        work['dateBasis'] = 'unknown'
        with self.assertRaises(ValueError): reader.thought_markdown(work)

    def test_historical_http_references_do_not_relax_source_or_active_url_validation(self):
        self.work['thought']['bodyHtml'] += '<p>参考<a href="http://example.com/source">原文</a></p>'
        self.assertIn('[原文](http://example.com/source)', reader.thought_markdown(self.work))
        with self.assertRaises(ValueError): reader.source_url('http://example.com/source')
        for url in ('javascript:alert(1)', 'http://user:password@example.com', 'http://example.com/a b'):
            self.work['thought']['bodyHtml'] = '<p><a href="' + url + '">原文</a></p>'
            with self.assertRaises(ValueError): reader.thought_markdown(self.work)

    def test_ordered_nested_lists_and_links_are_preserved(self):
        self.work['thought']['bodyHtml'] += '<ol start="3"><li>先确认范围<ul><li>核对<a href="https://example.com/source">原文</a></li></ul></li><li>再决定取舍</li></ol>'
        text = reader.thought_markdown(self.work)
        self.assertIn('3. 先确认范围', text)
        self.assertIn('    - 核对[原文](https://example.com/source)', text)
        self.assertIn('4. 再决定取舍', text)
        for html in ('<li>游离项</li>', '<ol start="bad"><li>错误</li></ol>', '<ul><li>未闭合</ul>'):
            self.work['thought']['bodyHtml'] = html
            with self.assertRaises(ValueError): reader.thought_markdown(self.work)


class PublishedLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.targets = []

    def handle_starttag(self, tag, attrs):
        if tag == 'a':
            self.targets.append(dict(attrs)['href'])


@unittest.skipUnless(os.environ.get('PMNOTE_CANDIDATE_DIST'), 'Explicit real candidate directory required')
class RealCandidate(unittest.TestCase):
    def test_all_thoughts_discovered_and_read_without_network_or_private_fields(self):
        site = Path(os.environ['PMNOTE_CANDIDATE_DIST'])
        data = json.loads((site / 'agent-page-index.json').read_text())
        with patch.object(reader, 'get_json', side_effect=AssertionError('Network forbidden')):
            evidence = index.verify_thoughts(data, site)
            self.assertEqual(evidence['indexed'], len(data['thoughts']))
            self.assertGreaterEqual(evidence['indexed'], 4)
            initial = {row['id']: row['writtenAt'] for row in evidence['issues'] if row['id'] in {'thought-259', 'thought-258', 'thought-257', 'thought-256'}}
            self.assertEqual(initial, {'thought-259':'2026-11-03', 'thought-258':'2026-10-30', 'thought-257':'2026-10-29', 'thought-256':'2026-10-28'})
            self.assertTrue(all(row['bodyChars'] > 80 for row in evidence['issues']))
            self.assertTrue(all(row['bodyChars'] > 500 for row in evidence['issues'] if row['id'] in initial))
            counts = {row['id']: row['referenceLinks'] for row in evidence['issues']}
            self.assertGreater(sum(counts.values()), 0)
            works = reader.Works(site)
            for row in works.listing(topic='work-thoughts'):
                detail = works.detail(row['id'])
                text = reader.work_markdown(detail)
                thought = detail['work']['thought']
                self.assertIn('原始来源：' + thought['sourceUrl'], text)
                # An issue may cite no external links. Preserve every link it actually has.
                links = PublishedLinks()
                links.feed(thought['bodyHtml'])
                links.close()
                self.assertEqual(counts[row['id']], len(links.targets), row['id'])
                for url in links.targets:
                    self.assertIn('](' + url.replace('(', '%28').replace(')', '%29') + ')', text)
                self.assertNotIn('notion.com', text)
                self.assertNotIn('privacyNotes', text)
                self.assertNotIn('写于', text)
                self.assertNotIn('发布于', text)
                self.assertIn('第' + row['id'][8:] + '期', text)
                if row['publishedAt']:
                    self.assertNotIn(row['publishedAt'], reader.work_listing_markdown(row))


if __name__ == '__main__':
    unittest.main()
