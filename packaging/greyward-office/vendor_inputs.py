"""Prepare locked Cargo inputs for an offline RPM build.

Cargo vendor omits [[patch.unused]] packages. Leaving their declarations makes
later offline metadata/builds try to find those absent packages in the vendor
directory. The resolved package graph stays byte-for-byte equivalent as TOML
data; original upstream manifests remain in the source RPM.
"""
import copy
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import tomllib


def prune_unused(tree):
    manifest_path, lock_path = tree / 'Cargo.toml', tree / 'Cargo.lock'
    manifest_raw, lock_raw = manifest_path.read_bytes(), lock_path.read_bytes()
    manifest_text = manifest_raw.decode().replace('\r\n', '\n')
    lock_text = lock_raw.decode().replace('\r\n', '\n')
    manifest, lock = tomllib.loads(manifest_text), tomllib.loads(lock_text)
    unused = lock.get('patch', {}).get('unused', [])
    if not unused:
        return {'removed': []}
    active = {p['name'] for p in lock['package']}
    entries = manifest.get('patch', {}).get('crates-io', {})
    remove = {}
    for item in unused:
        candidates = [(alias, value) for alias, value in entries.items()
                      if isinstance(value, dict) and value.get('package', alias) == item['name']]
        if len(candidates) != 1 or item['name'] in active:
            raise ValueError('Unused patch cannot be proven outside the active graph')
        alias, value = candidates[0]
        revision = value.get('rev', '')
        expected = 'git+' + value.get('git', '') + '?rev=' + revision + '#' + revision
        if not re.fullmatch(r'[a-f0-9]{40}', revision) or item.get('source') != expected:
            raise ValueError('Unused patch is not pinned to its locked Git revision')
        remove[alias] = item
    expected_manifest = copy.deepcopy(manifest)
    for alias in remove:
        del expected_manifest['patch']['crates-io'][alias]
    lines, section, counts = [], None, {alias: 0 for alias in remove}
    for line in manifest_text.splitlines(True):
        if line.lstrip().startswith('['):
            section = line.strip()
        alias = next((name for name in remove if re.match(r'^' + re.escape(name) + r'\s*=', line)), None)
        if section == '[patch.crates-io]' and alias:
            if not re.fullmatch(r'[^=]+\s*=\s*\{[^\n]+\}\s*(?:#[^\n]*)?\n?', line):
                raise ValueError('Unsupported multiline unused patch declaration')
            counts[alias] += 1
        else:
            lines.append(line)
    new_manifest = ''.join(lines)
    if any(count != 1 for count in counts.values()) or tomllib.loads(new_manifest) != expected_manifest:
        raise ValueError('Cargo manifest change exceeded unused patch declarations')
    blocks = re.compile(r'^\[\[patch\.unused\]\]\n.*?(?=^\[|\Z)', re.MULTILINE | re.DOTALL)
    removed = []
    def drop(match):
        value = tomllib.loads(match[0])['patch']['unused']
        if len(value) != 1 or value[0] not in unused:
            raise ValueError('Unexpected unused lock entry')
        removed.extend(value)
        return ''
    new_lock = blocks.sub(drop, lock_text)
    expected_lock = copy.deepcopy(lock)
    expected_lock.pop('patch')
    if len(removed) != len(unused) or tomllib.loads(new_lock) != expected_lock:
        raise ValueError('Resolved Cargo package graph changed')
    backup = tree / 'greyward-cargo-upstream'
    backup.mkdir(exist_ok=False)
    (backup / 'Cargo.toml').write_bytes(manifest_raw)
    (backup / 'Cargo.lock').write_bytes(lock_raw)
    manifest_path.write_text(new_manifest, encoding='utf-8', newline='\n')
    lock_path.write_text(new_lock, encoding='utf-8', newline='\n')
    result = {'removed': removed,
              'upstreamManifestSha256': hashlib.sha256(manifest_raw).hexdigest(),
              'upstreamLockSha256': hashlib.sha256(lock_raw).hexdigest(),
              'preparedManifestSha256': hashlib.sha256(manifest_path.read_bytes()).hexdigest(),
              'preparedLockSha256': hashlib.sha256(lock_path.read_bytes()).hexdigest()}
    (backup / 'preparation.json').write_text(json.dumps(result, indent=2) + '\n')
    return result


