"""Offline worker tests. No public or production endpoints, daemon or credentials."""
from contextlib import ExitStack
import importlib.util
import json
import os
import re
import shutil
import sys
from unittest.mock import patch
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('cookbook_worker', HERE / 'worker.py')
assert spec is not None and spec.loader is not None
w = importlib.util.module_from_spec(spec)
if (HERE / 'worker.py').exists():
    spec.loader.exec_module(w)

SHA = '1' * 40
REPO = 'robert-p-rez/my-cookbook'
RUN = dict(id=42, run_attempt=2, path='.github/workflows/cookbook.yml',
           repository={'full_name': REPO}, head_repository={'full_name': REPO},
           head_branch='hermes', head_sha=SHA, event='push', status='completed', conclusion='success')


class GateTests(unittest.TestCase):
    def test_only_current_workflow_success_authorizes(self):
        self.assertTrue(hasattr(w, 'approval'), 'exact-run authorization is not implemented')
        self.assertEqual(w.approval([RUN], SHA), (42, 2))
        for key, wrong in dict(path='elsewhere/cookbook.yml', head_branch='other',
                               event='pull_request', status='in_progress', conclusion='failure',
                               head_sha='2' * 40, head_repository=None,
                               repository={'full_name': 'elsewhere/repo'}).items():
            with self.subTest(key=key):
                # Never fall back to an older successful run.
                self.assertIsNone(w.approval([dict(RUN, **{key: wrong}), RUN], SHA))
        self.assertIsNone(w.approval([], SHA))

    def test_export_is_raw_blobs_from_commit_in_separate_minimal_contexts(self):
        self.assertTrue(hasattr(w, 'export'), 'allowlisted export is not implemented')
        git = ['git', '-C', str(HERE.parent)]
        sha = subprocess.check_output([*git, 'rev-parse', 'HEAD'], text=True).strip()
        with tempfile.TemporaryDirectory(dir=HERE) as tmp:
            site, api = w.export(HERE.parent, sha, Path(tmp))
            self.assertEqual({p.name for p in site.iterdir()}, {
                'Dockerfile', '.dockerignore', 'nginx.conf', 'requirements.txt',
                'mkdocs.yml', 'hooks', 'docs', 'overrides'})
            packaged = {Path(p).name for p in subprocess.check_output(
                [*git, 'ls-tree', '--name-only', '-r', sha, '--', 'upload_service'],
                text=True).split() if not p.startswith('upload_service/tests/')}
            self.assertEqual({p.name for p in api.iterdir()}, packaged)
            self.assertEqual((site / 'docs/index.md').read_bytes(),
                             subprocess.check_output([*git, 'show', sha + ':docs/index.md']))
            self.assertFalse(any(p.is_symlink() for p in Path(tmp).rglob('*')))


OLD = {'my-cookbook': 'sha256:' + 'a' * 64, 'upload-api': 'sha256:' + 'b' * 64}
NEW = {'my-cookbook': 'sha256:' + 'c' * 64, 'upload-api': 'sha256:' + 'd' * 64}


