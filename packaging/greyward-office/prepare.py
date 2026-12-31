#!/usr/bin/env python3
"""Verify immutable Office inputs and apply exact, reviewed adaptations."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tarfile
import tomllib
import urllib.error
import urllib.request

from artwork import document_mime
from automation.model import exact_adaptations
from resource_inputs import validate_record, validate_fonts, declared_fonts, declared_language, brand_catalogs

# Byte-identical mirrors of the two reviewed upstream OCR inputs. The original
# attribution URLs/checksums remain unchanged. Never infer mirrors for another
# resource or accept replacement model weights when an origin is unavailable.
REVIEWED_INPUT_MIRRORS = {
    ('https://ocrs-models.s3-accelerate.amazonaws.com/text-detection.rten',
     'f15cfb56bd02c4bf478a20343986504a1f01e1665c2b3a0ad66340f054b1b5ca'):
        ('https://github.com/deeplabua/deepocr/releases/download/models-v1/text-detection.rten',),
    ('https://ocrs-models.s3-accelerate.amazonaws.com/text-recognition.rten',
     'e484866d4cce403175bd8d00b128feb08ab42e208de30e42cd9889d8f1735a6e'):
        ('https://github.com/deeplabua/deepocr/releases/download/models-v1/text-recognition.rten',),
}


def digest(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def verified_file(cache, item, filename):
    path = cache / filename
    if path.name != filename or '\\' in filename:
        raise ValueError('Input must be a plain filename')
    if not path.exists():
        temporary = path.with_suffix(path.suffix + '.part')
        urls = (item['url'], *REVIEWED_INPUT_MIRRORS.get((item['url'], item['sha256']), ()))
        last_error = None
        for url in urls:
            try:
                with urllib.request.urlopen(url, timeout=120) as remote, temporary.open('wb') as out:
                    shutil.copyfileobj(remote, out)
            except (urllib.error.URLError, TimeoutError, ConnectionError) as error:
                if isinstance(error, urllib.error.HTTPError):
                    error.close()
                temporary.unlink(missing_ok=True)
                last_error = error
                continue
            if digest(temporary) != item['sha256']:
                temporary.unlink()
                raise ValueError('Downloaded input digest mismatch: ' + filename)
            temporary.rename(path)
            if url != item['url']:
                print('Verified byte-identical input mirror: ' + filename + ' from ' + url)
            break
        else:
            raise RuntimeError('All reviewed input sources unavailable: ' + filename) from last_error
    if digest(path) != item['sha256']:
        raise ValueError('Input digest mismatch: ' + filename)
    return path


def extract(archive, destination, root_name):
    with tarfile.open(archive) as archive_file:
        for member in archive_file.getmembers():
            parts = Path(member.name).parts
            if not parts or parts[0] != root_name or member.issym() or member.islnk():
                raise ValueError('Unexpected archive member: ' + member.name)
        archive_file.extractall(destination, filter='data')
    return destination / root_name


def install_graphite(office, tree, app):
    """Embed a standard Craft theme. Resolve app overrides before the desktop
    app ID can influence them. Source documents keep their own palettes.
    """
    palette = json.loads((office / 'graphite.json').read_text())
    variants = palette.pop('apps')[app['upstream']]
    for mode in ('light', 'dark'):
        palette[mode].update(variants[mode])
    ui = tree / 'crates/ui-egui/src'
    (ui / 'greyward-theme.json').write_text(json.dumps(palette, indent=2) + '\n')
    shutil.copyfile(office / 'graphite.rs', ui / 'greyward-theme.rs')
    if app['slug'] in ('writer', 'sheets', 'slides'):
        shutil.copyfile(office / 'graphite-colors.rs', ui / 'greyward-colors.rs')


def prepare(repo, cache, output, slug):
    manifest = json.loads((repo / 'packaging/greyward-office/source.json').read_text())
    app = next(a for a in manifest['applications'] if a['slug'] == slug)
    for name, expected in manifest['integrationSources'].items():
        if digest(repo / name) != expected:
            raise ValueError('Unreviewed integration source: ' + name)
    if output.exists():
        raise ValueError('Use a fresh output directory')
    cache.mkdir(parents=True, exist_ok=True)
    output.mkdir(parents=True)
    source = verified_file(cache, app, app['archive'])
    tree = extract(source, output, app['upstream'] + '-' + app['commit'])
    if digest(tree / 'Cargo.lock') != app['cargoLockSha256']:
        raise ValueError('Cargo.lock drift')
    if digest(tree / 'NOTICE') != app['noticeSha256']:
        raise ValueError('Upstream notice drift')
    original = {}
    for name, expected in app['adaptedInputs'].items():
        path = tree / name
        if (digest(path) if path.exists() else None) != expected:
            raise ValueError('Adaptation input drift: ' + name)
        original[name] = path.read_bytes() if expected is not None else None
    patch = repo / 'packaging/greyward-office' / app['patch']
    if digest(patch) != app['patchSha256']:
        raise ValueError('Unreviewed adaptation')
    skipped = []
    adapted = exact_adaptations(patch.read_bytes(), original, skipped)
    for name, data in adapted.items():
        (tree / name).write_bytes(data)
    if skipped:
        print(json.dumps({'application': slug, 'skippedPresentation': skipped}), flush=True)
    if app.get('mimeSource') and digest(tree / app['mimeSource']) != app['mimeSha256']:
        raise ValueError('MIME definition drift')
    fonts = next(f for f in manifest['fonts'] if f['commit'] == app['fontsCommit'])
    validate_record(fonts, 'craft-fonts')
    if declared_fonts(tree) != app['fontsCommit']:
        raise ValueError('Font input differs from the upstream release declaration')
    font_archive = verified_file(cache, fonts, fonts['file'])
    font_tree = extract(font_archive, tree, 'craft-fonts-' + fonts['commit'])
    font_tree.rename(tree / 'greyward-fonts')
    validate_fonts(tree / 'greyward-fonts')
    language_data = app.get('languageData')
    if declared_language(tree) != (language_data or {}).get('commit'):
        raise ValueError('Language input differs from the upstream release declaration')
    if language_data:
        validate_record(language_data, 'craft-i18n')
        language_archive = verified_file(cache, language_data, language_data['file'])
        language_tree = extract(language_archive, tree, 'craft-i18n-' + language_data['commit'])
        language_tree.rename(tree / 'greyward-language')
        original = {'writer': 'WordCraft', 'pdf': 'PdfCraft', 'sheets': 'GridCraft', 'slides': 'DeckCraft'}[slug]
        brand_catalogs(tree / 'greyward-language', original, app['name'])
    if app.get('runtimeResources'):
        attribution = tree / 'ATTRIBUTION.toml'
        if digest(attribution) != app['resourceManifestSha256']:
            raise ValueError('Upstream runtime resource manifest drift')
        declared = [f for f in tomllib.loads(attribution.read_text())['fetched'] if f['kind'] == 'model']
        if declared != app['runtimeResources']:
            raise ValueError('Runtime resource selection differs from upstream')
        resources = tree / 'greyward-models'
        resources.mkdir()
        for item in declared:
            shutil.copyfile(verified_file(cache, item, item['file']), resources / item['file'])
            license_name = item['file'] + '.LICENCE.txt'
            license_source = repo / 'packaging/greyward-office/licenses' / (item['licence'] + '.txt')
            if digest(license_source) != item['licence_sha256']:
                raise ValueError('Bundled runtime resource license differs from upstream pin')
            shutil.copyfile(license_source, resources / license_name)
        (resources / 'ATTRIBUTION.json').write_text(json.dumps(declared, indent=2) + '\n')
    install_graphite(repo / 'packaging/greyward-office', tree, app)
    icon = repo / 'branding/source' / ('greyward-' + slug + '.svg')
    if digest(icon) != app['iconSha256']:
        raise ValueError('Unreviewed icon')
    assets = tree / 'greyward-branding'
    assets.mkdir()
    shutil.copyfile(icon, assets / 'application.svg')
    document_icon = repo / 'branding/source' / ('greyward-' + slug + '-document.svg')
    if digest(document_icon) != app['documentIconSha256']:
        raise ValueError('Unreviewed document icon')
    shutil.copyfile(document_icon, assets / 'document.svg')
    upstream_mime = (tree / app['mimeSource']).read_bytes() if app.get('mimeSource') else None
    if upstream_mime is not None:
        # Retain the original, hash-locked detection rules for payload validation.
        (assets / 'upstream-mime.xml').write_bytes(upstream_mime)
    (assets / 'document-mime.xml').write_bytes(document_mime(app, upstream_mime))
    for name in ('greyward-symbol.svg', 'greyward-wordmark.svg'):
        original = repo / 'branding/source' / name
        expected = manifest['brandSources'][name]
        if digest(original) != expected:
            raise ValueError('Brand source drift: ' + name)
        shutil.copyfile(original, assets / name)
    for size in (16, 24, 32, 48, 64, 128, 256, 512):
        subprocess.run(['rsvg-convert', '-w', str(size), '-h', str(size), '-o',
                        str(assets / f'{size}.png'), str(icon)], check=True)
    # Upstream dialogs can move independently of their embedded assets.
    # Replace the marks at their source paths so presentation drift cannot
    # embed an ArtCraft logo in a modified distribution build.
    brand = tree / 'docs/brand'
    for kind, asset in (('logo', 'greyward-wordmark.svg'), ('mark', 'greyward-symbol.svg')):
        for path in sorted(brand.glob('artcraft-' + kind + '*')):
            if path.suffix == '.svg':
                shutil.copyfile(assets / asset, path)
            elif path.suffix == '.png':
                subprocess.run(['rsvg-convert', '-o', str(path), str(assets / asset)], check=True)
    embedded = tree / 'assets/app-icon/hicolor/256x256/apps' / ('ai.storyteller.' + app['upstream'] + '.png')
    shutil.copyfile(assets / '256.png', embedded)
    about_icon = tree / 'assets/app-icon/hicolor/128x128/apps' / ('ai.storyteller.' + app['upstream'] + '.png')
    svg_mark = tree / 'assets/app-icon' / (app['upstream'] + '-mark.svg')
    if svg_mark.is_file():
        shutil.copyfile(icon, svg_mark)
    if about_icon.exists():
        shutil.copyfile(assets / '128.png', about_icon)
    receipt = {'schema': 'greyward.office-build/v1', 'application': app,
               'sourceManifestSha256': digest(repo / 'packaging/greyward-office/source.json'),
               'fonts': fonts, 'toolchain': manifest['toolchain'],
               'brandSources': manifest['brandSources'],
               'integrationSources': manifest['integrationSources']}
    (tree / 'greyward-provenance.json').write_text(json.dumps(receipt, indent=2) + '\n')
    return tree, app, manifest


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repo', type=Path, required=True)
    parser.add_argument('--cache', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('application', choices=('writer', 'sheets', 'pdf', 'slides'))
    args = parser.parse_args()
    print(prepare(args.repo.resolve(), args.cache.resolve(), args.output.resolve(), args.application)[0])
