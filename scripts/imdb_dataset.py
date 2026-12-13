#!/usr/bin/env python3
'''IMDb 공식 공개 데이터셋으로 Top 250을 근사 계산한다.

IMDb 차트 페이지가 접근을 막고(202 응답) top250.info 가 응답하지 않을 때 쓰는
마지막 수집 경로다. 아래 두 파일을 내려받아 가중평균만 계산한다.

  https://datasets.imdbws.com/title.ratings.tsv.gz  tconst, averageRating, numVotes
  https://datasets.imdbws.com/title.basics.tsv.gz   tconst, titleType, primaryTitle, ...

가중평균(IMDb 이 공개한 Top 250 산식)

  WR = (v / (v + m)) * R + (m / (v + m)) * C

  v  투표수, R  평균 평점, m  최소 투표수, C  후보 전체의 평균 평점(투표수 가중)

후보는 titleType 이 movie 이고 성인물이 아니며 다큐멘터리가 아닌 작품 중
투표수가 m 이상인 것이다. IMDb 실제 차트는 공개되지 않은 투표 신뢰도 보정을
추가로 적용하므로 결과는 근사이며, 실제 차트와 순위가 조금씩 다를 수 있다.

계산은 사전 하나와 스트리밍 두 번으로 끝난다. title.basics 는 230MB 이므로
파일 전체를 메모리에 올리지 않고 줄 단위로 읽는다.
'''
from __future__ import annotations

import gzip
import os
import shutil
import tempfile
import time
from pathlib import Path

import httpx

RATINGS_URL = 'https://datasets.imdbws.com/title.ratings.tsv.gz'
BASICS_URL = 'https://datasets.imdbws.com/title.basics.tsv.gz'
MINIMUM_VOTES = 25000
TITLE_TYPE = 'movie'
EXCLUDED_GENRES = ('Documentary',)
DOWNLOAD_TIMEOUT = 300.0
DOWNLOAD_ATTEMPTS = 2
DOWNLOAD_GAP = 5.0
RATINGS_NAME = 'title.ratings.tsv.gz'
BASICS_NAME = 'title.basics.tsv.gz'


def log(message):
    print(message, flush=True)


