import copy
import io
import datetime as dt
import importlib.util
import json
from pathlib import Path
import sys
import unittest
import tempfile
import hashlib
import urllib.error
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
AUTOMATION = ROOT / 'packaging/greyward-office/automation'
sys.path.insert(0, str(AUTOMATION))
import model


class WriterIntegrationTests(unittest.TestCase):
    def test_discovery_cannot_switch_tags_before_resolution(self):
        import candidate
        manifest = {'applications': [{'slug': 'writer', 'upstream': 'wordcraft'}]}
        report = {'applications': [{'application': 'writer', 'tag': 'v1.2.3', 'published_at': 'a'}],
                  'unavailable': 0}
        with tempfile.TemporaryDirectory() as t, patch.object(candidate, 'validate_sources', return_value=manifest), \
                patch.object(candidate, 'discover', return_value=report), patch.object(candidate, 'request_json'), \
                patch.object(candidate, 'stable_release', return_value={'tag': 'v1.2.4', 'published_at': 'a'}), \
                patch.object(candidate, 'resolve') as resolve:
            with self.assertRaisesRegex(ValueError, 'changed during discovery'):
                candidate.prepare_family(ROOT, Path(t)/'cache', Path(t)/'output')
            resolve.assert_not_called()

    def test_writer_tracks_system_theme_without_rewriting_preference_tests(self):
        import seal
        base = json.loads((AUTOMATION.parent / "source.json").read_text())
        writer = next(a for a in base["applications"] if a["slug"] == "writer")
        recipe = seal.reviewed_recipe(writer, "0.21.0")
        patch = AUTOMATION.parent / recipe["patch"]
        self.assertEqual(seal.digest(patch), recipe["patchSha256"])
        text = patch.read_text()
        changed = [line[1:] for line in text.splitlines()
                   if line.startswith(("+", "-")) and not line.startswith(("+++", "---"))]
        self.assertFalse(any("#[default]" in line or "Appearance::" in line for line in changed))
        self.assertIn("title_bar: ink(c.surface.chrome)", text)
        self.assertIn("crate::greyward::apply(env)", text)
        self.assertIn("crates/ui-egui/src/os_window.rs", recipe["adaptedInputs"])
        targets = {line.split()[2][2:] for line in text.splitlines() if line.startswith("diff --git ")}
        self.assertEqual(targets, set(recipe["adaptedInputs"]))
        self.assertIn("crates/ui-egui/src/theme/legacy.rs", targets)
        self.assertNotIn("crates/ui-egui/src/theme.rs", targets)


class GraphiteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import candidate
        from seal import recipe_files
        cls.office = AUTOMATION.parent
        cls.inputs = candidate.validate_sources(ROOT)
        cls.files = set(recipe_files(ROOT))
        spec = importlib.util.spec_from_file_location('office_gui', AUTOMATION / 'gui-check.py')
        cls.gui = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.gui)

    def test_graphite_is_pinned_and_embedded_for_each_runtime(self):
        from prepare import install_graphite
        palette = json.loads((self.office / 'graphite.json').read_text())
        for file in ('graphite.rs', 'graphite-colors.rs', 'graphite.json'):
            self.assertIn(self.office / file, self.files)
            self.assertIn('packaging/greyward-office/' + file, self.inputs['integrationSources'])
        for app in self.inputs['applications']:
            with self.subTest(slug=app['slug']), tempfile.TemporaryDirectory() as work:
                ui = Path(work) / 'crates/ui-egui/src'
                ui.mkdir(parents=True)
                install_graphite(self.office, Path(work), app)
                data = json.loads((ui / 'greyward-theme.json').read_text())
                self.assertNotIn('apps', data)
                self.assertEqual(data['variants'], 'both')
                for mode in ('dark', 'light'):
                    self.assertEqual(data[mode]['surface.panel'], palette[mode]['surface.panel'])
                    self.assertEqual(data[mode]['accent.solid'], palette['apps'][app['upstream']][mode]['accent.solid'])
                self.assertEqual((ui / 'greyward-colors.rs').exists(), app['slug'] != 'pdf')
                patch_text = (self.office / app['patch']).read_text()
                self.assertIn('include!("greyward-theme.rs")', patch_text)
                self.assertEqual('include!("greyward-colors.rs")' in patch_text, app['slug'] != 'pdf')
                # A drifting root hook must stop promotion, never turn into a cosmetic skip.
                for part in patch_text.split('@@ -')[1:]:
                    if any(s in part for s in ('greyward::apply(', 'include!("greyward-', 'app.window_controls = false',
                                               'let requires_native_frame = cfg!', 'greyward-security-center-route')):
                        self.assertNotIn('[greyward-presentation]', part.splitlines()[0])

    def test_window_probe_ignores_helpers_and_undecorated_clients(self):
        app = 'systems.mantis.greyward.Sheets'
        helper = '  0x10 "helper": ("" "' + app + '")  1x1+0+0'
        tree = helper + '\n  0x25 "Budget": ("" "' + app + '")  1200x720+0+0'
        self.assertIsNone(self.gui.office_window(helper, app))
        self.assertIsNone(self.gui.office_window(tree, 'systems.mantis.greyward.PDF'))
        self.assertEqual(self.gui.office_window(tree, app), '0x25')
        motif = '_MOTIF_WM_HINTS(_MOTIF_WM_HINTS) = 0x2, 0x0, {}, 0x0, 0x0'
        for bits, expected in ((0, False), (1, True), (8, False), (9, False), (104, True)):
            self.assertEqual(self.gui.requests_frame(motif.format(hex(bits))), expected)
        self.assertTrue(self.gui.requests_frame('_MOTIF_WM_HINTS:  not found.'))
        self.assertFalse(self.gui.requests_frame('_MOTIF_WM_HINTS: invalid'))
        self.assertFalse(self.gui.requests_frame(''))

    def test_wrong_window_and_old_probes_cannot_reach_the_signer(self):
        from seal import validate_evidence
        app = self.inputs['applications'][0]
        record = dict(app_id=app['appId'], private_x11_startup=True, no_tcp_udp_listener=True,
                      native_titlebar_requested=True, rendered_palette='dark')
        validate_evidence(app, 'gui', record)
        for key in record:
            with self.subTest(key=key), self.assertRaises(ValueError):
                validate_evidence(app, 'gui', {k: v for k, v in record.items() if k != key})
        for change in (dict(app_id='other'), dict(native_titlebar_requested=False),
                       dict(rendered_palette='light'), dict(rendered_palette='upstream')):
            with self.subTest(change=change), self.assertRaises(ValueError):
                validate_evidence(app, 'gui', {**record, **change})

    def test_framebuffer_must_contain_multiple_office_surfaces(self):
        import struct
        palette = json.loads((self.office / 'graphite.json').read_text())
        h = [100, 7, 2, 24, 1280, 800, 0, 0, 32, 0, 32, 32, 5120, 4, 0xff0000, 0xff00, 0xff] + [0] * 8
        header = struct.pack('>25I', *h)
        with tempfile.TemporaryDirectory() as work:
            fb = Path(work) / 'screen'
            fb.write_bytes(header + bytes(5120 * 800))
            self.assertIsNone(self.gui.rendered_palette(fb, palette))
            for mode in ('dark', 'light'):
                values = [int(palette[mode][name][1:], 16) for name in ('surface.panel', 'surface.background')]
                fb.write_bytes(header + struct.pack('<II', *values) * (640 * 800))
                self.assertEqual(self.gui.rendered_palette(fb, palette), mode)
            fb.write_bytes(header)
            with self.assertRaises(ValueError):
                self.gui.rendered_palette(fb, palette)