class CutoverTests(unittest.TestCase):
    def setUp(self):
        self.assertTrue(hasattr(w, 'cutover'), 'guarded repin is not implemented')
        self.ctx = ExitStack()
        self.addCleanup(self.ctx.close)
        root = Path(self.ctx.enter_context(tempfile.TemporaryDirectory(dir=HERE)))
        self.state = root / 'state'
        self.state.mkdir()
        self.ctx.enter_context(patch.object(w, 'STACK', root))
        self.ctx.enter_context(patch.object(w, 'STATE', self.state))
        self.path = root / 'compose.yaml'
        self.alias = root / 'compose.json'
        self.alias.symlink_to('compose.yaml')
        services = {key: dict(image=value, pull_policy='never', container_name=w.SERVICES[key])
                    for key, value in OLD.items()}
        services['unrelated'] = dict(image=OLD['my-cookbook'], environment={'KEY': 'private-test-value'})
        self.original = json.dumps({'services': services}, indent=3).encode() + b'\n'
        self.path.write_bytes(self.original)
        self.path.chmod(0o640)
        os.setxattr(self.path, 'user.example', b'metadata')
        self.updates = []
        self.run = self.ctx.enter_context(patch.object(w, 'cmd', side_effect=self.command))
        self.verify = self.ctx.enter_context(patch.object(w, 'verify_live'))

    def command(self, *argv, **kw):
        self.assertEqual(argv[:4], ('docker', 'compose', '-p', 'desktop-services'))
        if 'up' in argv:
            self.assertEqual(argv[-9:], ('up', '-d', '--no-deps', '--no-build', '--pull',
                                         'never', '--wait', 'my-cookbook', 'upload-api'))
            self.updates.append(w.pins(self.path.read_bytes()))
        else:
            self.assertEqual(argv[-2:], ('config', '--quiet'))
        return b''

    def cut(self, fresh=lambda: None):
        w.cutover(SHA, (42, 2), NEW, None, fresh)

    def test_success_updates_only_two_pins_and_verifies_before_record(self):
        self.cut()
        self.assertEqual(self.updates, [NEW])
        expected = self.original.replace(OLD['my-cookbook'].encode(), NEW['my-cookbook'].encode(), 1)
        expected = expected.replace(OLD['upload-api'].encode(), NEW['upload-api'].encode(), 1)
        self.assertEqual(self.alias.read_bytes(), expected)
        self.assertTrue(self.alias.is_symlink())
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o640)
        self.assertEqual(os.getxattr(self.path, 'user.example'), b'metadata')
        self.assertEqual(self.verify.call_args.args, (NEW, SHA))
        deployed = json.loads((self.state / 'deployed.json').read_bytes())
        self.assertEqual((deployed['sha'], deployed['images']), (SHA, NEW))
        self.assertFalse((self.state / 'pending.json').exists())
        self.assertNotIn(b'private-test-value', (self.state / 'previous.json').read_bytes())

    def test_live_failure_rolls_back_actual_old_pair_only(self):
        def verify(images, sha):
            if images == NEW:
                raise RuntimeError('failed probe')
        self.verify.side_effect = verify
        with self.assertRaisesRegex(RuntimeError, 'failed probe'):
            self.cut()
        self.assertEqual(self.updates, [NEW, OLD])
        self.assertEqual(self.path.read_bytes(), self.original)
        self.assertEqual(self.verify.call_args.args, (OLD, None))
        self.assertFalse((self.state / 'deployed.json').exists())
        self.assertFalse((self.state / 'pending.json').exists())

    def test_edit_during_preflight_is_not_overwritten(self):
        edit = self.original + b' \n'
        with self.assertRaises(RuntimeError):
            self.cut(lambda: self.path.write_bytes(edit))
        self.assertEqual(self.path.read_bytes(), edit)
        self.assertEqual(self.updates, [])

    def test_rollback_stops_for_concurrent_edit(self):
        def verify(images, sha):
            if images == NEW:
                self.path.write_bytes(self.path.read_bytes() + b' \n')
                raise RuntimeError('failed probe')
        self.verify.side_effect = verify
        with self.assertRaises(RuntimeError):
            self.cut()
        self.assertTrue(self.path.read_bytes().endswith(b' \n'))
        self.assertEqual(self.updates, [NEW])
        self.assertTrue((self.state / 'pending.json').exists())


