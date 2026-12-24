"""Read-only stable ArtCraft release discovery for the GREYWARD build pipeline.

Discovery is not installation authority. Only reviewed GREYWARD builds and the
signed DNF repository can supply installable updates to the operating system.
"""
import datetime as dt
import json
import os
import re
import urllib.error
import urllib.request

REPOSITORIES = frozenset(('wordcraft', 'gridcraft', 'pdfcraft', 'deckcraft'))
LIMIT = 2 * 1024 * 1024
TAG = re.compile(r'v(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\Z')


def request_json(repository, suffix):
    if repository not in REPOSITORIES or not re.fullmatch(r'releases(?:\?per_page=5&page=[1-4]|/latest|/tags/v[0-9.]+)', suffix):
        raise ValueError('Unapproved ArtCraft release endpoint')
    url = f'https://api.github.com/repos/storytold/{repository}/{suffix}'
    headers = {
        'Accept': 'application/vnd.github+json',
        'User-Agent': 'GREYWARD-Office-release-check',
        'X-GitHub-Api-Version': '2022-11-28',
    }

    def read(token=None):
        request = urllib.request.Request(url, headers=headers)
        if token:
            request.add_unredirected_header('Authorization', 'Bearer ' + token)
        with urllib.request.urlopen(request, timeout=20) as response:
            if response.geturl() != url:
                raise ValueError('Unexpected release API redirect')
            return response.read(LIMIT + 1)

    token = os.environ.get('OFFICE_RELEASE_READ_TOKEN')
    try:
        data = read(token)
    except urllib.error.HTTPError as error:
        if not token or error.code not in (401, 403, 404) or (error.headers or {}).get('X-RateLimit-Remaining') == '0':
            raise
        # A repository-scoped token can lack access to a public upstream.
        data = read()
    if len(data) > LIMIT:
        raise ValueError('Release metadata exceeds the bounded response limit')
    return json.loads(data)


def stable_release(value, repository, now=None):
    if repository not in REPOSITORIES or not isinstance(value, dict):
        raise ValueError('Invalid ArtCraft release metadata')
    if value.get('draft') is not False or value.get('prerelease') is not False:
        raise ValueError('Only published stable releases are eligible')
    match = TAG.fullmatch(str(value.get('tag_name', '')))
    if match is None:
        raise ValueError('Stable semantic release tag required')
    try:
        published = dt.datetime.fromisoformat(value['published_at'].replace('Z', '+00:00'))
    except (KeyError, TypeError, ValueError, AttributeError) as error:
        raise ValueError('Release publication time is unavailable') from error
    observed = now or dt.datetime.now(dt.timezone.utc)
    if published.tzinfo is None or published > observed + dt.timedelta(minutes=5):
        raise ValueError('Release publication time is invalid or in the future')
    tag = value['tag_name']
    expected = f'https://github.com/storytold/{repository}/releases/tag/{tag}'
    if value.get('html_url') != expected:
        raise ValueError('Release does not belong to the expected official repository')
    return {'tag': tag, 'version': tag[1:], 'published_at': published.isoformat(), 'url': expected}


def recent_entries(repository, fetch):
    # Nightlies have large asset inventories. Retain the 20-entry semantic
    # comparison without ever raising the per-response byte limit.
    for page in range(1, 5):
        values = fetch(repository, f'releases?per_page=5&page={page}')
        if not isinstance(values, list) or len(values) > 5:
            raise ValueError('Invalid release listing')
        yield from values
        if len(values) < 5:
            break


def latest_release(repository, fetch=request_json, now=None):
    releases = []
    for value in recent_entries(repository, fetch):
        if not isinstance(value, dict):
            raise ValueError('Invalid entry in the official release listing')
        # Preview and non-app tags are legitimate. A malformed published stable
        # entry must fail the check, not hide a potentially newer version.
        if value.get('draft') is True or value.get('prerelease') is True:
            continue
        if not TAG.fullmatch(str(value.get('tag_name', ''))):
            continue
        releases.append(stable_release(value, repository, now))
    if not releases:
        # A month of nightlies can bury the stable tag. Verify GitHub's
        # designated stable release under exactly the same provenance rules.
        return stable_release(fetch(repository, 'releases/latest'), repository, now)
    return max(releases, key=lambda item: tuple(map(int, item['version'].split('.'))))


def discover(manifest, fetch=request_json, now=None):
    result = {'schema': 'greyward.office-upstream-check/v1', 'applications': [], 'available': 0, 'unavailable': 0}
    for app in manifest['applications']:
        item = {'application': app['slug'], 'name': app['name'], 'source_version': app['version']}
        try:
            release = latest_release(app['upstream'], fetch, now)
            latest = tuple(map(int, release['version'].split('.')))
            pinned = tuple(map(int, app['version'].split('.')))
            if latest < pinned:
                raise ValueError('Official release listing is older than the reviewed source pin')
            newer = latest > pinned
            item.update(release, state='UPDATE_AVAILABLE' if newer else 'CURRENT')
            result['available'] += int(newer)
        except (OSError, ValueError) as error:
            item.update(state='UNAVAILABLE', reason=str(error)[:240])
            result['unavailable'] += 1
        result['applications'].append(item)
    return result