def to_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def to_float(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def parse_ratings(lines, minimum_votes=MINIMUM_VOTES):
    '''평점 파일에서 최소 투표수를 넘긴 제목만 남긴다.

    투표수가 적은 제목은 어차피 후보가 아니므로 사전에 버려 메모리를 아낀다.
    '''
    ratings = {}
    for line in lines:
        parts = line.rstrip('\n').split('\t')
        if len(parts) != 3:
            continue
        tconst, average, votes = parts
        if not tconst.startswith('tt'):
            continue
        rating = to_float(average)
        count = to_int(votes)
        if rating is None or count is None or count < minimum_votes:
            continue
        if not 0.0 <= rating <= 10.0:
            continue
        ratings[tconst] = (rating, count)
    return ratings


def collect_candidates(lines, ratings, title_type=TITLE_TYPE,
                       excluded_genres=EXCLUDED_GENRES):
    '''기본 정보 파일에서 후보 영화만 추린다. ratings 에 없는 줄은 버린다.'''
    candidates = {}
    excluded = set(excluded_genres)
    header = None
    for line in lines:
        parts = line.rstrip('\n').split('\t')
        if header is None:
            header = {name: index for index, name in enumerate(parts)}
            if 'tconst' not in header or 'titleType' not in header:
                raise ValueError('unexpected title.basics header')
            continue
        if len(parts) != len(header):
            continue
        tconst = parts[header['tconst']]
        score = ratings.get(tconst)
        if score is None:
            continue
        if parts[header['titleType']] != title_type:
            continue
        if header.get('isAdult') is not None and parts[header['isAdult']] == '1':
            continue
        genres = parts[header['genres']] if 'genres' in header else '\\N'
        genre_list = [] if genres in ('\\N', '') else genres.split(',')
        if excluded.intersection(genre_list):
            continue
        title = parts[header['primaryTitle']] if 'primaryTitle' in header else ''
        if title in ('', '\\N'):
            continue
        candidates[tconst] = {
            'title': title,
            'genres': genre_list,
            'rating': score[0],
            'votes': score[1],
        }
    return candidates


def mean_rating(candidates):
    '''후보 전체의 평균 평점. 투표수로 가중해 소수 작품의 영향력을 줄인다.'''
    total_votes = sum(item['votes'] for item in candidates.values())
    if not total_votes:
        raise ValueError('no candidate votes')
    weighted = sum(item['rating'] * item['votes'] for item in candidates.values())
    return weighted / total_votes


def weighted_rating(rating, votes, minimum_votes, mean):
    return (votes / (votes + minimum_votes)) * rating + \
           (minimum_votes / (votes + minimum_votes)) * mean


def rank_candidates(candidates, expected=250, minimum_votes=MINIMUM_VOTES):
    '''가중평균 상위 expected 편을 골라 1부터 차례로 순위를 매긴다.'''
    if len(candidates) < expected:
        raise ValueError('not enough candidates {0}'.format(len(candidates)))
    mean = mean_rating(candidates)
    scored = []
    for tconst, item in candidates.items():
        value = weighted_rating(item['rating'], item['votes'], minimum_votes, mean)
        # 가중평균이 같으면 투표수가 많은 작품을, 그것도 같으면 ID 순으로 둔다.
        scored.append((-value, -item['votes'], tconst))
    scored.sort()
    entries = []
    for position, (_, _, tconst) in enumerate(scored[:expected], start=1):
        item = candidates[tconst]
        entries.append({
            'rank': position,
            'imdbId': tconst,
            'title': item['title'],
            'rating': round(item['rating'], 1),
        })
    return entries


def build_top250(ratings_lines, basics_lines, expected=250, minimum_votes=MINIMUM_VOTES):
    '''이미 열어 둔 두 스트림으로 순위를 만든다. 시험에서 그대로 쓴다.'''
    ratings = parse_ratings(ratings_lines, minimum_votes)
    log('dataset ratings with votes >= {0}: {1}'.format(minimum_votes, len(ratings)))
    candidates = collect_candidates(basics_lines, ratings)
    log('dataset movie candidates: {0}'.format(len(candidates)))
    entries = rank_candidates(candidates, expected, minimum_votes)
    log('dataset ranked {0} entries, mean rating {1:.4f}'.format(
        len(entries), mean_rating(candidates)))
    return entries


def download(url, path, log=log):
    '''파일을 내려받아 path 에 저장한다. 실패하면 한 번 더 시도한다.'''
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    last_error = None
    for attempt in range(1, DOWNLOAD_ATTEMPTS + 1):
        started = time.monotonic()
        try:
            with httpx.Client(timeout=DOWNLOAD_TIMEOUT, follow_redirects=True) as client:
                with client.stream('GET', url) as response:
                    if response.status_code != 200:
                        raise httpx.HTTPStatusError(
                            'status {0}'.format(response.status_code),
                            request=response.request, response=response)
                    written = 0
                    with path.open('wb') as handle:
                        for chunk in response.iter_bytes():
                            handle.write(chunk)
                            written += len(chunk)
            log('downloaded {0} {1:.1f}MB in {2:.1f}s'.format(
                url, written / 1048576.0, time.monotonic() - started))
            return path
        except (httpx.HTTPError, OSError) as error:
            last_error = error
            log('download failed {0} attempt {1} {2}'.format(url, attempt, error))
            if path.exists():
                path.unlink()
            if attempt < DOWNLOAD_ATTEMPTS:
                time.sleep(DOWNLOAD_GAP)
    raise RuntimeError('could not download {0}: {1}'.format(url, last_error))


def collect_top250(expected=250, workdir=None, minimum_votes=MINIMUM_VOTES, log=log):
    '''공식 데이터셋을 내려받아 Top 250 근사 목록을 만든다.

    작업 폴더를 주지 않으면 임시 폴더를 만들어 쓰고 끝나면 지운다.
    '''
    temporary = workdir is None
    if temporary:
        base = os.environ.get('RUNNER_TEMP') or '.'
        workdir = tempfile.mkdtemp(prefix='imdb-dataset-', dir=base)
    workdir = Path(workdir)
    try:
        ratings_path = download(RATINGS_URL, workdir / RATINGS_NAME, log=log)
        basics_path = download(BASICS_URL, workdir / BASICS_NAME, log=log)
        with gzip.open(ratings_path, 'rt', encoding='utf-8') as ratings_file:
            with gzip.open(basics_path, 'rt', encoding='utf-8') as basics_file:
                return build_top250(ratings_file, basics_file, expected, minimum_votes)
    finally:
        if temporary:
            shutil.rmtree(workdir, ignore_errors=True)