def needs_locked_cache(lock_path):
    """Use complete Git trees when directory vendoring would lose inputs."""
    seen = {}
    for package in tomllib.loads(lock_path.read_text(encoding='utf-8'))['package']:
        if source := package.get('source'):
            # The Rust wrapper builds ../../src/harfbuzz-subset.cc and needs
            # the parent repository's COPYING in the RPM notice inventory.
            if package['name'] == 'harfbuzz-subset-sys' and source.startswith('git+'):
                return True
            identity = (package['name'], package['version'])
            if seen.setdefault(identity, source) != source:
                return True
    return False


def copy_locked_git_objects(lock_path, fetched, destination, env):
    packages = tomllib.loads(lock_path.read_text(encoding='utf-8'))['package']
    revisions = {p['source'].rpartition('#')[2] for p in packages if p.get('source', '').startswith('git+')}
    if not revisions:
        return
    if any(not re.fullmatch(r'[0-9a-f]{40}', rev) for rev in revisions):
        raise ValueError('Offline Git inputs must be locked to full commit IDs')
    destination.mkdir(parents=True)
    found = set()
    for bare in sorted(fetched.iterdir()):
        if not bare.is_dir() or bare.is_symlink():
            raise ValueError('Unexpected entry in fetched Cargo Git cache')
        selected = [rev for rev in sorted(revisions) if subprocess.run(
            ['git', '--git-dir', str(bare), 'cat-file', '-e', rev + '^{commit}'],
            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0]
        if not selected:
            continue
        compact = destination / bare.name
        subprocess.run(['git', 'init', '--bare', '--quiet', '--template=', str(compact)], env=env, check=True)
        # A local shallow fetch preserves each exact commit and its complete
        # tree while leaving unrelated history out of the signed source RPM.
        subprocess.run(['git', '--git-dir', str(compact), 'fetch', '--depth=1', '--quiet',
                        '--no-tags', '--no-recurse-submodules', bare.as_uri(),
                        *[f'+{rev}:refs/commit/{rev}' for rev in selected]], env=env, check=True)
        found.update(selected)
    if found != revisions:
        raise ValueError('Missing locked Git commits in offline Cargo cache')


def fetch_offline_cache(tree, env):
    """Preserve native source namespaces when Cargo cannot make a directory vendor."""
    destination = tree / 'greyward-cargo-home'
    destination.mkdir()
    with tempfile.TemporaryDirectory(dir=tree.parent, prefix='office-cargo-') as scratch:
        subprocess.run(['cargo', 'fetch', '--locked'], cwd=tree, check=True,
                       env={**env, 'CARGO_HOME': scratch})
        fetched = Path(scratch)
        # Ship the registry archives/index and bare Git objects. Cargo recreates
        # the unpacked sources using the original lock, even with no network.
        for path in ('registry/cache', 'registry/index'):
            source = fetched / path
            if source.is_dir():
                target = destination / path
                target.parent.mkdir(exist_ok=True)
                shutil.copytree(source, target, symlinks=True)
        copy_locked_git_objects(tree / 'Cargo.lock', fetched / 'git/db', destination / 'git/db', env)
    return destination


def seal_offline_cache(destination):
    """Keep archived inputs only, after scanning the expanded license files."""
    for path in ('registry/src', 'git/checkouts'):
        expanded = destination / path
        if expanded.is_dir():
            shutil.rmtree(expanded)
    for path in ('.package-cache', '.package-cache-mutate', '.global-cache',
                 '.global-cache-shm', '.global-cache-wal', 'registry/CACHEDIR.TAG', 'git/CACHEDIR.TAG'):
        (destination / path).unlink(missing_ok=True)
    receipts = {}
    for path in sorted(destination.rglob('*')):
        if path.is_symlink():
            raise ValueError('Unexpected symlink in locked Cargo cache: ' + str(path.relative_to(destination)))
        if path.is_file():
            with path.open('rb') as stream:
                receipts[path.relative_to(destination).as_posix()] = hashlib.file_digest(stream, 'sha256').hexdigest()
    if not receipts:
        raise ValueError('Locked Cargo cache is empty')
    return receipts