class CadenceTests(unittest.TestCase):
    def setUp(self):
        self.policy = json.loads((AUTOMATION / 'policy.json').read_text())
        self.policy['enabled'] = True
        self.state = model.new_state('2026-01-28T03:23:00Z')
        self.start = model.instant(self.state['epoch'])

    def test_initial_disabled_and_before_epoch(self):
        self.assertTrue(model.decision(self.policy, self.state, self.start)['due'])
        self.policy['enabled'] = False
        self.assertFalse(model.decision(self.policy, self.state, self.start, force=True)['due'])
        self.policy['enabled'] = True
        self.assertFalse(model.decision(self.policy, self.state, self.start - dt.timedelta(seconds=1))['due'])

    def test_elapsed_six_days_crosses_month_without_reset(self):
        self.state['completedCycle'] = 0
        self.assertFalse(model.decision(self.policy, self.state, self.start + dt.timedelta(hours=143, minutes=59))['due'])
        decision = model.decision(self.policy, self.state, self.start + dt.timedelta(hours=144))
        self.assertTrue(decision['due'])
        self.assertEqual(decision['cycle'], 1)

    def test_repaired_recipe_gets_one_immediate_attempt(self):
        import release
        from unittest.mock import Mock
        now = self.start + dt.timedelta(hours=1)
        self.state['lastAttempt'] = model.timestamp(now)
        api = Mock()
        with patch.object(release, 'load_policy', return_value=self.policy), \
                patch.object(release, 'load_state', return_value=self.state), \
                patch.object(release, 'clean', return_value=(self.state, [])), \
                patch.object(release, 'expire_ci_storage'), patch.object(release, 'check_certificate'), \
                patch.dict(release.os.environ, {'GITHUB_RUN_ID': '123'}):
            self.assertTrue(release.gate(ROOT, api, now)['due'])
            self.assertEqual(release.gate(ROOT, api, now)['reason'], 'retry-backoff')
        api.commit.assert_called_once()

    def test_only_a_changed_build_input_retries_an_unfinished_cycle(self):
        import release
        from unittest.mock import Mock
        now = self.start + dt.timedelta(hours=1)
        lock_hash = release.digest(AUTOMATION.parent / 'source.json')
        self.state.update(lastAttempt=model.timestamp(now), attemptCycle=0,
                          attemptSourceManifestSha256=lock_hash, attemptRecipeSha256='0' * 64)
        api = Mock()
        with patch.object(release, 'load_policy', return_value=self.policy), \
                patch.object(release, 'load_state', return_value=self.state), \
                patch.object(release, 'clean', return_value=(self.state, [])), \
                patch.object(release, 'expire_ci_storage'), patch.object(release, 'check_certificate'), \
                patch.dict(release.os.environ, {'GITHUB_RUN_ID': '123'}):
            self.assertTrue(release.gate(ROOT, api, now)['due'])
            self.assertEqual(release.gate(ROOT, api, now)['reason'], 'retry-backoff')
            self.state.update(completedCycle=0, attemptRecipeSha256='1' * 64)
            self.assertEqual(release.gate(ROOT, api, now)['reason'], 'not-due')
        api.commit.assert_called_once()

    def test_outage_catches_up_once_without_replaying_old_cycles(self):
        self.state['completedCycle'] = 0
        decision = model.decision(self.policy, self.state, self.start + dt.timedelta(days=31))
        self.assertEqual(decision['cycle'], 5)
        self.state['completedCycle'] = 5
        self.assertFalse(model.decision(self.policy, self.state, self.start + dt.timedelta(days=31))['due'])

    def test_failed_attempt_daily_backoff_does_not_complete_cycle(self):
        self.state['lastAttempt'] = model.timestamp(self.start)
        self.assertFalse(model.decision(self.policy, self.state, self.start + dt.timedelta(hours=23))['due'])
        self.assertTrue(model.decision(self.policy, self.state, self.start + dt.timedelta(hours=24))['due'])
        self.assertEqual(self.state['completedCycle'], -1)

    def test_policy_cannot_change_scope_or_disable_safety(self):
        for key, value in [('repository', 'other/repo'), ('keepGenerations', 0), ('graceHours', 0)]:
            altered = dict(self.policy, **{key: value})
            with self.assertRaises(ValueError): model.validate_policy(altered)


def generation(number, when='2026-01-01T00:00:00Z'):
    return {'generation': number, 'tag': f'office-f44-x86_64-g{number}', 'releaseId': number + 100,
            'tagCommit': 'f' * 40, 'publishedAt': when, 'inventorySha256': str(number % 10) * 64}


class RetentionTests(CadenceTests):
    def populated(self, count):
        state = self.state
        for i in range(1, count + 1):
            state = model.promote(self.policy, state, generation(i), i, self.start)
            state['channelVerified'] = state['current']
        return state

    def test_fourth_promotion_withdraws_only_oldest(self):
        state = self.populated(4)
        self.assertEqual([g['generation'] for g in model.active(state)], [4, 3, 2])
        self.assertIsNotNone(state['generations'][0]['withdrawnAt'])
        self.assertEqual(self.state['generations'], [])  # Pure operation.
        self.assertEqual(model.decision(self.policy, state, self.start, force=True)['reason'], 'cleanup-pending')

    def test_cleanup_never_touches_unrelated_releases_or_current(self):
        state = self.populated(4)
        releases = [{'id': g['releaseId'], 'tag_name': g['tag'], 'draft': False} for g in state['generations']]
        releases.append({'id': 500, 'tag_name': '0.5.2-Sophon', 'draft': False})
        self.assertEqual(model.cleanup_plan(self.policy, state, releases, self.start + dt.timedelta(hours=47)), [])
        plan = model.cleanup_plan(self.policy, state, releases, self.start + dt.timedelta(hours=48))
        self.assertEqual(plan, [{'releaseId': 101, 'tag': 'office-f44-x86_64-g1', 'tagCommit': 'f' * 40, 'releaseExists': True}])

    def test_release_identity_drift_fails_closed(self):
        state = self.populated(4)
        with self.assertRaises(ValueError):
            model.cleanup_plan(self.policy, state, [{'id': 101, 'tag_name': 'OS-release'}], self.start + dt.timedelta(days=3))

    def test_interrupted_delete_can_resume_with_release_already_gone(self):
        plan = model.cleanup_plan(self.policy, self.populated(4), [], self.start + dt.timedelta(days=3))
        self.assertEqual(plan[0]['releaseExists'], False)

    def test_duplicate_and_mutated_generations_rejected(self):
        state = self.populated(3)
        self.assertEqual(model.promote(self.policy, state, generation(3), 3, self.start), state)
        with self.assertRaises(ValueError):
            model.promote(self.policy, state, dict(generation(3), inventorySha256='a' * 64), 3, self.start)
        with self.assertRaises(ValueError):
            model.promote(self.policy, self.populated(4), generation(5), 5, self.start)
        bad = copy.deepcopy(state); bad['generations'][0]['tag'] = '0.5.2-Sophon'
        with self.assertRaises(ValueError): model.validate_state(bad)