class RunTests(unittest.TestCase):
    def setUp(self):
        self.assertTrue(hasattr(w, 'run'), 'worker orchestration is not implemented')
        self.ctx = ExitStack()
        self.addCleanup(self.ctx.close)
        root = Path(self.ctx.enter_context(tempfile.TemporaryDirectory(dir=HERE)))
        self.state = root / 'state'
        self.state.mkdir()
        self.ctx.enter_context(patch.object(w, 'STATE', self.state))
        self.ctx.enter_context(patch.object(w, 'REPO_DIR', root / 'repo'))
        (self.state / 'floor').write_text(SHA + '\n')
        self.ctx.enter_context(patch.object(w, 'head', return_value=SHA))
        self.gh = self.ctx.enter_context(patch.object(w, 'github', return_value=(7, 1)))
        self.ctx.enter_context(patch.object(w, 'fetch'))
        self.ctx.enter_context(patch.object(w, 'build', return_value=NEW))
        self.ctx.enter_context(patch.object(w, 'cutover'))
        w.cutover.reset_mock()

    def test_no_op_when_already_deployed_without_reading_api(self):
        (self.state / 'deployed.json').write_text(json.dumps({'sha': SHA, 'images': NEW}))
        w.run()
        self.gh.assert_not_called()
        w.cutover.assert_not_called()

    def test_no_op_when_head_run_is_not_a_success(self):
        self.gh.return_value = None
        w.run()
        w.cutover.assert_not_called()

    def test_rolls_out_when_head_run_succeeds(self):
        w.run()
        args = w.cutover.call_args.args
        self.assertEqual(args[:4], (SHA, (7, 1), NEW, None))
        self.assertEqual(args[4](), None)  # fresh recheck still authorized

    def test_ancestry_floors_include_bootstrap_and_last_deployed(self):
        deployed = '2' * 40
        (self.state / 'deployed.json').write_text(json.dumps({'sha': deployed, 'images': OLD}))
        w.run()
        self.assertEqual(w.fetch.call_args.args[2], [SHA, deployed])
        self.assertEqual(w.cutover.call_args.args[3], {'sha': deployed, 'images': OLD})

    def test_pending_marker_aborts_before_any_remote_read(self):
        (self.state / 'pending.json').write_text('{"previous": {}}')
        with self.assertRaises(RuntimeError):
            w.run()
        self.gh.assert_not_called()

    def test_missing_floor_is_refused(self):
        (self.state / 'floor').unlink()
        with self.assertRaises(RuntimeError):
            w.run()


class FloorTests(unittest.TestCase):
    """Ancestry floor against a real throwaway repository."""

    def setUp(self):
        self.ctx = ExitStack()
        self.addCleanup(self.ctx.close)
        root = Path(self.ctx.enter_context(tempfile.TemporaryDirectory(dir=HERE)))
        self.repo = root / 'work'
        self.repo.mkdir()
        run = lambda *a: subprocess.run(['git', '-C', str(self.repo),
                                         '-c', 'user.email=t@t', '-c', 'user.name=t', *a],
                                        check=True, capture_output=True)
        run('init', '-q', '-b', 'hermes')
        self.sha = {}
        for name in ('A', 'B'):
            (self.repo / name).write_text(name)
            run('add', name)
            run('commit', '-q', '-m', name)
            self.sha[name] = subprocess.check_output(
                ['git', '-C', str(self.repo), 'rev-parse', 'HEAD'], text=True).strip()
        self.bare = root / 'bare.git'
        subprocess.run(['git', 'clone', '-q', '--bare', str(self.repo), str(self.bare)], check=True)
        self.ctx.enter_context(patch.object(w, 'URL', str(self.bare)))
        self.ctx.enter_context(patch.object(w, 'REF', 'refs/heads/hermes'))
        self.ctx.enter_context(patch.object(w, 'GIT', ['git', '-c', 'protocol.allow=always']))
        self.clone = root / 'clone.git'

    def test_fetch_accepts_descendant_and_rejects_unrelated(self):
        a, b = self.sha['A'], self.sha['B']
        w.fetch(self.clone, b, [a])                # B descends from A
        w.fetch(self.clone, b, [b])                # equal revision is allowed
        with self.assertRaises(subprocess.CalledProcessError):
            w.fetch(self.clone, b, ['f' * 40])     # unknown floor is never assumed safe

    def test_fetch_rejects_a_revision_that_is_not_the_fetched_tip(self):
        with self.assertRaises(RuntimeError):
            w.fetch(self.clone, self.sha['A'], [])  # HEAD is B; A must not be trusted as live


SERVICE = HERE / 'cookbook-cd.service'
TIMER = HERE / 'cookbook-cd.timer'
COMPOSE = {
    'services': {
        'my-cookbook': {'image': OLD['my-cookbook'], 'pull_policy': 'never',
                        'container_name': 'my-cookbook'},
        'upload-api': {'image': OLD['upload-api'], 'pull_policy': 'never',
                       'container_name': 'cookbook-upload-api',
                       'environment': {'A:B': 'x:y', 'OT': 'kept'}},
        'cloudflared': {'image': 'cloudflare/cloudflared:2024.1.0', 'command': 'tunnel run'},
    },
    'networks': {'default': {'external': True, 'name': 'perezdev_proxy'}},
}


