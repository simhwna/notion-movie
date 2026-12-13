import gzip
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import imdb_dataset as dataset
from imdb_dataset import (
    build_top250, collect_candidates, collect_top250, mean_rating,
    parse_ratings, rank_candidates, weighted_rating,
)
from movie_matching import chart_index

RATINGS_HEADER = 'tconst\taverageRating\tnumVotes\n'
BASICS_HEADER = ('tconst\ttitleType\tprimaryTitle\toriginalTitle\tisAdult\t'
                 'startYear\tendYear\truntimeMinutes\tgenres\n')


def ratings_text(rows):
    return [RATINGS_HEADER] + ['{0}\t{1}\t{2}\n'.format(*row) for row in rows]


def basics_text(rows):
    body = []
    for tconst, title, kind, adult, genres in rows:
        body.append('{0}\t{1}\t{2}\t{2}\t{3}\t2000\t\\N\t100\t{4}\n'.format(
            tconst, kind, title, adult, genres))
    return [BASICS_HEADER] + body


class ParseTests(unittest.TestCase):
    def test_only_titles_at_or_above_minimum_votes_are_kept(self):
        lines = ratings_text([('tt0000001', '9.3', '2700000'),
                              ('tt0000002', '8.0', '24999'),
                              ('tt0000003', '8.5', '25000')])
        ratings = parse_ratings(lines, 25000)
        self.assertEqual({'tt0000001', 'tt0000003'}, set(ratings))
        self.assertEqual((9.3, 2700000), ratings['tt0000001'])
        self.assertIsInstance(ratings['tt0000003'][0], float)
        self.assertIsInstance(ratings['tt0000003'][1], int)

    def test_header_and_broken_rows_are_skipped(self):
        lines = [RATINGS_HEADER,
                 'tt0000001\t\\N\t30000\n',
                 'tt0000002\t8.1\t\\N\n',
                 'tt0000003\t11.0\t30000\n',
                 'tt0000004\t9.9\n',
                 'nonsense\n',
                 'tt0000005\t8.2\t30000\n']
        self.assertEqual(['tt0000005'], list(parse_ratings(lines, 25000)))


class CandidateTests(unittest.TestCase):
    def setUp(self):
        self.ratings = {'tt0000001': (9.3, 2700000), 'tt0000002': (8.5, 30000),
                        'tt0000003': (8.4, 40000), 'tt0000004': (8.2, 50000),
                        'tt0000005': (8.1, 60000), 'tt0000006': (8.0, 70000)}

    def test_non_movie_adult_documentary_and_unrated_rows_are_dropped(self):
        lines = basics_text([
            ('tt0000001', 'Movie A', 'movie', '0', 'Drama'),
            ('tt0000002', 'Series B', 'tvSeries', '0', 'Drama'),
            ('tt0000003', 'Adult C', 'movie', '1', 'Drama'),
            ('tt0000004', 'Doc D', 'movie', '0', 'Documentary,War'),
            ('tt0000005', 'Unrated E', 'movie', '0', 'Drama'),
            ('tt0000006', 'Movie F', 'movie', '0', '\\N'),
        ])
        self.ratings.pop('tt0000005')
        found = collect_candidates(lines, self.ratings)
        self.assertEqual({'tt0000001', 'tt0000006'}, set(found))
        self.assertEqual([], found['tt0000006']['genres'])
        self.assertEqual('Movie A', found['tt0000001']['title'])

    def test_empty_title_is_skipped(self):
        lines = basics_text([('tt0000001', '\\N', 'movie', '0', 'Drama')])
        self.assertEqual({}, collect_candidates(lines, self.ratings))

    def test_header_is_required(self):
        with self.assertRaises(ValueError):
            collect_candidates(['a\tb\tc\n'], self.ratings)


class RankingTests(unittest.TestCase):
    def test_weighted_rating_matches_published_formula(self):
        votes, minimum, mean, rating = 100000, 25000, 7.0, 8.5
        expected = (votes / (votes + minimum)) * rating + \
                   (minimum / (votes + minimum)) * mean
        self.assertAlmostEqual(expected, weighted_rating(rating, votes, minimum, mean))

    def test_mean_is_weighted_by_votes(self):
        candidates = {'a': {'rating': 9.0, 'votes': 1000},
                      'b': {'rating': 6.0, 'votes': 3000}}
        self.assertAlmostEqual(6.75, mean_rating(candidates))

    def test_more_votes_wins_with_the_same_rating(self):
        candidates = {name: {'title': name, 'rating': 8.5, 'votes': votes}
                      for name, votes in (('tt0000001', 40000), ('tt0000002', 900000))}
        entries = rank_candidates(candidates, expected=1)
        self.assertEqual('tt0000002', entries[0]['imdbId'])

    def test_equal_scores_are_ordered_by_votes_then_id(self):
        candidates = {'tt0000002': {'title': 'B', 'rating': 8.0, 'votes': 50000},
                      'tt0000001': {'title': 'A', 'rating': 8.0, 'votes': 50000},
                      'tt0000003': {'title': 'C', 'rating': 8.0, 'votes': 50000}}
        first = rank_candidates(candidates, expected=3)
        second = rank_candidates(dict(reversed(list(candidates.items()))), expected=3)
        self.assertEqual(['tt0000001', 'tt0000002', 'tt0000003'],
                         [entry['imdbId'] for entry in first])
        self.assertEqual(first, second)

    def test_ranks_are_consecutive_and_carry_the_expected_keys(self):
        candidates = {('tt{0:07d}'.format(index)): {
            'title': 'Film ' + str(index), 'rating': 8.0 + index / 10, 'votes': 30000 + index}
            for index in range(1, 6)}
        entries = rank_candidates(candidates, expected=4)
        self.assertEqual([1, 2, 3, 4], [entry['rank'] for entry in entries])
        self.assertEqual({'rank', 'imdbId', 'title', 'rating'}, set(entries[0]))
        self.assertEqual('Film 5', entries[0]['title'])
        self.assertEqual(8.5, entries[0]['rating'])
        chart_index(entries, 4)