class CompatibilityTests(unittest.TestCase):
    PATCH = b'diff --git a/src/main.rs b/src/main.rs\nindex 111..222 100644\n--- a/src/main.rs\n+++ b/src/main.rs\n@@ -1,3 +1,3 @@\n fn main() {\n-    title("ArtCraft");\n+    title("GREYWARD");\n }\n'
    ORIGINAL = b'fn main() {\n    title("ArtCraft");\n}\n'

    def test_unchanged_and_offset_only_context_remain_exact(self):
        for prefix in (b'', b'// new upstream feature elsewhere\n'):
            result = model.exact_adaptations(self.PATCH, {'src/main.rs': prefix + self.ORIGINAL})
            self.assertEqual(result['src/main.rs'], prefix + self.ORIGINAL.replace(b'ArtCraft', b'GREYWARD'))

    def test_changed_or_ambiguous_edit_blocks(self):
        for value in (self.ORIGINAL.replace(b'ArtCraft', b'NewTitle'), self.ORIGINAL * 2):
            with self.assertRaises(ValueError): model.exact_adaptations(self.PATCH, {'src/main.rs': value})

    def test_presentation_drift_does_not_skip_other_required_edits(self):
        display = self.PATCH.replace(b'@@\n', b'@@ [greyward-presentation]\n')
        required = self.PATCH.replace(b'src/main.rs', b'src/launch.rs')
        skipped = []
        result = model.exact_adaptations(display + required, {'src/main.rs': None, 'src/launch.rs': self.ORIGINAL}, skipped)
        self.assertEqual(result, {'src/launch.rs': self.ORIGINAL.replace(b'ArtCraft', b'GREYWARD')})
        self.assertEqual(skipped, [{'path': 'src/main.rs', 'line': 1, 'reason': 'Missing adaptation file'}])
        with self.assertRaisesRegex(ValueError, 'Missing adaptation file.*launch.rs'):
            model.exact_adaptations(display + required, {'src/main.rs': None, 'src/launch.rs': None})

    def test_ambiguous_presentation_keeps_upstream_without_guessing(self):
        patch = self.PATCH.replace(b'@@\n', b'@@ [greyward-presentation]\n')
        upstream = self.ORIGINAL * 2
        skipped = []
        result = model.exact_adaptations(patch, {'src/main.rs': upstream}, skipped)
        self.assertEqual(result['src/main.rs'], upstream)
        self.assertEqual(len(skipped), 1)

    def test_adjacent_upstream_edits_are_preserved(self):
        source = b'fn main() -> i32 {\n    title("ArtCraft");\n    0\n}\n'
        result = model.exact_adaptations(self.PATCH, {'src/main.rs': source})
        self.assertEqual(result['src/main.rs'], source.replace(b'ArtCraft', b'GREYWARD'))

    def test_missing_context_does_not_pick_a_duplicate_or_partial_line(self):
        for source in (b'fn changed() {\n    title("ArtCraft");\n    title("ArtCraft");\n}\n',
                       b'fn changed() {\n        title("ArtCraft");\n}\n'):
            with self.subTest(source=source), self.assertRaises(ValueError):
                model.exact_adaptations(self.PATCH, {'src/main.rs': source})

    def test_insertion_requires_unchanged_context(self):
        patch = self.PATCH.replace(b'-    title("ArtCraft");\n', b'     title("ArtCraft");\n')
        patch = patch.replace(b'@@ -1,3 +1,3', b'@@ -1,3 +1,4')
        self.assertIn(b'GREYWARD', model.exact_adaptations(patch, {'src/main.rs': self.ORIGINAL})['src/main.rs'])
        with self.assertRaisesRegex(ValueError, 'Missing exact adaptation'):
            model.exact_adaptations(patch, {'src/main.rs': self.ORIGINAL.replace(b'fn main', b'fn changed')})

    def test_overlapping_edits_are_rejected_before_any_change(self):
        hunk = self.PATCH[self.PATCH.index(b'@@ '):]
        with self.assertRaisesRegex(ValueError, 'Overlapping or reordered'):
            model.exact_adaptations(self.PATCH + hunk, {'src/main.rs': self.ORIGINAL})

    def test_inventory_and_path_drift_block(self):
        with self.assertRaises(ValueError): model.exact_adaptations(self.PATCH, {'other.rs': self.ORIGINAL})
        with self.assertRaises(ValueError): model.exact_adaptations(self.PATCH.replace(b'src/main.rs', b'../main.rs'), {'../main.rs': self.ORIGINAL})

    def test_binary_and_malformed_hunks_block(self):
        for patch in (self.PATCH.replace(b'@@ -1,3 +1,3', b'@@ -1,9 +1,9'), self.PATCH + b'Binary files differ\n'):
            with self.assertRaises(ValueError): model.exact_adaptations(patch, {'src/main.rs': self.ORIGINAL})

    def test_candidate_applies_exact_edit_and_blocks_license_drift(self):
        from candidate import adapt
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); old, new = root / 'old', root / 'new'
            for tree in (old,new):
                (tree / 'src').mkdir(parents=True)
                (tree / '.github/workflows').mkdir(parents=True)
                (tree / 'src/main.rs').write_bytes(b'// prolog\n' + self.ORIGINAL + b'// epilog\n')
                (tree / 'LICENSE').write_bytes(b'MIT\n')
                (tree / 'NOTICE').write_bytes(b'Original attribution\n')
                (tree / '.github/workflows/release.yml').write_bytes(b'fonts: pinned-fonts\n')
            source = b'// added elsewhere\n// prolog\n' + self.ORIGINAL + b'// epilog\n'
            (new / 'src/main.rs').write_bytes(source)
            patchfile = root / 'reviewed.patch'; patchfile.write_bytes(self.PATCH.replace(b'@@ -1,3 +1,3', b'@@ -2,3 +2,3'))
            app = {'noticeSha256':hashlib.sha256(b'Original attribution\n').hexdigest(),
                   'fontsCommit':'pinned-fonts','adaptedInputs':{'src/main.rs':'unused'}}
            hashes = adapt(app,old,new,patchfile)
            self.assertEqual(hashes['src/main.rs'],hashlib.sha256(source).hexdigest())
            self.assertIn(b'GREYWARD',(new/'src/main.rs').read_bytes())
            (new/'LICENSE').write_bytes(b'Different license\n')
            with self.assertRaisesRegex(ValueError,'license changed'): adapt(app,old,new,patchfile)

    def test_license_inventory_accepts_hash_checked_additions(self):
        from candidate import review_license_inventory
        with tempfile.TemporaryDirectory() as temporary:
            old, new = (Path(temporary) / name for name in ('old', 'new'))
            for tree in (old, new):
                tree.mkdir()
                (tree / 'NOTICE').write_bytes(b'Attribution\n')
            notice_hash = hashlib.sha256(b'Attribution\n').hexdigest()
            license_text = b'Unicode supplemental text\n'
            license_hash = hashlib.sha256(license_text).hexdigest()
            stable = f"""bundled = []
[[document]]
source = "NOTICE"
destination = "NOTICE"
sha256 = "{notice_hash}"
"""
            addition = f"""
[[document]]
source = "UNICODE-LICENSE.txt"
destination = "UNICODE-LICENSE.txt"
licences = ["Unicode-3.0"]
sha256 = "{license_hash}"
"""
            (old / 'LICENSES.toml').write_text(stable)
            (new / 'LICENSES.toml').write_text(stable + addition)
            (new / 'UNICODE-LICENSE.txt').write_bytes(license_text)
            review_license_inventory(old, new, {'Unicode-3.0'})
            with self.assertRaisesRegex(ValueError, 'requires review'):
                review_license_inventory(old, new, {'MIT'})
            (new / 'UNICODE-LICENSE.txt').write_bytes(b'different bytes')
            with self.assertRaisesRegex(ValueError, 'requires review'):
                review_license_inventory(old, new, {'Unicode-3.0'})

    def test_license_move_relinks_bundled_assets_using_the_same_bytes(self):
        from candidate import review_license_inventory
        with tempfile.TemporaryDirectory() as temporary:
            old, new = (Path(temporary) / name for name in ('old', 'new'))
            for tree, filename in ((old, 'OLD-LICENSE'), (new, 'NEW-LICENSE')):
                tree.mkdir()
                (tree / filename).write_bytes(b'Reviewed MIT text')
                sha = hashlib.sha256((tree / filename).read_bytes()).hexdigest()
                (tree / 'LICENSES.toml').write_text(f"""
[[document]]
source = "{filename}"
destination = "{filename}"
licences = ["MIT"]
sha256 = "{sha}"
[[bundled]]
path = "assets/data"
licence = "MIT"
documents = ["{filename}"]
""")
            review_license_inventory(old, new, {'MIT'})
            (new / 'NEW-LICENSE').write_bytes(b'Different text')
            with self.assertRaisesRegex(ValueError, 'requires review'):
                review_license_inventory(old, new, {'MIT'})

    def test_pristine_mime_is_compared_before_patch_not_against_installed_hash(self):
        from candidate import adapt
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);old,new=root/'old',root/'new'
            for tree in (old,new):
                (tree/'src').mkdir(parents=True);(tree/'.github/workflows').mkdir(parents=True)
                (tree/'src/main.rs').write_bytes(self.ORIGINAL);(tree/'LICENSE').write_bytes(b'MIT\n')
                (tree/'NOTICE').write_bytes(b'Notice\n');(tree/'.github/workflows/release.yml').write_bytes(b'fonts: pin\n')
                (tree/'mime.xml').write_bytes(b'upstream MIME\n')
            patchfile=root/'reviewed.patch';patchfile.write_bytes(self.PATCH)
            app={'noticeSha256':hashlib.sha256(b'Notice\n').hexdigest(),'fontsCommit':'pin',
                 'adaptedInputs':{'src/main.rs':'unused'},'mimeSource':'mime.xml','mimeSha256':'patched-hash-is-different'}
            self.assertIn('src/main.rs',adapt(app,old,new,patchfile))