class RepinTests(unittest.TestCase):
    def test_repin_is_byte_exact_and_leaves_other_services_alone(self):
        raw = json.dumps(COMPOSE, indent=2, sort_keys=True).encode()
        result = w.repin(raw, NEW)
        text = result.decode()
        self.assertIn(f'"image": "{NEW["my-cookbook"]}"', text)
        self.assertIn(f'"image": "{NEW["upload-api"]}"', text)
        self.assertIn('cloudflare/cloudflared:2024.1.0', text)     # untouched
        # Only the two image literals change; formatting, keys and secrets are identical.
        self.assertEqual(text.replace(NEW['my-cookbook'], OLD['my-cookbook'])
                             .replace(NEW['upload-api'], OLD['upload-api']), raw.decode())

    def test_repin_refuses_a_service_using_a_registry_pin(self):
        bogus = json.dumps({'services': {
            'my-cookbook': {'image': 'nginx:latest', 'pull_policy': 'never',
                            'container_name': 'my-cookbook'},
            'upload-api': {'image': OLD['upload-api'], 'pull_policy': 'never',
                           'container_name': 'cookbook-upload-api'}}})
        with self.assertRaises(RuntimeError):
            w.repin(bogus.encode(), NEW)


def directives(path):
    out = {}
    for line in path.read_text().splitlines():
        if line and line[0] not in '#[' and '=' in line:
            key, _, value = line.partition('=')
            out.setdefault(key.strip(), []).append(value.strip())
    return out


class UnitTests(unittest.TestCase):
    def test_units_pass_systemd_analyze_verify(self):
        if not shutil.which('systemd-analyze'):
            self.skipTest('systemd-analyze unavailable')
        result = subprocess.run(['systemd-analyze', 'verify', str(TIMER), str(SERVICE)],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0)
        # systemd-analyze also reports on unrelated units in its search path, so
        # only complaints that name our own unit files are ours to answer for.
        ours = [line for line in result.stderr.splitlines()
                if TIMER.name in line or SERVICE.name in line]
        self.assertEqual(ours, [], result.stderr)

    def test_service_runs_the_installed_worker_under_state_and_sandbox(self):
        unit = directives(SERVICE)
        self.assertEqual(unit['Type'], ['oneshot'])
        self.assertEqual(unit['ExecStart'], ['/usr/bin/python3 /usr/local/lib/cookbook-cd/worker.py'])
        # Docker client state must persist under the private StateDirectory.
        self.assertEqual(unit['StateDirectory'], ['cookbook-cd'])
        self.assertEqual(unit['Environment'], ['DOCKER_CONFIG=/var/lib/cookbook-cd/docker'])
        for hardening in ('ProtectSystem=full', 'ProtectHome=yes', 'NoNewPrivileges=yes'):
            self.assertIn(hardening, SERVICE.read_text())

    def test_timer_polls_repeatedly_and_starts_the_service(self):
        unit = directives(TIMER)
        self.assertEqual(unit['Unit'], ['cookbook-cd.service'])
        self.assertEqual(unit['WantedBy'], ['timers.target'])
        self.assertTrue(unit['OnUnitActiveSec'] and unit['OnBootSec'])


class EntrypointTests(unittest.TestCase):
    def setUp(self):
        self.ctx = ExitStack()
        self.addCleanup(self.ctx.close)
        self.state = Path(self.ctx.enter_context(tempfile.TemporaryDirectory(dir=HERE)))
        self.ctx.enter_context(patch.object(w, 'STATE', self.state))

    def test_lock_is_single_flight(self):
        with w.lock():
            with self.assertRaises(BlockingIOError):
                with w.lock():
                    pass

    def test_main_reports_failure_as_nonzero_without_a_traceback(self):
        with patch.object(w, 'run', side_effect=RuntimeError('nope')):
            with self.assertRaises(SystemExit) as caught:
                w.main([])
        self.assertEqual(str(caught.exception), 'cookbook-cd: nope')