class PipelineTests(unittest.TestCase):
    def build(self, extra=0, expected=3, minimum=25000):
        ratings = [('tt0000001', '9.3', '2700000'),
                   ('tt0000002', '8.6', '600000'),
                   ('tt0000003', '8.4', '400000'),
                   ('tt0000004', '8.9', '25000'),
                   ('tt0000005', '7.0', '100')]
        basics = [('tt0000001', 'First', 'movie', '0', 'Drama'),
                  ('tt0000002', 'Second', 'movie', '0', 'Crime'),
                  ('tt0000003', 'Third', 'movie', '0', 'Drama'),
                  ('tt0000004', 'Fourth', 'movie', '0', 'Documentary'),
                  ('tt0000005', 'Fifth', 'movie', '0', 'Drama')]
        for index in range(10, 10 + extra):
            ratings.append(('tt{0:07d}'.format(index), '8.0', str(30000 + index)))
            basics.append(('tt{0:07d}'.format(index), 'Extra ' + str(index), 'movie', '0', 'Drama'))
        return build_top250(ratings_text(ratings), basics_text(basics), expected, minimum)

    def test_documentary_and_low_vote_titles_never_rank(self):
        entries = self.build(expected=3)
        self.assertEqual(['tt0000001', 'tt0000002', 'tt0000003'],
                         [entry['imdbId'] for entry in entries])
        chart_index(entries, 3)

    def test_short_candidate_pool_is_rejected(self):
        with self.assertRaises(ValueError):
            self.build(expected=4)

    def test_fixture_of_250_entries_is_a_valid_chart(self):
        entries = self.build(extra=250, expected=250)
        self.assertEqual(250, len(entries))
        self.assertEqual(8.0, entries[-1]['rating'])
        chart_index(entries, 250)


class DownloadTests(unittest.TestCase):
    def test_collect_top250_reads_the_downloaded_files(self):
        ratings = [('tt0000001', '9.3', '2700000'),
                   ('tt0000002', '8.6', '600000')]
        basics = [('tt0000001', 'First', 'movie', '0', 'Drama'),
                  ('tt0000002', 'Second', 'movie', '0', 'Crime')]
        directory = Path(tempfile.mkdtemp())
        ratings_path = directory / 'ratings.tsv.gz'
        basics_path = directory / 'basics.tsv.gz'
        with gzip.open(ratings_path, 'wt', encoding='utf-8') as handle:
            handle.writelines(ratings_text(ratings))
        with gzip.open(basics_path, 'wt', encoding='utf-8') as handle:
            handle.writelines(basics_text(basics))

        def fake_download(url, path, log=dataset.log):
            source = ratings_path if url == dataset.RATINGS_URL else basics_path
            return Path(source)

        with patch.object(dataset, 'download', side_effect=fake_download) as download:
            entries = collect_top250(expected=2, workdir=directory)
        self.assertEqual(2, download.call_count)
        self.assertEqual(['tt0000001', 'tt0000002'],
                         [entry['imdbId'] for entry in entries])
        chart_index(entries, 2)

    def test_download_failure_is_retried_then_raised(self):
        import httpx

        class FailingClient:
            def __init__(self, *args, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def stream(self, *args, **kwargs):
                raise httpx.ConnectError('boom')

        target = Path(tempfile.mkdtemp()) / 'x.gz'
        with patch.object(dataset.httpx, 'Client', FailingClient):
            with patch.object(dataset.time, 'sleep', return_value=None) as sleep:
                with self.assertRaises(RuntimeError):
                    dataset.download(dataset.RATINGS_URL, target)
        self.assertEqual(dataset.DOWNLOAD_ATTEMPTS - 1, sleep.call_count)
        self.assertFalse(target.exists())


if __name__ == '__main__':
    unittest.main()