class NoticePolicyTests(unittest.TestCase):
    HEADER = ('Writer\nCopyright (c) 2026 ArtCraft Team and contributors.\n'
              'Licensed under MIT OR Apache-2.0.\n'
              'ArtCraft trademarks are excluded; see docs/brand/LICENSE-brand.txt.\n\n'
              'Third-party material\n\n')

    def test_updated_credits_and_complete_license_notices_are_retained(self):
        from notice import review_notice
        old = (self.HEADER + 'Previous component credits.\n').encode()
        new = (self.HEADER + 'Updated component credits.\nCopyright 2014 New Contributor\n'
               'MIT License\nPermission is hereby granted ...\n').encode()
        result = review_notice(old, new)
        self.assertTrue(result['changed'])
        self.assertEqual(result['newSha256'], hashlib.sha256(new).hexdigest())
        self.assertEqual(result['oldSha256'], hashlib.sha256(old).hexdigest())

    def test_year_formatting_and_line_endings_do_not_require_review(self):
        from notice import review_notice
        old = (self.HEADER + 'Credits\n').encode()
        for text in (self.HEADER.replace('2026', '2026-2027'),
                     self.HEADER.replace('under MIT', 'under\nMIT'),
                     self.HEADER.replace('\n', '\r\n')):
            with self.subTest(text=text):
                self.assertTrue(review_notice(old, (text + 'Credits\n').encode())['changed'])

    def test_first_party_terms_and_copyright_holders_still_require_review(self):
        from notice import review_notice
        old = (self.HEADER + 'Credits\n').encode()
        for header in (self.HEADER.replace('MIT OR Apache-2.0', 'non-commercial only'),
                       self.HEADER.replace('ArtCraft Team', 'Different owner'),
                       self.HEADER.replace('are excluded', 'may not be redistributed'),
                       self.HEADER.replace('Third-party material', 'New structure')):
            with self.subTest(header=header), self.assertRaises(ValueError):
                review_notice(old, (header + 'Credits\n').encode())

    def test_missing_binary_and_unbounded_notices_are_rejected(self):
        from notice import review_notice
        old = (self.HEADER + 'Credits\n').encode()
        for new in (b'', b'\xff', b'\x00NOTICE', b' ' * (256 * 1024 + 1), b'\n\t'):
            with self.subTest(size=len(new)), self.assertRaises((ValueError, UnicodeError)):
                review_notice(old, new)

    def test_candidate_lock_pins_new_notice_and_retains_its_audit_diff(self):
        import candidate
        from contextlib import ExitStack
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); old, new = root / 'old', root / 'new'
            original = CompatibilityTests.ORIGINAL
            for tree in (old, new):
                (tree / 'src').mkdir(parents=True)
                (tree / '.github/workflows').mkdir(parents=True)
                (tree / 'src/main.rs').write_bytes(original)
                (tree / 'LICENSE').write_bytes(b'MIT\n')
                (tree / 'NOTICE').write_text(self.HEADER + 'Old credits\n', encoding='utf-8')
                (tree / 'Cargo.lock').write_text('lock')
                (tree / '.github/workflows/release.yml').write_text('fonts: pin\n')
            new_notice = (self.HEADER + 'New contributor credits\n').encode()
            (new / 'NOTICE').write_bytes(new_notice)
            office = root / 'packaging/greyward-office'; office.mkdir(parents=True)
            (office / 'reviewed.patch').write_bytes(CompatibilityTests.PATCH)
            app = {'slug': 'writer', 'upstream': 'wordcraft', 'version': '1.0.0',
                   'commit': 'a' * 40, 'archive': 'old.tar.gz', 'patch': 'reviewed.patch',
                   'patchSha256': hashlib.sha256(CompatibilityTests.PATCH).hexdigest(),
                   'noticeSha256': hashlib.sha256((old / 'NOTICE').read_bytes()).hexdigest(),
                   'fontsCommit': 'pin', 'adaptedInputs': {'src/main.rs': 'unused'}}
            manifest = {'applications': [app], 'rpmRelease': 9, 'fonts': [{'commit': 'pin'}]}
            release = {'application': 'writer', 'tag': 'v1.1.0', 'version': '1.1.0',
                       'published_at': '2026-01-02T03:04:05+00:00'}
            with ExitStack() as stack:
                overrides = {'validate_sources': manifest,
                             'discover': {'unavailable': False, 'applications': [release]},
                             'request_json': {}, 'stable_release': release, 'resolve': 'b' * 40,
                             'pinned_download': ({'archive': 'new.tar.gz', 'sha256': 'c' * 64}, root / 'new.tar.gz'),
                             'verified_file': root / 'old.tar.gz'}
                for name, value in overrides.items():
                    stack.enter_context(patch.object(candidate, name, return_value=value))
                stack.enter_context(patch.object(candidate, 'refresh_data'))
                stack.enter_context(patch.object(candidate, 'extract_release', side_effect=[old, new]))
                decision = candidate.prepare_family(root, root / 'cache', root / 'output')
            lock = json.loads((root / 'output/source.json').read_text())
            self.assertEqual(lock['applications'][0]['noticeSha256'], hashlib.sha256(new_notice).hexdigest())
            self.assertEqual((new / 'NOTICE').read_bytes(), new_notice)
            self.assertEqual(decision['noticeUpdates'][0]['application'], 'writer')
            self.assertIn('+New contributor credits', (root / 'output/notice-changes/writer.diff').read_text())
            self.assertEqual(app['version'], '1.0.0')  # Active source lock stays unchanged.

    def test_missing_recipe_dependency_is_not_silently_omitted(self):
        from seal import recipe_files
        self.assertIn(AUTOMATION / 'notice.py', recipe_files(ROOT))

    def test_changed_brand_license_and_untrusted_old_notice_still_block(self):
        from candidate import adapt
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); old, new = root / 'old', root / 'new'
            for tree in (old, new):
                (tree / 'docs/brand').mkdir(parents=True)
                (tree / 'docs/brand/LICENSE-brand.txt').write_text('Reviewed brand terms')
                (tree / 'LICENSE').write_text('MIT')
                (tree / 'NOTICE').write_text(self.HEADER + 'Credits\n', encoding='utf-8')
            app = {'noticeSha256': hashlib.sha256((old / 'NOTICE').read_bytes()).hexdigest()}
            (new / 'docs/brand/LICENSE-brand.txt').write_text('Changed brand terms')
            with self.assertRaisesRegex(ValueError, 'trademark license changed'):
                adapt(app, old, new, root / 'unused.patch')
            app['noticeSha256'] = '0' * 64
            with self.assertRaisesRegex(ValueError, 'does not match its source lock'):
                adapt(app, old, new, root / 'unused.patch')


