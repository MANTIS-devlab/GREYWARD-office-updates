#!/usr/bin/env python3
"""Private X11 startup/listener check, not physical desktop acceptance."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import re
import importlib.util
import sys
import struct
from collections import Counter


def requests_frame(properties):
    """The X11 default is decorated. Motif's ALL bit reverses the other bits."""
    hints = next((p for p in properties.splitlines() if p.startswith('_MOTIF_WM_HINTS')), '')
    if 'not found' in hints or 'no such atom' in hints:
        return True
    try:
        flags, _, decorations, _, _ = [int(item.strip(), 0) for item in hints.split(' = ', 1)[1].split(',')]
    except (ValueError, IndexError):
        return False
    if not flags & 2:
        return True
    required = 8 | 32 | 64  # title, minimize, maximize
    return not (decorations & required) if decorations & 1 else decorations & required == required


def office_window(tree, app_id):
    """Ignore helper windows, single-pixel clients and unrelated desktops."""
    pattern = r'^\s*(0x[0-9a-fA-F]+)\s+.*\("[^"]*"\s+"'+re.escape(app_id)+r'"\)\s+(\d+)x(\d+)'
    for window, width, height in re.findall(pattern, tree, re.MULTILINE):
        if int(width) >= 320 and int(height) >= 200:
            return window
    return None


def rendered_palette(framebuffer, palette):
    """Read the fixed-depth, private Xvfb screen in memory. Keep no screenshot."""
    data = framebuffer.read_bytes()
    h = struct.unpack_from('>25I', data)
    start = h[0] + 12 * h[19]  # XWD header + colour table
    if (h[1:6] != (7, 2, 24, 1280, 800) or h[7] != 0 or h[11:13] != (32, 5120)
            or h[14:17] != (0xff0000, 0xff00, 0xff) or len(data) < start + 5120 * 800):
        raise ValueError('Unexpected Xvfb pixel format')
    # Large, flat application surfaces survive antialiasing and font changes.
    pixels = memoryview(data)[start:start + 5120 * 800].cast('I')
    counts = Counter(pixel & 0xffffff for pixel in pixels)
    for mode in ('dark', 'light'):
        colors = {int(value[1:], 16) for role, value in palette[mode].items() if role.startswith('surface.')}
        if sum(counts[c] for c in colors) >= len(pixels) // 50 and sum(counts[c] > 512 for c in colors) >= 2:
            return mode
    return None


def check(binary, output, app_id):
    with tempfile.TemporaryDirectory(prefix='office-gui-') as temporary:
        root = Path(temporary)
        env = dict(os.environ, HOME=str(root), DISPLAY=':99', XDG_RUNTIME_DIR=str(root),
                   XDG_CONFIG_HOME=str(root / 'config'), XDG_CACHE_HOME=str(root / 'cache'),
                   XDG_DATA_HOME=str(root / 'data'), XDG_STATE_HOME=str(root / 'state'),
                   LIBGL_ALWAYS_SOFTWARE='1')
        for key in list(env):
            if key.endswith('_CONTROL_PORT') or key in ('GH_TOKEN', 'GITHUB_TOKEN'):
                env.pop(key)
        x = subprocess.Popen(['Xvfb', ':99', '-screen', '0', '1280x800x24', '-nolisten', 'tcp', '-fbdir', str(root)],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        app = None
        palette = json.loads((Path(__file__).resolve().parents[1] / 'graphite.json').read_text())
        mode = None
        try:
            time.sleep(2)
            before = subprocess.check_output(['ss', '-H', '-lntu'], text=True)
            with (root / 'app.log').open('w') as log:
                app = subprocess.Popen([str(binary)], env=env, stdout=log, stderr=log)
                start = time.monotonic()
                while time.monotonic() - start < 30:
                    if app.poll() is not None:
                        raise ValueError('Ordinary GUI startup failed: ' + (root / 'app.log').read_text()[-2000:])
                    if subprocess.check_output(['ss', '-H', '-lntu'], text=True) != before:
                        raise ValueError('Ordinary startup opened a network listener')
                    windows = subprocess.check_output(['xwininfo', '-root', '-tree'], env=env, text=True)
                    window = office_window(windows, app_id)
                    if window and time.monotonic() - start >= 8:
                        properties = subprocess.check_output(['xprop', '-id', window, '_MOTIF_WM_HINTS'], env=env, text=True)
                        if not requests_frame(properties):
                            raise ValueError('Office window disabled native controls: ' + app_id)
                        mode = rendered_palette(root / 'Xvfb_screen0', palette)
                        if mode == 'dark':
                            break
                    time.sleep(.5)
                else:
                    raise ValueError(f'No fresh GREYWARD Graphite window within 30 seconds: {app_id} (saw {mode})')
        finally:
            if app:
                app.terminate()
                try: app.wait(timeout=10)
                except subprocess.TimeoutExpired: app.kill(); app.wait()
            x.terminate(); x.wait(timeout=10)
        output.write_text(json.dumps({'app_id': app_id, 'private_x11_startup': True, 'no_tcp_udp_listener': True,
                                      'native_titlebar_requested': True, 'rendered_palette': mode,
                                      'physical_input_verified': False}) + '\n')


def check_rpm(repo, rpm, slug, output):
    sys.path.insert(0, str(repo / 'packaging/greyward-office'))
    spec = importlib.util.spec_from_file_location('gui_office_inputs', repo / 'packaging/greyward-office/verify-inputs.py')
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    app = next(a for a in json.loads((repo / 'packaging/greyward-office/source.json').read_text())['applications'] if a['slug'] == slug)
    module.verify_header(rpm, app)
    with tempfile.TemporaryDirectory(prefix='office-packaged-gui-') as temporary:
        source = subprocess.Popen(['rpm2cpio', str(rpm)], stdout=subprocess.PIPE)
        try:
            subprocess.run(['cpio', '-id', '--quiet', '--no-absolute-filenames', '--no-preserve-owner'],
                           cwd=temporary, stdin=source.stdout, check=True)
        finally:
            source.stdout.close()
            if source.wait(): raise ValueError('Cannot read packaged GUI payload')
        check(Path(temporary) / 'usr/libexec/greyward-office' / app['upstream'], output, app['appId'])


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--binary', type=Path)
    p.add_argument('--rpm', type=Path);p.add_argument('--repo', type=Path);p.add_argument('--slug')
    p.add_argument('--output', type=Path, required=True)
    a = p.parse_args()
    if a.rpm:
        if not a.repo or a.slug not in ('writer','sheets','pdf','slides'):p.error('RPM GUI check needs trusted recipe and app')
        check_rpm(a.repo.resolve(),a.rpm.resolve(),a.slug,a.output)
    elif a.binary:
        apps = json.loads((Path(__file__).resolve().parents[1] / 'source.json').read_text())['applications']
        app = next(item for item in apps if item['upstream'] == a.binary.name or item['slug'] == a.slug)
        check(a.binary, a.output, app['appId'])
    else:p.error('Select --rpm or --binary')
