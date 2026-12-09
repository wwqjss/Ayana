"""Portable deployment fixtures: no real services, package installs or production I/O."""
from __future__ import annotations

import contextlib
from copy import copy
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('installation_contract', ROOT / 'deploy/installation.py')
deployment = importlib.util.module_from_spec(spec)
spec.loader.exec_module(deployment)
sys.path.insert(0, str(ROOT / 'scripts'))
from release_manifest import release_files
from build_release import build



class DeploymentFixture(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name)
        self.source = self.base / 'source'
        self.source.mkdir()
        for path in release_files(ROOT):
            target = self.source / path.relative_to(ROOT)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, target)
        self.args = deployment.normalise(deployment.parser().parse_args([
            '--system', '--no-start', '--skip-pip', '--prefix', str(self.base / 'code'),
            '--data', str(self.base / 'data'), '--conf-dir', str(self.base / 'config'),
            '--backup-dir', str(self.base / 'backups'), '--unit-dir', str(self.base / 'units')]))
        self.run = self.enterContext(patch.object(deployment, 'run', side_effect=AssertionError('unexpected real process')))
        self.enterContext(patch.object(deployment, 'environment_report', return_value=[]))
        self.enterContext(patch.object(deployment, 'install_dependencies'))
        self.enterContext(patch.object(deployment, 'web_is_online', return_value=False))

    def install(self):
        with contextlib.redirect_stdout(io.StringIO()):
            deployment.install(self.args, self.source)

    def make_db(self, value='before'):
        with contextlib.closing(sqlite3.connect(self.args.data / 'ayana.db')) as connection, connection:
            connection.execute('CREATE TABLE IF NOT EXISTS facts(value TEXT)')
            connection.execute('DELETE FROM facts')
            connection.execute('INSERT INTO facts VALUES(?)', (value,))


    def require_symlink(self):
        target = self.base / 'link-target'
        target.mkdir()
        link = self.base / 'link-capability'
        try:
            link.symlink_to(target, target_is_directory=True)
        except OSError:
            self.skipTest('directory symlink creation unavailable')
        link.unlink()

    def test_fresh_root_is_four_sibling_directories_and_renders_without_old_paths(self):
        args = deployment.normalise(deployment.parser().parse_args([
            '--system', '--no-start', '--skip-pip', '--root', str(self.base / 'unified'),
            '--unit-dir', str(self.base / 'new-units')]))
        with contextlib.redirect_stdout(io.StringIO()):
            deployment.install(args, self.source)
        self.assertEqual(args.prefix, args.root / 'app')
        self.assertEqual(args.data, args.root / 'data')
        self.assertEqual(args.conf_dir, args.root / 'config')
        self.assertTrue((args.root / 'backups').is_dir())
        for name in deployment.UNITS:
            text = (args.unit_dir / name).read_text(encoding='utf-8')
            self.assertNotIn('@AYANA_', text)
            self.assertIn(str(args.prefix) + '/.venv', text)
            self.assertNotIn('/var/lib/ayana', text)
            self.assertNotIn('/etc/ayana', text)

    def test_existing_legacy_config_is_discovered_without_creating_a_second_instance(self):
        legacy = Path('/etc/ayana/config.json')
        real = Path.is_file
        with patch.object(Path, 'is_file', lambda path: path == legacy or real(path)):
            args = deployment.normalise(deployment.parser().parse_args(['--system']))
        self.assertEqual(args.prefix, Path('/opt/ayana').resolve())
        self.assertEqual(args.conf_dir, legacy.parent.resolve())
        self.assertEqual(args.layout, 'legacy')

    def test_explicit_root_does_not_adopt_an_unrelated_legacy_configuration(self):
        legacy = Path('/etc/ayana/config.json')
        real = Path.is_file
        with patch.object(Path, 'is_file', lambda path: path == legacy or real(path)):
            args = deployment.normalise(deployment.parser().parse_args(['--system', '--no-start', '--root', str(self.base / 'independent'), '--unit-dir', str(self.base / 'isolated-units')]))
        self.assertEqual(args.prefix, args.root / 'app')
        self.assertEqual(args.conf_dir, args.root / 'config')

    def test_explicit_root_cannot_bypass_an_existing_system_instance(self):
        legacy = Path('/etc/ayana/config.json')
        real = Path.is_file
        with patch.object(Path, 'is_file', lambda path: path == legacy or real(path)):
            for extra in ([], ['--no-start', '--unit-dir', '/etc/systemd/system']):
                with self.subTest(extra=extra), self.assertRaisesRegex(deployment.InstallError, 'existing legacy instance'):
                    deployment.normalise(deployment.parser().parse_args(['--system', '--root', str(self.base / 'new-root'), *extra]))

    def test_filesystem_anchor_cannot_be_used_as_installation_root(self):
        anchor = Path.cwd().anchor
        with self.assertRaisesRegex(deployment.InstallError, 'unsafe installation root'):
            deployment.normalise(deployment.parser().parse_args(['--system', '--root', anchor]))











    def test_user_backup_without_explicit_units_does_not_copy_system_units(self):
        self.install()
        self.make_db()
        self.args.system = False
        self.args.unit_dir_explicit = False
        snapshot = deployment.backup(self.args)
        self.assertEqual(deployment.read_json(snapshot / 'backup.json')['units'], [])
        self.assertEqual(list((snapshot / 'units').iterdir()), [])







    def test_repeat_upgrade_preserves_config_secrets_and_database(self):
        self.install()
        self.make_db()
        config = self.args.conf_dir / 'config.json'
        original = config.read_bytes().replace(b'6200', b'7312')
        config.write_bytes(original)
        secret = (self.args.conf_dir / 'secrets.json').read_bytes()
        knowledge = self.args.data / 'user-owned.md'
        knowledge.write_text('private notes')
        (self.args.prefix / 'ayana/obsolete_removed_module.py').write_text('retired = True')
        (self.args.prefix / 'unmanaged-user-file.txt').write_text('keep')
        self.install()
        self.assertEqual(config.read_bytes(), original)
        self.assertEqual((self.args.conf_dir / 'secrets.json').read_bytes(), secret)
        self.assertEqual(knowledge.read_text(), 'private notes')
        self.assertFalse((self.args.prefix / 'ayana/obsolete_removed_module.py').exists())
        self.assertEqual((self.args.prefix / 'unmanaged-user-file.txt').read_text(), 'keep')
        self.assertTrue((self.args.backup_dir / 'LAST').is_file())
        with contextlib.closing(sqlite3.connect(self.args.data / 'ayana.db')) as connection, connection:
            self.assertEqual(connection.execute('SELECT value FROM facts').fetchone()[0], 'before')
        self.run.assert_not_called()








    def test_backup_and_restore_pair_code_database_and_config(self):
        self.install()
        self.make_db()
        snapshot = deployment.backup(self.args)
        config_bytes = (self.args.conf_dir / 'config.json').read_bytes()
        (self.args.prefix / 'ayana/__init__.py').write_text('new version')
        (self.args.prefix / 'ayana/not_in_snapshot.py').write_text('remove me')
        (self.args.conf_dir / 'config.json').write_text('{"new":true}')
        self.make_db('after')
        deployment.restore(self.args, snapshot)
        self.assertNotEqual((self.args.prefix / 'ayana/__init__.py').read_text(encoding='utf-8'), 'new version')
        self.assertFalse((self.args.prefix / 'ayana/not_in_snapshot.py').exists())
        self.assertEqual((self.args.conf_dir / 'config.json').read_bytes(), config_bytes)
        with contextlib.closing(sqlite3.connect(self.args.data / 'ayana.db')) as connection, connection:
            self.assertEqual(connection.execute('SELECT value FROM facts').fetchone()[0], 'before')




    def test_unmanaged_upgrade_requires_web_offline_even_if_native_unconfigured(self):
        self.install()
        self.args.system = False
        self.args.no_start = False
        with patch.object(deployment, 'web_is_online', return_value=True):
            with self.assertRaisesRegex(deployment.InstallError, 'offline Web'):
                self.install()
        self.run.assert_not_called()


    def test_first_install_partial_start_failure_stops_both_units_without_success(self):
        self.args.no_start = False
        def run_command(*argv):
            if argv[:2] == ('systemctl', 'start'):
                raise subprocess.CalledProcessError(1, argv)
        self.run.side_effect = run_command
        output, errors = io.StringIO(), io.StringIO()
        with patch.object(deployment, 'set_permissions'):
            with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
                with self.assertRaises(subprocess.CalledProcessError):
                    deployment.install(self.args, self.source)
        self.assertIn(unittest.mock.call('systemctl', 'stop', *deployment.UNITS), self.run.call_args_list)
        self.assertNotIn('健康检查通过', output.getvalue())
        self.assertIn('journalctl', errors.getvalue())

    def test_prepared_install_does_not_claim_services_are_running(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            deployment.install(self.args, self.source)
        self.assertIn('have not been started', output.getvalue())
        self.assertNotIn('= active', output.getvalue())

    def test_rollback_makes_rescue_backup_before_restoring_old_database(self):
        self.install()
        self.make_db('old')
        snapshot = deployment.backup(self.args)
        self.make_db('new')
        arguments = ['rollback', '--system', '--no-start', '--prefix', str(self.args.prefix),
                     '--data', str(self.args.data), '--conf-dir', str(self.args.conf_dir),
                     '--backup-dir', str(self.args.backup_dir), '--unit-dir', str(self.args.unit_dir),
                     '--backup', str(snapshot)]
        with contextlib.redirect_stdout(io.StringIO()):
            deployment.main(arguments)
        rescue = Path((self.args.backup_dir / 'LAST').read_text())
        self.assertNotEqual(rescue, snapshot)
        with contextlib.closing(sqlite3.connect(rescue / 'ayana.db')) as connection:
            self.assertEqual(connection.execute('SELECT value FROM facts').fetchone()[0], 'new')
        with contextlib.closing(sqlite3.connect(self.args.data / 'ayana.db')) as connection:
            self.assertEqual(connection.execute('SELECT value FROM facts').fetchone()[0], 'old')
        self.run.assert_not_called()



    def test_failed_code_upgrade_restores_previous_database_and_config(self):
        self.install()
        self.make_db()
        before = (self.args.prefix / 'ayana/main.py').read_bytes()
        def failed_replace(*_):
            (self.args.prefix / 'ayana/main.py').write_text('broken')
            self.make_db('mutated')
            raise deployment.InstallError('simulated copy failure')
        with patch.object(deployment, 'replace_code', side_effect=failed_replace):
            with self.assertRaisesRegex(deployment.InstallError, 'simulated'):
                self.install()
        self.assertEqual((self.args.prefix / 'ayana/main.py').read_bytes(), before)
        with contextlib.closing(sqlite3.connect(self.args.data / 'ayana.db')) as connection, connection:
            self.assertEqual(connection.execute('SELECT value FROM facts').fetchone()[0], 'before')

    def test_check_has_no_writes_network_or_subprocess_actions(self):
        arguments = ['--check', '--system', '--no-start', '--prefix', str(self.args.prefix),
                     '--data', str(self.args.data), '--conf-dir', str(self.args.conf_dir),
                     '--backup-dir', str(self.args.backup_dir), '--unit-dir', str(self.args.unit_dir)]
        before = set(self.base.rglob('*'))
        with patch.object(deployment, 'web_is_online', side_effect=AssertionError('network')):
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(deployment.main(arguments), 0)
        self.assertEqual(set(self.base.rglob('*')), before)
        self.run.assert_not_called()

    def test_all_managed_directories_must_be_disjoint(self):
        for field, value in (('backup_dir', self.args.conf_dir / 'backups'),
                             ('conf_dir', self.base), ('data', self.base), ('data', self.args.prefix)):
            with self.subTest(field=field, value=value):
                candidate = copy(self.args)
                setattr(candidate, field, value)
                with self.assertRaises(deployment.InstallError):
                    deployment.validate_paths(candidate)

    def test_manifest_is_verified_before_managed_tree_replacement(self):
        self.install()
        deployment.write_json(self.source / 'RELEASE-MANIFEST.json', {'files': {'ayana/main.py': 'wrong'}})
        before = (self.args.prefix / 'ayana/main.py').read_bytes()
        with self.assertRaisesRegex(deployment.InstallError, 'manifest'):
            deployment.replace_code(self.source, self.args.prefix)
        self.assertEqual((self.args.prefix / 'ayana/main.py').read_bytes(), before)


    def test_release_refuses_missing_nested_assets_or_public_guide(self):
        for relative in ('ayana/static/app.js', 'docs/INSTALL.md'):
            path = self.source / relative
            before = path.read_bytes()
            path.unlink()
            with self.subTest(relative=relative), self.assertRaisesRegex(ValueError, 'incomplete release'):
                build(self.source, self.base / 'bad-output')
            path.write_bytes(before)




class WebStartupTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.temporary.cleanup)
        base = Path(self.temporary.name)
        self.args = deployment.normalise(deployment.parser().parse_args([
            '--system', '--prefix', str(base / 'code'), '--data', str(base / 'data'),
            '--conf-dir', str(base / 'config'), '--unit-dir', str(base / 'units')]))
        self.args.prefix.mkdir()
        (self.args.prefix / 'pyproject.toml').write_text('[project]\nversion = "0.8.2"\n')

    def response(self, value):
        response = io.BytesIO(json.dumps(value).encode())
        response.status = 200
        return response

    def test_other_service_or_old_version_on_the_port_cannot_pass_startup(self):
        for value in ({'ok': True}, {'ok': True, 'service': 'other', 'version': '0.8.2'},
                      {'ok': True, 'service': 'ayana', 'version': '0.8.1'}, []):
            with self.subTest(value=value):
                with patch.object(deployment, 'urlopen', return_value=self.response(value)):
                    with self.assertRaisesRegex(deployment.InstallError, 'did not confirm'):
                        deployment.health(self.args)

    def test_correct_web_version_still_requires_both_services_active(self):
        value = {'ok': True, 'service': 'ayana', 'version': '0.8.2'}
        with patch.object(deployment, 'urlopen', return_value=self.response(value)):
            with patch.object(deployment, 'run') as run:
                self.assertEqual(deployment.health(self.args), value)
        self.assertEqual(run.call_args_list, [
            unittest.mock.call('systemctl', 'is-active', '--quiet', name) for name in deployment.UNITS])


    def test_specific_host_and_ipv6_health_use_the_configured_listener(self):
        self.args.conf_dir.mkdir()
        for host, expected in [('192.0.2.10', '192.0.2.10'), ('::', '[::1]'),
                               ('::1', '[::1]'), ('0.0.0.0', '127.0.0.1')]:
            with self.subTest(host=host):
                (self.args.conf_dir / 'config.json').write_text(json.dumps({'http_host': host, 'http_port': 7012}))
                with patch.object(deployment, 'urlopen', return_value=self.response(
                        {'ok': True, 'service': 'ayana', 'version': '0.8.2'})) as open_url:
                    with patch.object(deployment, 'run'):
                        deployment.health(self.args)
                open_url.assert_called_once_with(f'http://{expected}:7012/health', timeout=5)

    def test_slow_start_can_pass_after_the_previous_ten_second_limit(self):
        with patch.object(deployment, 'health', side_effect=[URLError('starting')] * 12 + [{'ok': True}]):
            with patch.object(deployment.time, 'sleep') as sleep:
                self.assertEqual(deployment.wait_health(self.args), {'ok': True})
        self.assertEqual(sleep.call_count, 12)

    def test_first_health_request_timeout_is_retried(self):
        with patch.object(deployment, 'health', side_effect=[TimeoutError(), {'ok': True}]):
            with patch.object(deployment.time, 'sleep') as sleep:
                self.assertEqual(deployment.wait_health(self.args), {'ok': True})
        sleep.assert_called_once_with(1)

    def test_access_summary_uses_actual_database_directory_and_hides_token(self):
        self.args.conf_dir.mkdir()
        custom = self.args.data / 'database'
        custom.mkdir(parents=True)
        token = custom / 'setup-admin.token'
        token.write_text('must-not-appear-in-install-logs')
        (self.args.conf_dir / 'config.json').write_text(json.dumps({'db_path': str(custom / 'ayana.db')}))
        output = io.StringIO()
        with patch.dict(os.environ, {'SSH_CONNECTION': '192.0.2.1 1234 192.0.2.2 22', 'USER': 'root'}, clear=True):
            with contextlib.redirect_stdout(output):
                deployment.report_installation(self.args, running=True)
        self.assertIn('root@192.0.2.2', output.getvalue())
        self.assertIn(str(token), output.getvalue())
        self.assertNotIn('must-not-appear-in-install-logs', output.getvalue())
        self.assertNotIn('sudo cat', output.getvalue())

    def test_sudo_access_summary_preserves_the_ssh_port_and_admin_commands(self):
        output = io.StringIO()
        with patch.dict(os.environ, {'SUDO_USER': 'operator', 'SSH_CONNECTION': '192.0.2.1 1234 192.0.2.2 2222'}, clear=True):
            with contextlib.redirect_stdout(output):
                deployment.report_installation(self.args, running=True)
        self.assertIn('ssh -N -p 2222 -L 6200:127.0.0.1:6200 operator@192.0.2.2', output.getvalue())
        self.assertIn('sudo systemctl', output.getvalue())


class NativeObservationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.temporary.cleanup)
        base = Path(self.temporary.name)
        self.args = deployment.normalise(deployment.parser().parse_args([
            '--no-start', '--prefix', str(base/'code'), '--data', str(base/'data'),
            '--conf-dir', str(base/'config'), '--unit-dir', str(base/'units')]))





    def test_dependency_install_uses_project_metadata(self):
        python = deployment.venv_python(self.args.prefix)
        python.parent.mkdir(parents=True)
        python.write_text('fixture')
        with patch.object(deployment, 'run') as run:
            deployment.install_dependencies(self.args)
        run.assert_called_once_with(str(python), '-m', 'pip', 'install', str(self.args.prefix))







    def test_service_venv_access_preserves_executables_and_skips_python_symlink(self):
        root = self.args.prefix / '.venv'
        (root / 'bin').mkdir(parents=True)
        executable = root / 'bin/pip'
        executable.write_text('fixture')
        executable.chmod(0o700)
        library = root / 'library.py'
        library.write_text('fixture')
        library.chmod(0o600)
        link = root / 'bin/python'
        link.write_text('simulated link; do not modify')
        real_is_symlink = Path.is_symlink
        with patch.object(Path, 'is_symlink', lambda path: path == link or real_is_symlink(path)):
            with patch.object(deployment.os, 'chown', create=True) as chown:
                deployment.grant_venv_access(root, 123)
        self.assertFalse(any(call.args[0] == link for call in chown.call_args_list))
        self.assertTrue(any(call.args[0] == executable for call in chown.call_args_list))


if __name__ == '__main__':
    unittest.main()