class VendorInputTests(unittest.TestCase):
    def test_harfbuzz_requires_complete_tree_and_exact_reviewed_input(self):
        from vendor_inputs import needs_locked_cache
        rev = 'f32ed1e548eaa8852bff47e49a90629a013a2faa'
        source = f'git+https://github.com/storytold/harfbuzz.git?rev={rev}#{rev}'
        package = dict(name='harfbuzz-subset-sys', version='0.1.0+harfbuzz-15.0.0',
                       license='MIT AND MIT-Modern-Variant', source=source)
        with tempfile.TemporaryDirectory() as root:
            lock = Path(root) / 'Cargo.lock'
            lock.write_text('[[package]]\n' + ''.join(
                f'{key} = "{package[key]}"\n' for key in ('name', 'version', 'source')))
            self.assertTrue(needs_locked_cache(lock))
        policy = json.loads((AUTOMATION / 'dependency-policy.json').read_text())
        model.check_dependencies(policy, [package])
        for key, value in (('source', source[:-1] + '0'), ('source', 'registry'),
                           ('version', '0.2.0'), ('name', 'other'), ('license', 'MIT-Modern-Variant')):
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                model.check_dependencies(policy, [{**package, key: value}])

    def test_source_collision_requires_same_name_and_version_from_distinct_sources(self):
        from vendor_inputs import needs_locked_cache
        entry = '\n[[package]]\nname = "winprint"\nversion = "{version}"\n'
        git = 'source = "git+https://example.invalid/winprint?rev={rev}#{rev}"\n'
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / 'Cargo.lock'
            first = entry.format(version='0.2.1') + git.format(rev='a' * 40)
            for second in (entry.format(version='0.2.1'),
                           entry.format(version='0.2.2') + git.format(rev='b' * 40)):
                path.write_text(first + second, encoding='utf-8')
                self.assertFalse(needs_locked_cache(path))
            path.write_text(first + entry.format(version='0.2.1') + git.format(rev='b' * 40),
                            encoding='utf-8')
            self.assertTrue(needs_locked_cache(path))

    def test_cache_seal_keeps_archives_and_git_objects_without_expanded_sources(self):
        from unittest.mock import patch
        from vendor_inputs import fetch_offline_cache, seal_offline_cache
        with tempfile.TemporaryDirectory() as temporary:
            tree = Path(temporary) / 'source'
            tree.mkdir()
            (tree / 'Cargo.lock').write_text('package = []\n', encoding='utf-8')

            def fetch(command, *, cwd, check, env):
                self.assertEqual(command, ['cargo', 'fetch', '--locked'])
                self.assertEqual(cwd, tree)
                self.assertTrue(check)
                home = Path(env['CARGO_HOME'])
                self.assertNotEqual(home, tree / 'greyward-cargo-home')
                files = ('registry/cache/dependency.crate', 'registry/index/config.json',
                         'registry/src/transient', 'credentials.toml')
                for file in files:
                    path = home / file
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(b'fixture')

            with patch('vendor_inputs.subprocess.run', side_effect=fetch):
                cache = fetch_offline_cache(tree, {'CARGO_HOME': 'personal'})
            for transient in ('registry/src', 'git/checkouts'):
                (cache / transient).mkdir(parents=True)
                (cache / transient / 'temporary').write_bytes(b'transient')
            (cache / '.package-cache').touch()
            receipts = seal_offline_cache(cache)
            self.assertEqual(set(receipts), {'registry/cache/dependency.crate', 'registry/index/config.json'})
            self.assertEqual(set(receipts.values()), {hashlib.sha256(b'fixture').hexdigest()})
            self.assertFalse((cache / 'credentials.toml').exists())

    def fixture(self, root):
        revision = 'a' * 40
        manifest = ('[package]\nname="example"\nversion="1.0.0"\n'
                    '[patch.crates-io]\nunused_ui = { git = "https://github.com/storytold/egui.git", rev = "' + revision + '" }\n')
        lock = ('version = 4\n[[package]]\nname="example"\nversion="1.0.0"\n'
                '[[patch.unused]]\nname="unused_ui"\nversion="0.37.0"\n'
                'source="git+https://github.com/storytold/egui.git?rev=' + revision + '#' + revision + '"\n')
        (root / 'Cargo.toml').write_text(manifest)
        (root / 'Cargo.lock').write_text(lock)
        return manifest, lock

    def test_pruning_retains_upstream_inputs_and_active_dependency_graph(self):
        import tomllib
        from vendor_inputs import prune_unused
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); manifest, lock = self.fixture(root)
            before_manifest = (root / 'Cargo.toml').read_bytes()
            before_lock = (root / 'Cargo.lock').read_bytes()
            result = prune_unused(root)
            self.assertEqual([x['name'] for x in result['removed']], ['unused_ui'])
            self.assertEqual(tomllib.loads((root / 'Cargo.lock').read_text())['package'], tomllib.loads(lock)['package'])
            self.assertEqual((root / 'greyward-cargo-upstream/Cargo.toml').read_bytes(), before_manifest)
            self.assertEqual((root / 'greyward-cargo-upstream/Cargo.lock').read_bytes(), before_lock)
            self.assertEqual(prune_unused(root), {'removed': []})

    def test_active_or_unpinned_patches_cannot_be_removed(self):
        from vendor_inputs import prune_unused
        for change in ('active', 'source'):
            with self.subTest(change=change), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary); self.fixture(root)
                lock = root / 'Cargo.lock'
                if change == 'active':
                    lock.write_text(lock.read_text().replace('[[package]]\nname="example"', '[[package]]\nname="unused_ui"'))
                else:
                    lock.write_text(lock.read_text().replace('?rev=' + 'a' * 40, '?rev=main'))
                before = lock.read_bytes()
                with self.assertRaises(ValueError): prune_unused(root)
                self.assertEqual(lock.read_bytes(), before)
                self.assertFalse((root / 'greyward-cargo-upstream').exists())