class SmokeTests(unittest.TestCase):
    """The smoke step owns the only diagnostics an unattended failure leaves."""

    def setUp(self):
        self.ctx = ExitStack()
        self.addCleanup(self.ctx.close)
        self.state = Path(self.ctx.enter_context(tempfile.TemporaryDirectory(dir=HERE)))
        self.ctx.enter_context(patch.object(w, 'STATE', self.state))

    def test_failure_reports_the_exit_status_and_the_captured_log(self):
        self.assertTrue(hasattr(w, 'smoke'), 'smoke diagnostics are not implemented')
        calls = []

        def cmd(*argv, **kw):
            calls.append((argv, kw))
            Path(kw['env']['SMOKE_LOG']).write_text('+ docker network create cookbook-smoke-1\n')
            raise subprocess.CalledProcessError(137, argv)

        with patch.object(w, 'cmd', side_effect=cmd):
            with self.assertRaises(RuntimeError) as caught:
                w.smoke(OLD, SHA)
        message = str(caught.exception)
        self.assertIn('137', message)
        self.assertIn('docker network create', message)
        self.assertEqual(calls[0][0][:3], ('bash', w.SMOKE, OLD['my-cookbook']))
        self.assertTrue(str(calls[0][1]['env']['SMOKE_LOG']).startswith(str(self.state)))

    def test_extra_environment_is_merged_not_substituted(self):
        with patch.object(subprocess, 'run') as run:
            run.return_value.stdout = b''
            w.cmd('true', env={'SMOKE_LOG': '/tmp/example.log'})
        env = run.call_args.kwargs['env']
        self.assertEqual(env['SMOKE_LOG'], '/tmp/example.log')
        self.assertEqual(env['HOME'], str(w.STATE))
        self.assertIn('/usr/bin', env['PATH'])

    def test_script_traces_its_steps_into_the_log(self):
        bindir = self.state / 'bin'
        bindir.mkdir()
        stub = bindir / 'docker'
        stub.write_text('#!/bin/sh\n[ "$1" = network ] && exit 1\nexit 0\n')
        stub.chmod(0o755)
        log = self.state / 'smoke.log'
        log.write_text('stale run\n')
        env = dict(os.environ, PATH=f'{bindir}:{os.environ["PATH"]}', SMOKE_LOG=str(log))
        result = subprocess.run(['bash', str(HERE / 'smoke.sh'), 'sha256:' + 'a' * 64,
                                 'sha256:' + 'b' * 64, '1' * 40],
                                env=env, capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        text = log.read_text()
        self.assertNotIn('stale run', text)
        self.assertIn('network create', text)


class ContextTests(unittest.TestCase):
    """CI and the host must build from the same contexts."""

    def setUp(self):
        self.sha = subprocess.check_output(
            ['git', '-C', str(HERE.parent), 'rev-parse', 'HEAD'], text=True).strip()
        self.ctx = ExitStack()
        self.addCleanup(self.ctx.close)
        self.state = Path(self.ctx.enter_context(tempfile.TemporaryDirectory(dir=HERE)))

    def test_every_module_the_app_imports_ships_in_the_api_context(self):
        app = subprocess.check_output(
            ['git', '-C', str(HERE.parent), 'show', f'{self.sha}:upload_service/app.py'], text=True)
        with tempfile.TemporaryDirectory(dir=HERE) as tmp:
            _, api = w.export(HERE.parent, self.sha, Path(tmp))
            shipped = {p.name for p in api.iterdir()}
        sibling = re.findall(r'^from \.(\w+) import', app, re.M)
        self.assertTrue(sibling, 'app.py no longer imports a sibling module')
        for name in sibling:
            self.assertIn(f'{name}.py', shipped)
        self.assertNotIn('tests', shipped)

    def test_stage_cli_writes_both_contexts(self):
        self.assertTrue(hasattr(w, 'stage'), 'a staging entry point is not implemented')
        dest = self.state / 'contexts'
        result = subprocess.run([sys.executable, str(HERE / 'worker.py'), '--stage',
                                 str(HERE.parent), self.sha, str(dest)],
                                capture_output=True, text=True,
                                env=dict(os.environ, COOKBOOK_CD_STATE=str(self.state)))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f'site={dest / "site"}', result.stdout)
        self.assertIn(f'api={dest / "api"}', result.stdout)
        self.assertTrue((dest / 'api' / 'app.py').is_file())
        self.assertTrue((dest / 'site' / 'mkdocs.yml').is_file())
