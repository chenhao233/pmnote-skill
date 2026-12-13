import importlib.util
import io
from pathlib import Path
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('public_reader', Path(__file__).parents[1] / 'pmnote/scripts/read.py')
reader = importlib.util.module_from_spec(spec)
spec.loader.exec_module(reader)
INDEX = 'https://pmnote.ai/agent-page-index.json'


class ResponseLimits(unittest.TestCase):
    def fetch(self, url, size, *, final=None, payload=None):
        response = io.BytesIO(b'x' * size)
        response.geturl = lambda: final or url
        with patch.object(reader.urllib.request, 'build_opener') as opener:
            opener.return_value.open.return_value = response
            return reader.request(url, payload)

    def test_full_official_index_and_strict_upper_bound(self):
        self.assertEqual(len(self.fetch(INDEX, 16_000_000)), 16_000_000)
        with self.assertRaisesRegex(ValueError, 'exceeds 16 MB'):
            self.fetch(INDEX, 16_000_001)

    def test_normal_pages_queries_redirects_and_posts_keep_the_original_bound(self):
        other = 'https://pmnote.ai/agent-knowledge.json'
        self.assertEqual(len(self.fetch(other, 10_000_000)), 10_000_000)
        for url, final, payload in [
            (other, None, None),
            ('https://example.org/agent-page-index.json', None, None),
            (INDEX + '?page=1', None, None),
            (INDEX, other, None),
            (other, INDEX, None),
            (INDEX, None, {}),
        ]:
            with self.subTest(url=url, final=final, payload=payload):
                with self.assertRaisesRegex(ValueError, 'exceeds 10 MB'):
                    self.fetch(url, 10_000_001, final=final, payload=payload)