class ResourceInputTests(unittest.TestCase):
    def test_only_official_immutable_data_repositories_are_accepted(self):
        from resource_inputs import validate_record
        commit = 'a' * 40
        record = {'commit': commit, 'file': 'craft-fonts-' + commit + '.tar.gz',
                  'url': 'https://codeload.github.com/storytold/craft-fonts/tar.gz/' + commit,
                  'sha256': 'b' * 64}
        validate_record(record, 'craft-fonts')
        for change in ({'commit': 'main'}, {'url': 'https://other.invalid/fonts'},
                       {'file': '../fonts.tar.gz'}, {'sha256': 'invalid'}, {'extra': 'field'}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                validate_record(dict(record, **change), 'craft-fonts')

    def test_data_refs_are_read_without_running_upstream_workflows(self):
        from resource_inputs import declared_fonts, declared_language
        with tempfile.TemporaryDirectory() as temporary:
            tree = Path(temporary); (tree / '.github/workflows').mkdir(parents=True)
            workflow = tree / '.github/workflows/release.yml'
            workflow.write_text('      craft-fonts-ref: ' + 'a' * 40 + '\n')
            self.assertEqual(declared_fonts(tree), 'a' * 40)
            self.assertIsNone(declared_language(tree))
            (tree / 'craft-i18n.rev').write_text('b' * 40 + '\n')
            self.assertEqual(declared_language(tree), 'b' * 40)
            workflow.write_text(workflow.read_text() * 2)
            with self.assertRaises(ValueError): declared_fonts(tree)

    def test_font_contents_license_and_manifest_paths_are_checked(self):
        from resource_inputs import validate_fonts
        with tempfile.TemporaryDirectory() as temporary:
            tree = Path(temporary); (tree / 'fonts').mkdir()
            (tree / 'fonts/face.ttf').write_bytes(b'font bytes')
            (tree / 'fonts/OFL.txt').write_text('Copyright Example\nSIL OPEN FONT LICENSE Version 1.1\n')
            sha = hashlib.sha256(b'font bytes').hexdigest()
            row = 'Example | Regular | fonts/face.ttf | Latn | OFL-1.1 | fonts/OFL.txt | ' + sha + ' | https://example.invalid\n'
            manifest = tree / 'fonts/manifest.txt'; manifest.write_text(row)
            self.assertEqual(validate_fonts(tree), 1)
            for altered in (row.replace(sha, '0' * 64), row.replace('OFL-1.1', 'proprietary'),
                            row.replace('fonts/face.ttf', '../face.ttf')):
                manifest.write_text(altered)
                with self.assertRaises(ValueError): validate_fonts(tree)

    def test_catalog_branding_preserves_dictionary_and_license_bytes(self):
        from resource_inputs import brand_catalogs
        with tempfile.TemporaryDirectory() as temporary:
            tree = Path(temporary); (tree / 'locales/fr').mkdir(parents=True)
            catalog = tree / 'locales/fr/wordcraft.tsv'
            catalog.write_text('About WordCraft\tA propos de WordCraft\n© WordCraft contributors\t© WordCraft contributors\n', encoding='utf-8')
            (tree / 'language-data').mkdir()
            dictionary = tree / 'language-data/wordcraft.dic'; dictionary.write_bytes(b'WordCraft\n')
            license_file = tree / 'LICENSE'; license_file.write_bytes(b'WordCraft copyright\n')
            brand_catalogs(tree, 'WordCraft', 'Writer')
            self.assertIn('Writer', catalog.read_text(encoding='utf-8'))
            self.assertIn('© WordCraft contributors', catalog.read_text(encoding='utf-8'))
            self.assertEqual(dictionary.read_bytes(), b'WordCraft\n')
            self.assertEqual(license_file.read_bytes(), b'WordCraft copyright\n')


class SealingTests(unittest.TestCase):
    def setUp(self):
        from seal import validate_candidate
        self.validate = validate_candidate
        self.base = json.loads((ROOT / 'packaging/greyward-office/source.json').read_text())

    def test_candidate_cannot_change_trust_code_artwork_or_identity(self):
        self.validate(self.base, copy.deepcopy(self.base))
        for field in ('name', 'package', 'appId', 'patchSha256', 'iconSha256', 'fontsCommit'):
            candidate = copy.deepcopy(self.base); candidate['applications'][0][field] = 'different'
            with self.subTest(field=field), self.assertRaises(ValueError): self.validate(self.base, candidate)
        candidate = copy.deepcopy(self.base); candidate['integrationSources']['extra.py'] = 'a' * 64
        with self.assertRaises(ValueError): self.validate(self.base, candidate)

    def test_equal_upstream_version_cannot_change_commit_or_inputs(self):
        for field in ('commit', 'sha256', 'cargoLockSha256', 'noticeSha256'):
            candidate = copy.deepcopy(self.base); candidate['applications'][0][field] = 'b' * len(candidate['applications'][0][field])
            with self.subTest(field=field), self.assertRaises(ValueError): self.validate(self.base, candidate)

    def future_writer(self, candidate):
        from seal import reviewed_recipe
        app = candidate['applications'][0]
        app.update(reviewed_recipe(app, '99.0.0'))
        app['adaptedInputs']['crates/ui-egui/src/os_window.rs'] = 'a' * 64
        return app

    def test_writer_upgrade_requires_the_reviewed_patch_and_identity(self):
        for field in ('patch', 'patchSha256', 'adaptedInputs'):
            candidate = copy.deepcopy(self.base)
            app = self.future_writer(candidate)
            app.update(version='99.0.0', tag='v99.0.0')
            if field == 'adaptedInputs':
                app[field]['crates/ui-egui/src/os_window.rs'] = None
            else:
                app[field] = 'unreviewed'
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.validate(self.base, candidate)

    def test_new_version_can_pin_a_new_notice_but_not_an_invalid_hash(self):
        candidate = copy.deepcopy(self.base)
        app = self.future_writer(candidate)
        app.update(version='99.0.0', tag='v99.0.0', noticeSha256='a' * 64)
        if app.get('fontsWorkflowSource'):
            app['fontsWorkflowSource']['commit'] = app['commit']
        self.validate(self.base, candidate)
        app['noticeSha256'] = 'invalid'
        with self.assertRaises(ValueError): self.validate(self.base, candidate)

    def test_published_resource_bytes_cannot_be_redefined(self):
        candidate = copy.deepcopy(self.base)
        candidate['fonts'][0]['sha256'] = '0' * 64
        with self.assertRaisesRegex(ValueError, 'immutable font'): self.validate(self.base, candidate)
        candidate = copy.deepcopy(self.base)
        app = self.future_writer(candidate)
        app.update(version='99.0.0', tag='v99.0.0')
        app['fontsWorkflowSource']['commit'] = app['commit']
        app['languageData']['sha256'] = '0' * 64
        with self.assertRaisesRegex(ValueError, 'immutable language'): self.validate(self.base, candidate)

    def test_license_exception_must_be_reviewed_as_a_whole(self):
        policy = json.loads((AUTOMATION / 'dependency-policy.json').read_text())
        allow = 'Apache-2.0 WITH LLVM-exception'
        expression = 'CC0-1.0 OR Apache-2.0 OR ' + allow
        model.check_dependencies(policy, [{'name': 'blake3', 'license': expression}])
        for bad in ['MIT WITH LLVM-exception', 'Apache-2.0 WITH Unreviewed',
                    'Apache-2.0 AND MIT', 'Unknown-License', '', 'Apache-2.0 WITH']:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                model.check_dependencies(policy, [{'name': 'new', 'license': 'CC0-1.0 OR ' + bad}])
        policy['allowedExpressions'].remove(allow)
        with self.assertRaisesRegex(ValueError, 'blake3.*another'):
            model.check_dependencies(policy, [{'name': 'blake3', 'license': expression},
                                              {'name': 'another', 'license': 'Unknown'}])

    def test_only_reviewed_slugs_are_scheduled_and_changed_apps_run_first(self):
        from candidate import build_order
        from itertools import combinations
        for size in range(len(model.SLUGS) + 1):
            for changed in combinations(model.SLUGS, size):
                ordered = build_order(changed)
                self.assertCountEqual(ordered, model.SLUGS)
                self.assertEqual(ordered[:size], list(changed))
        for bad in [['writer', 'writer'], ['other']]:
            with self.assertRaises(ValueError):
                build_order(bad)
        workflow = (AUTOMATION / 'workflow.yml').read_bytes()
        self.assertIn(b'fromJSON(needs.candidate.outputs.order)', workflow)
        live = ROOT / '.github/workflows/office.yml'
        if live.exists():
            self.assertEqual(live.read_bytes(), workflow)

    def test_unknown_or_missing_dependency_license_requires_review(self):
        from seal import check_dependencies
        policy=json.loads((AUTOMATION/'dependency-policy.json').read_text())
        check_dependencies(policy,[{'name':'known','license':'MIT','source':'registry'}])
        check_dependencies(policy, [{'name': 'seccompiler', 'license': 'Apache-2.0 OR BSD-3-Clause', 'source': 'registry'}])
        for value in ('Unknown-License', 'MIT OR Unknown-License', 'MIT AND BSD-3-Clause', None):
            with self.subTest(license=value), self.assertRaises(ValueError):
                check_dependencies(policy, [{'name': 'new', 'license': value, 'source': 'registry'}])

    def test_source_archive_cannot_overwrite_comparison_tree_or_install_git_metadata(self):
        from candidate import extract_release
        import tarfile,io
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary)
            for i,name in enumerate(('release/../old/LICENSE','release/.git/config','other/file')):
                archive=root/(str(i)+'.tar')
                with tarfile.open(archive,'w') as out:
                    info=tarfile.TarInfo(name);info.size=1;out.addfile(info,io.BytesIO(b'x'))
                with self.assertRaises(ValueError):extract_release(archive,root/('extract-'+str(i)),'release')
            self.assertFalse((root/'old').exists())

    def test_public_component_has_closed_hash_inventory_and_no_python_cache(self):
        from bootstrap import export
        with tempfile.TemporaryDirectory() as temporary:
            target = Path(temporary) / 'component'; export(ROOT, target)
            self.assertFalse(list(target.rglob('*.pyc')))
            self.assertFalse(list(target.rglob('__pycache__')))
            inventory = json.loads((target / 'component-export.json').read_text())['files']
            actual = {p.relative_to(target).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                      for p in target.rglob('*') if p.is_file() and p.name != 'component-export.json'}
            self.assertEqual({i['path']: i['sha256'] for i in inventory}, actual)
            self.assertFalse((target / '.git').exists())
            self.assertFalse((target / 'output').exists())
            self.assertFalse(json.loads((target / 'packaging/greyward-office/automation/policy.json').read_text())['enabled'])

    def test_export_excludes_unrelated_development_files_and_preserves_originals(self):
        from bootstrap import export
        from seal import recipe_files
        import shutil
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); source = root / 'source'
            for p in recipe_files(ROOT):
                target = source / p.relative_to(ROOT);target.parent.mkdir(parents=True, exist_ok=True);shutil.copyfile(p,target)
            private = source / 'packaging/greyward-office/keys/private-development.key'
            private.write_text('Deliberately fake private-development sentinel')
            extra = source / 'packaging/greyward-office/automation/unrelated-development.txt'
            extra.write_text('Keep the private original')
            output = root / 'public';export(source,output)
            self.assertTrue(private.exists());self.assertTrue(extra.exists())
            self.assertFalse((output / private.relative_to(source)).exists())
            self.assertFalse((output / extra.relative_to(source)).exists())


