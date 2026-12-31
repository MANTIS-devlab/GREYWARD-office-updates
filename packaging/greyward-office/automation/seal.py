"""Verify a candidate against trusted recipes before any signing credential use."""
import gzip
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import re
import shutil
import sys
import tarfile

from model import SLUGS, SHA, check_dependencies
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from resource_inputs import validate_record


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def reviewed_recipe(app, version):
    """Select the sole approved patch transition without editing published inputs."""
    if (app['slug'] == 'writer' and app['patch'] == 'patches/wordcraft.patch'
            and app['patchSha256'] == '4f79e765a40f7ba297b4394351ba9c7313239486a25cfb487272d73b086b1068'
            and version != app['version'] and tuple(map(int, version.split('.'))) >= (0, 21, 0)):
        return dict(app, patch='patches/wordcraft-desktop.patch',
                    patchSha256='6a515fb77802c509047b22feeb8ca02cf96abedf14a50c64a0a529187babfeb8',
                    adaptedInputs={**{k: v for k, v in app['adaptedInputs'].items()
                                      if k != 'crates/ui-egui/src/theme.rs'},
                                   'crates/ui-egui/src/theme/legacy.rs': None,
                                   'crates/ui-egui/src/os_window.rs': None})
    return app


def validate_candidate(base, value):
    if set(base) != set(value) or type(value.get('rpmRelease')) is not int or value['rpmRelease'] < base['rpmRelease']:
        raise ValueError('Invalid candidate generation/schema')
    for key in base:
        if key not in ('applications', 'rpmRelease', 'fonts') and base[key] != value[key]:
            raise ValueError('Candidate changed trusted recipe: ' + key)
    if len(value['applications']) != 4:
        raise ValueError('Incomplete candidate family')
    mutable = {'version', 'tag', 'commit', 'url', 'archive', 'sha256', 'cargoLockSha256', 'adaptedInputs', 'fontsWorkflowSource', 'noticeSha256', 'fontsCommit', 'languageData', 'resourceManifestSha256'}
    for record in value['fonts']:
        validate_record(record, 'craft-fonts')
        previous = next((r for r in base['fonts'] if r['commit'] == record['commit']), None)
        if previous and record != previous:
            raise ValueError('Published immutable font input changed')
    if len({r['commit'] for r in value['fonts']}) != len(value['fonts']):
        raise ValueError('Duplicate font resource')
    for old, new in zip(base['applications'], value['applications']):
        if not re.fullmatch(r'(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})', new['version']):
            raise ValueError('Invalid stable version')
        if tuple(map(int, new['version'].split('.'))) < tuple(map(int, old['version'].split('.'))):
            raise ValueError('Upstream downgrade')
        old = reviewed_recipe(old, new['version'])
        if (old['patch'] == 'patches/wordcraft-desktop.patch'
                and not new['adaptedInputs'].get('crates/ui-egui/src/os_window.rs')):
            raise ValueError('Missing Writer window identity source')
        if set(old) != set(new) or any(old[k] != new[k] for k in old if k not in mutable):
            raise ValueError('Candidate changed reviewed identity/patch/resources')
        if new['version'] == old['version'] and any(new.get(k) != old.get(k) for k in mutable):
            raise ValueError('Published immutable version inputs changed')
        commit = new['commit']
        if (not re.fullmatch(r'[a-f0-9]{40}', commit) or new['tag'] != 'v' + new['version']
                or new['url'] != f'https://codeload.github.com/storytold/{old["upstream"]}/tar.gz/{commit}'
                or new['archive'] != old['upstream'] + '-' + commit + '.tar.gz'
                or set(new['adaptedInputs']) != set(old['adaptedInputs'])
                or not all(isinstance(s, str) and SHA.fullmatch(s)
                           for s in [new['sha256'], new['cargoLockSha256'], new['noticeSha256']])
                or not all(s is None or isinstance(s, str) and SHA.fullmatch(s)
                           for s in new['adaptedInputs'].values())):
            raise ValueError('Candidate provenance/path drift')
        if new['version'] != old['version'] and new.get('fontsWorkflowSource'):
            if new['fontsWorkflowSource'].get('commit') != commit or not SHA.fullmatch(new['fontsWorkflowSource'].get('sha256', '')):
                raise ValueError('Font workflow provenance must refer to the captured release commit')
        if new.get('languageData'):
            validate_record(new['languageData'], 'craft-i18n')
            previous = old.get('languageData')
            if previous and previous['commit'] == new['languageData']['commit'] and previous != new['languageData']:
                raise ValueError('Published immutable language input changed')
        if new['fontsCommit'] not in {r['commit'] for r in value['fonts']}:
            raise ValueError('Missing declared font resource')
        if new.get('resourceManifestSha256') and not SHA.fullmatch(new['resourceManifestSha256']):
            raise ValueError('Invalid resource manifest digest')


