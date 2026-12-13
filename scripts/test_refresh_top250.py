import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import refresh_top250 as source
from refresh_top250 import carry_over_ko_titles


def entry(imdb_id, title, title_ko=None):
    item = {'rank': 1, 'imdbId': imdb_id, 'title': title, 'rating': 8.0}
    if title_ko:
        item['titleKo'] = title_ko
    return item


class CarryOverTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(tempfile.mkdtemp())
        self.path = self.directory / 'top250.json'

    def write_cache(self, rows):
        self.path.write_text(json.dumps(rows, ensure_ascii=False), encoding='utf-8')

    def test_missing_korean_title_is_taken_from_the_previous_cache(self):
        self.write_cache([entry('tt0000001', 'First', '첫 영화'),
                          entry('tt0000002', 'Second', '두번째 영화')])
        rows = [entry('tt0000001', 'First'), entry('tt0000002', 'Second')]
        self.assertEqual(2, carry_over_ko_titles(rows, self.path))
        self.assertEqual(['첫 영화', '두번째 영화'], [row['titleKo'] for row in rows])

    def test_fresh_korean_title_is_not_overwritten(self):
        self.write_cache([entry('tt0000001', 'First', '옛 제목')])
        rows = [entry('tt0000001', 'First', '새 제목')]
        self.assertEqual(0, carry_over_ko_titles(rows, self.path))
        self.assertEqual('새 제목', rows[0]['titleKo'])

    def test_title_from_another_id_is_never_reused(self):
        self.write_cache([entry('tt0000001', 'First', '첫 영화')])
        rows = [entry('tt0000009', 'Other')]
        self.assertEqual(0, carry_over_ko_titles(rows, self.path))
        self.assertNotIn('titleKo', rows[0])

    def test_missing_or_broken_cache_is_ignored(self):
        rows = [entry('tt0000001', 'First')]
        self.assertEqual(0, carry_over_ko_titles(rows, self.path))
        self.path.write_text('not json', encoding='utf-8')
        self.assertEqual(0, carry_over_ko_titles(rows, self.path))
        self.path.write_text('{"rows": 1}', encoding='utf-8')
        self.assertEqual(0, carry_over_ko_titles(rows, self.path))
        self.assertNotIn('titleKo', rows[0])


class FakeResponse:
    def __init__(self, status_code, payload=None):
        self.status_code = status_code
        self.payload = payload or {}

    def json(self):
        return self.payload


class FakeClient:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = 0

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def post(self, url, data=None):
        self.calls += 1
        return self.responses.pop(0)


class SparqlTests(unittest.TestCase):
    def test_rate_limit_is_retried(self):
        client = FakeClient([FakeResponse(429),
                             FakeResponse(200, {'results': {'bindings': [{'x': 1}]}})])
        with patch.object(source.httpx, 'Client', return_value=client):
            with patch.object(source.time, 'sleep', return_value=None) as sleep:
                rows = source.sparql_rows('query')
        self.assertEqual([{'x': 1}], rows)
        self.assertEqual(2, client.calls)
        self.assertEqual(1, sleep.call_count)

    def test_persistent_rate_limit_gives_up_without_raising(self):
        client = FakeClient([FakeResponse(429) for _ in range(source.WIKIDATA_ATTEMPTS)])
        with patch.object(source.httpx, 'Client', return_value=client):
            with patch.object(source.time, 'sleep', return_value=None):
                self.assertIsNone(source.sparql_rows('query'))

    def test_other_status_is_not_retried(self):
        client = FakeClient([FakeResponse(500)])
        with patch.object(source.httpx, 'Client', return_value=client):
            with patch.object(source.time, 'sleep', return_value=None) as sleep:
                self.assertIsNone(source.sparql_rows('query'))
        self.assertEqual(1, client.calls)
        self.assertEqual(0, sleep.call_count)


if __name__ == '__main__':
    unittest.main()