class InputDownloadTests(unittest.TestCase):
    def check_download(self, responses, *, mirror=True, existing=None):
        import candidate  # Loads the trusted sibling prepare module.
        import prepare
        payload = b'reviewed-input'
        item = {'url': 'https://origin.invalid/model', 'sha256': hashlib.sha256(payload).hexdigest()}
        mirrors = {(item['url'], item['sha256']): ('https://mirror.invalid/model',)} if mirror else {}
        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory)
            if existing is not None: (cache / 'model').write_bytes(existing)
            with patch.dict(prepare.REVIEWED_INPUT_MIRRORS, mirrors, clear=True), patch.object(
                    prepare.urllib.request, 'urlopen', side_effect=responses) as request:
                try:
                    result = prepare.verified_file(cache, item, 'model').read_bytes()
                except (ValueError, RuntimeError) as error:
                    result = error
                self.assertFalse((cache / 'model.part').exists())
                return result, [c.args[0] for c in request.call_args_list]

    def test_original_success_does_not_contact_mirror(self):
        result, calls = self.check_download([io.BytesIO(b'reviewed-input')])
        self.assertEqual(result, b'reviewed-input')
        self.assertEqual(calls, ['https://origin.invalid/model'])

    def test_unavailable_original_uses_only_reviewed_byte_identical_mirror(self):
        result, calls = self.check_download([
            urllib.error.HTTPError('https://origin.invalid/model', 403, 'Forbidden', {}, None),
            io.BytesIO(b'reviewed-input')])
        self.assertEqual(result, b'reviewed-input')
        self.assertEqual(calls, ['https://origin.invalid/model', 'https://mirror.invalid/model'])

    def test_bad_primary_digest_never_falls_back(self):
        result, calls = self.check_download([io.BytesIO(b'wrong')])
        self.assertIsInstance(result, ValueError)
        self.assertEqual(len(calls), 1)

    def test_bad_mirror_digest_is_rejected(self):
        result, _ = self.check_download([urllib.error.URLError('Unavailable'), io.BytesIO(b'wrong')])
        self.assertIsInstance(result, ValueError)

    def test_unknown_input_never_infers_a_mirror(self):
        result, calls = self.check_download([urllib.error.URLError('Unavailable')], mirror=False)
        self.assertIsInstance(result, RuntimeError)
        self.assertEqual(calls, ['https://origin.invalid/model'])

    def test_corrupt_cache_is_rejected_without_network(self):
        result, calls = self.check_download([], existing=b'wrong')
        self.assertIsInstance(result, ValueError)
        self.assertEqual(calls, [])


class TransportTests(unittest.TestCase):
    def test_authenticated_api_redirect_is_not_followed(self):
        from github import NoRedirect
        with self.assertRaises(ValueError):
            NoRedirect().redirect_request(None, None, 302, 'Found', {}, 'https://other.invalid/')

    def test_download_cannot_escape_owned_releases(self):
        from github import GitHub
        api = GitHub(token='deliberately-not-a-credential')
        for url in ('https://github.com/other/repo/releases/download/a/file',
                    'https://github.com/MANTIS-devlab/GREYWARD-office-updates/releases/download/../../other'):
            with self.assertRaises(ValueError): api.download(url, Path('unused'))

    def test_generated_commit_cannot_write_workflow_or_parent_path(self):
        from github import GitHub
        api = GitHub(token='deliberately-not-a-credential')
        with patch.object(api, 'request', side_effect=[{'object': {'sha': 'a' * 40}}, {'tree': {'sha': 'b' * 40}}]) as request:
            with self.assertRaises(ValueError): api.commit({'.github/workflows/other.yml': b'bad'}, 'invalid')
        self.assertEqual(request.call_count, 2)