def recipe_files(repo):
    """Explicit public component closure; never copy host output, Git or secrets."""
    office = ('artwork.py', 'build.py', 'build-all.py', 'channel.json', 'check-updates.py',
              'source.json', 'stage-channel.py', 'greyward-office.repo.in', 'migrate-associations.py',
              'office.spec.in', 'prepare.py', 'prepare-update.py', 'render-icons.py', 'repository.py',
              'upstream.py', 'verify-inputs.py', 'resource_inputs.py', 'vendor_inputs.py', 'licenses/CC-BY-SA-4.0.txt', 'licenses/README.md',
              'keys/RPM-GPG-KEY-greyward-office.gpg', 'patches/wordcraft.patch', 'patches/wordcraft-desktop.patch',
              'graphite.rs', 'graphite-colors.rs', 'graphite.json', 'patches/gridcraft.patch',
              'patches/pdfcraft.patch', 'patches/deckcraft.patch')
    automation = ('Containerfile', 'bootstrap.py', 'candidate.py', 'ci-build.sh', 'dependency-policy.json',
                  'dnf-check.py', 'github.py', 'gui-check.py', 'model.py', 'notice.py', 'office-app.yml', 'policy.json',
                  'release.py', 'seal.py', 'transfer.py', 'validation.yml', 'workflow.yml')
    paths = [repo / 'packaging/greyward-office' / name for name in office]
    paths += [repo / 'packaging/greyward-office/automation' / name for name in automation]
    paths += [repo / 'branding/source' / name for name in
              ['greyward-symbol.svg', 'greyward-wordmark.svg'] +
              ['greyward-' + slug + suffix + '.svg' for slug in SLUGS for suffix in ('', '-document')]]
    paths += [repo / name for name in ('tests/test_office_automation.py',
                                     'tests/test_office_upstream.py', 'tests/fixtures/office-roundtrip.py')]
    paths.append(repo / 'LICENSE')
    for p in paths:
        if p.is_symlink() or not p.is_file():
            raise ValueError('Missing/unsafe recipe source: ' + str(p))
    return sorted(paths)


def recipe_archive(repo, output):
    with output.open('xb') as stream, gzip.GzipFile(fileobj=stream, mode='wb', mtime=0, filename='') as gz:
        with tarfile.open(fileobj=gz, mode='w') as archive:
            for p in recipe_files(repo):
                data = p.read_bytes()
                info = tarfile.TarInfo(p.relative_to(repo).as_posix())
                info.size = len(data); info.mode = 0o644; info.mtime = 0
                archive.addfile(info, io.BytesIO(data))


def verify_family(repo, rpms):
    spec = importlib.util.spec_from_file_location('sealed_office_inputs', repo / 'packaging/greyward-office/verify-inputs.py')
    inputs = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(inputs)
    inputs.verify_rpms(repo, rpms)
    policy = json.loads((repo / 'packaging/greyward-office/automation/dependency-policy.json').read_text())
    for rpm in rpms:
        import subprocess
        name = subprocess.check_output(['rpm', '-qp', '--qf', '%{NAME}', str(rpm)], text=True).strip()
        records = json.loads(inputs.read_payload(rpm, 'usr/share/licenses/' + name + '/greyward-licenses/dependencies.json'))
        check_dependencies(policy, records)


def validate_evidence(app, kind, evidence):
    """Apply the same checks to both the build transfer and the signing input."""
    slug = app['slug']
    if not isinstance(evidence, dict):
        raise ValueError('Missing Office evidence for ' + slug)
    if kind == 'engine':
        results = evidence.get(slug)
        if set(evidence) != {slug} or not isinstance(results, dict) or not results or any(v is not True for v in results.values()):
            raise ValueError('Engine round trip did not pass for ' + slug)
    elif kind == 'gui':
        if (evidence.get('app_id') != app['appId'] or evidence.get('private_x11_startup') is not True
                or evidence.get('no_tcp_udp_listener') is not True):
            raise ValueError('Window identity, startup or listener check failed for ' + slug)
        if evidence.get('native_titlebar_requested') is not True or evidence.get('rendered_palette') not in ('dark', 'light'):
            raise ValueError('Native frame and Office colours were not verified for ' + slug)
    else:
        raise ValueError('Unknown Office evidence type')


def seal(repo, incoming, candidate, output):
    base = json.loads((repo / 'packaging/greyward-office/source.json').read_text())
    lock = json.loads(candidate.read_text())
    validate_candidate(base, lock)
    output.mkdir(parents=True, exist_ok=False)
    scratch = output / 'recipe'
    for source in recipe_files(repo):
        target = scratch / source.relative_to(repo); target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
    shutil.copyfile(candidate, scratch / 'packaging/greyward-office/source.json')
    binary, files = [], []
    for app in lock['applications']:
        slug = app['slug']
        for suffix in ('x86_64.rpm', 'src.rpm'):
            name = f'{app["package"]}-{app["version"]}-{lock["rpmRelease"]}.fc44.{suffix}'
            matches = list(incoming.rglob(name))
            if len(matches) != 1 or matches[0].is_symlink():
                raise ValueError('Missing/duplicate family RPM: ' + name)
            target = output / name; shutil.copyfile(matches[0], target); files.append(target)
            if suffix == 'x86_64.rpm': binary.append(target)
        for kind in ('engine', 'gui'):
            name = slug + '-' + kind + '.json'
            matches = list(incoming.rglob(name))
            if len(matches) != 1 or matches[0].is_symlink():
                raise ValueError('Missing native acceptance: ' + name)
            validate_evidence(app, kind, json.loads(matches[0].read_text()))
            target = output / name; shutil.copyfile(matches[0], target); files.append(target)
    verify_family(scratch, binary)
    target = output / 'source.json'; shutil.copyfile(candidate, target); files.append(target)
    recipe_archive(scratch, output / 'recipe.tar.gz'); files.append(output / 'recipe.tar.gz')
    inventory = {'schema': 'greyward.office-release/v1', 'generation': lock['rpmRelease'],
                 'versions': {a['slug']: a['version'] for a in lock['applications']},
                 'files': {p.name: digest(p) for p in sorted(files)}}
    import os
    inventory['builder'] = {'repository': os.environ.get('GITHUB_REPOSITORY'),
                            'run': os.environ.get('GITHUB_RUN_ID'), 'recipeCommit': os.environ.get('GITHUB_SHA')}
    (output / 'inventory.json').write_text(json.dumps(inventory, indent=2) + '\n')
    return inventory