class OrchestrationTests(unittest.TestCase):
    def test_publication_replaces_staging_note_without_changing_channel_policy(self):
        import release
        from unittest.mock import Mock
        api = Mock()
        lock = json.loads((AUTOMATION.parent / 'source.json').read_text())
        draft = dict(id=45, draft=True, body='Private staging')
        release.publish_draft(api, draft, lock)
        api.request.assert_called_once()
        route, method, fields = api.request.call_args.args
        self.assertEqual((route, method), ('/releases/45', 'PATCH'))
        body = fields['body']
        self.assertEqual(fields, dict(draft=False, prerelease=True, make_latest='false', body=body))
        self.assertNotIn('Private staging', body)
        self.assertIn('Security Center → Updates', body)
        for app in lock['applications']:
            name = 'PDF' if app['slug'] == 'pdf' else app['slug'].title()
            self.assertIn(name + ' ' + app['version'], body)
        release.publish_draft(api, dict(id=45, draft=False), lock)
        api.request.assert_called_once()

    def test_artifact_budget_accepts_larger_app_and_rejects_an_oversize_upload(self):
        import os
        import transfer
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            incoming = root / 'incoming'
            incoming.mkdir()
            candidate = root / 'candidate.json'
            source = ROOT / 'packaging/greyward-office/source.json'
            candidate.write_bytes(source.read_bytes())
            filenames = transfer.expected_files(json.loads(candidate.read_bytes()), 'pdf')
            for name in filenames:
                data = None
                if name == 'pdf-engine.json':
                    data = {'pdf': {'round_trip': True}}
                if name == 'pdf-gui.json':
                    data = {'app_id': 'systems.mantis.greyward.PDF', 'private_x11_startup': True, 'no_tcp_udp_listener': True,
                            'native_titlebar_requested': True, 'rendered_palette': 'dark'}
                (incoming / name).write_text(json.dumps(data))
            stat = Path.stat
            for mebibytes in (420, 451):
                def sized_stat(path, *args, **kwargs):
                    result = stat(path, *args, **kwargs)
                    if path.name.endswith('.src.rpm'):
                        fields = list(result)
                        fields[6] = mebibytes * 1024 * 1024
                        return os.stat_result(fields)
                    return result
                with patch.object(Path, 'stat', sized_stat):
                    if mebibytes == 420:
                        transfer.validate_transfer(ROOT, incoming, candidate, 'pdf')
                    else:
                        with self.assertRaisesRegex(ValueError, 'above the .*byte budget'):
                            transfer.validate_transfer(ROOT, incoming, candidate, 'pdf')

    def state(self):
        policy = json.loads((AUTOMATION / 'policy.json').read_text()); policy['enabled'] = True
        state = model.new_state('2026-01-01T00:00:00Z')
        now = model.instant('2026-01-20T00:00:00Z')
        for n in range(1, 5): state = model.promote(policy, state, generation(n), n, now)
        state['metadataCommit'] = 'b' * 40; state['channelVerified'] = state['current']
        return policy, state, now + dt.timedelta(hours=48)

    def test_unverified_promotion_blocks_another_build(self):
        policy, state, now = self.state(); state['channelVerified'] = None
        self.assertEqual(model.decision(policy, state, now, True)['reason'], 'channel-unverified')

    def test_duplicate_remote_ids_block_cleanup(self):
        _, state, _ = self.state(); state['generations'][0]['releaseId'] = state['generations'][1]['releaseId']
        with self.assertRaises(ValueError): model.validate_state(state)

    def test_only_a_confirmed_failed_own_run_can_release_a_young_private_draft(self):
        import release
        from unittest.mock import Mock

        policy, state, now = self.state()
        state['generations'] = state['generations'][1:]
        state['pending'] = {'createdAt': model.timestamp(now), 'tag': 'office-f44-x86_64-g5',
                            'tagCommit': 'c' * 40, 'releaseId': 105}
        state.update(attemptRun='123', reservedGeneration=5)
        run = dict(id=123, status='completed', conclusion='failure', path='.github/workflows/office.yml',
                   head_branch='main', head_sha='c' * 40, head_repository={'full_name': release.REPOSITORY})
        draft = dict(id=105, tag_name=state['pending']['tag'], target_commitish='c' * 40, draft=True)
        api = Mock()
        api.content.return_value = (release.snapshot_url(state['metadataCommit'], state['current']) + '\n').encode()
        def request(path, method='GET', **kwargs):
            if method == 'DELETE':
                self.assertEqual(path, '/releases/105')
            elif path == '/actions/runs/123':
                return run
            elif path == '/releases/105':
                return draft
            return None
        api.request.side_effect = request
        self.assertEqual(release.clean(api, policy, state, now)[1], [])
        for field, value in (('status', 'in_progress'), ('conclusion', 'success'), ('head_sha', 'd' * 40)):
            with patch.dict(run, {field: value}):
                self.assertEqual(release.clean(api, policy, state, now, apply=True, recover_failed=True)[1], [])
        with patch.dict(draft, {'draft': False}):
            self.assertEqual(release.clean(api, policy, state, now, apply=True, recover_failed=True)[1], [])
        api.commit.assert_not_called()
        recovered, plan = release.clean(api, policy, state, now, apply=True, recover_failed=True)
        self.assertEqual([row['releaseId'] for row in plan], [105])
        self.assertIsNone(recovered['pending'])
        self.assertEqual(recovered['generations'], state['generations'])
        api.commit.assert_called_once()

    def test_missing_current_pointer_and_withdrawn_current_are_invalid(self):
        _,state,_=self.state()
        broken=copy.deepcopy(state);broken['current']=None
        with self.assertRaises(ValueError):model.validate_state(broken)
        state['generations'][-1]['withdrawnAt']='2026-01-01T00:00:00Z'
        with self.assertRaises(ValueError):model.validate_state(state)

    def test_moved_or_missing_tag_is_not_blindly_deleted(self):
        import release
        class Missing:
            def request(self,*args,**kwargs):return None
        release.delete_owned_tag(Missing(),'office-f44-x86_64-g1','f'*40)
        class Moved:
            def request(self,path,method='GET',**kwargs):
                if method!='GET':raise AssertionError('No deletion of moved work')
                return {'ref':'refs/tags/office-f44-x86_64-g1','object':{'type':'commit','sha':'a'*40}}
        with self.assertRaises(ValueError):release.delete_owned_tag(Moved(),'office-f44-x86_64-g1','f'*40)

    def test_changed_pointer_and_disabled_policy_cannot_delete(self):
        import release
        policy, state, now = self.state()
        class Fake:
            def releases(self): return [{'id':101, 'tag_name':'office-f44-x86_64-g1', 'draft':False}]
            def content(self, path): return b'changed pointer'
            def request(self, path, method='GET', **kwargs):
                if method=='GET' and path.startswith('/releases/'):
                    n=int(path.rsplit('/',1)[1]);return {'id':n,'tag_name':'office-f44-x86_64-g'+str(n-100),'draft':False}
                raise AssertionError('No deletion permitted')
        with self.assertRaises(ValueError): release.clean(Fake(), policy, state, now, True)
        policy['enabled'] = False
        with self.assertRaises(ValueError): release.clean(Fake(), policy, state, now, True)

    def test_cleanup_applies_exact_owned_ids_and_commits_after_deletion(self):
        import release
        policy, state, now = self.state(); events=[]
        class Fake:
            def releases(self): return [{'id':101, 'tag_name':'office-f44-x86_64-g1', 'draft':False}, {'id':999,'tag_name':'OS-0.5.2'}]
            def content(self, path): return (release.snapshot_url(state['metadataCommit'],state['current'])+'\n').encode()
            def request(self, path, method='GET', **kwargs):
                if method=='GET' and path.startswith('/releases/'):
                    n=int(path.rsplit('/',1)[1]);return {'id':n,'tag_name':'office-f44-x86_64-g'+str(n-100),'draft':False}
                events.append((method,path))
                if method=='GET':return {'ref':'refs/tags/office-f44-x86_64-g1','object':{'type':'commit','sha':'f'*40}}
            def commit(self, files, message): events.append(('COMMIT',json.loads(files[release.STATE])))
        result, _ = release.clean(Fake(), policy, state, now, True)
        self.assertEqual(events[:4], [('GET','/git/ref/tags/office-f44-x86_64-g1'),('DELETE','/releases/101'),('GET','/git/ref/tags/office-f44-x86_64-g1'),('DELETE','/git/refs/tags/office-f44-x86_64-g1')])
        self.assertEqual([g['generation'] for g in result['generations']], [2,3,4])
        self.assertEqual(events[4][0], 'COMMIT')


if __name__ == '__main__': unittest.main()
