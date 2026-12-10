import datetime
import unittest
from unittest.mock import MagicMock, Mock, patch

import issabel_upload_ops as ops


def _run_result(returncode=0, stderr="", stdout=""):
    result = Mock()
    result.returncode = returncode
    result.stderr = stderr
    result.stdout = stdout
    return result


class BackupFilenameTest(unittest.TestCase):
    def test_formats_with_the_given_datetime(self):
        self.assertEqual(
            ops.backup_filename(now=datetime.datetime(2026, 9, 4, 13, 5, 9)),
            "issabelbackup-20260904130509-06.tar",
        )


class ComponentsTest(unittest.TestCase):
    def test_base_components_without_the_extras_marker(self):
        with patch("issabel_upload_ops.os.path.isfile", return_value=False):
            components = ops._components()
        self.assertIn("as_db", components)
        self.assertNotIn("int_ixcsoft", components)

    def test_appends_extras_when_the_marker_file_exists(self):
        with patch("issabel_upload_ops.os.path.isfile", return_value=True):
            components = ops._components()
        self.assertIn("int_ixcsoft", components)
        self.assertIn("int_sgp", components)


class UnimplementedComponentsTest(unittest.TestCase):
    # achado ao vivo (0.1.20): central sem Call Center CE/Asternic/FOP2 -- o helper
    # recusa o --components inteiro em vez de pular o que não implementa.
    def _isfile_after(self, runs_needed):
        calls = {"n": 0}

        def fake_run(*a, **kw):
            calls["n"] += 1
            if calls["n"] < runs_needed:
                return _run_result(returncode=1, stderr="Error: unimplemented components: callcenter_db,asternic_db")
            return _run_result()

        def fake_isfile(path):
            return path == "/usr/bin/issabel-helper" or (path.startswith(ops.BACKUP_DIR) and calls["n"] >= runs_needed)

        return fake_run, fake_isfile

    def test_retries_without_the_components_the_box_does_not_implement(self):
        fake_run, fake_isfile = self._isfile_after(2)
        logger = MagicMock()
        with patch("issabel_upload_ops.os.path.isfile", side_effect=fake_isfile), \
             patch("issabel_upload_ops.backup_filename", return_value="issabelbackup-x-06.tar"), \
             patch("issabel_upload_ops.subprocess.run", side_effect=fake_run) as mock_run:
            path = ops.generate_config_backup(logger=logger)
        self.assertEqual(path, f"{ops.BACKUP_DIR}/issabelbackup-x-06.tar")
        self.assertEqual(mock_run.call_count, 2)
        second = mock_run.call_args.args[0]
        components = second[second.index("--components") + 1].split(",")
        self.assertNotIn("callcenter_db", components)
        self.assertNotIn("asternic_db", components)
        self.assertIn("as_db", components)
        self.assertIn("callcenter_db", logger.warning.call_args.args[0])

    def test_other_failures_still_raise_without_retrying(self):
        with patch("issabel_upload_ops.os.path.isfile", side_effect=lambda p: p == "/usr/bin/issabel-helper"), \
             patch("issabel_upload_ops.subprocess.run", return_value=_run_result(returncode=1, stderr="disco cheio")) as mock_run:
            with self.assertRaises(ops.IssabelUploadError) as ctx:
                ops.generate_config_backup()
        self.assertEqual(mock_run.call_count, 1)
        self.assertIn("disco cheio", str(ctx.exception))


class GenerateConfigBackupTest(unittest.TestCase):
    def test_raises_when_not_an_issabel_box(self):
        with patch("issabel_upload_ops.os.path.isfile", return_value=False):
            with self.assertRaises(ops.IssabelUploadError) as ctx:
                ops.generate_config_backup()
        self.assertIn("issabel-helper", str(ctx.exception))

    def test_calls_issabel_helper_and_returns_the_generated_path(self):
        def fake_isfile(path):
            return path == "/usr/bin/issabel-helper" or path.startswith(ops.BACKUP_DIR)

        with patch("issabel_upload_ops.os.path.isfile", side_effect=fake_isfile), \
             patch("issabel_upload_ops.backup_filename", return_value="issabelbackup-x-06.tar"), \
             patch("issabel_upload_ops.subprocess.run", return_value=_run_result()) as mock_run:
            path = ops.generate_config_backup()

        self.assertEqual(path, f"{ops.BACKUP_DIR}/issabelbackup-x-06.tar")
        args = mock_run.call_args.args[0]
        self.assertEqual(args[0], "issabel-helper")
        self.assertIn("--backupfile", args)
        self.assertIn("issabelbackup-x-06.tar", args)
        self.assertIn("--tmpdir", args)
        self.assertIn(ops.BACKUP_DIR, args)

    def test_raises_when_issabel_helper_does_not_produce_the_file(self):
        def fake_isfile(path):
            return path == "/usr/bin/issabel-helper"  # nunca o arquivo de backup

        with patch("issabel_upload_ops.os.path.isfile", side_effect=fake_isfile), \
             patch("issabel_upload_ops.subprocess.run", return_value=_run_result()):
            with self.assertRaises(ops.IssabelUploadError) as ctx:
                ops.generate_config_backup()
        self.assertIn("não foi gerado", str(ctx.exception))

    def test_nonzero_exit_code_is_not_fatal_when_the_file_was_produced_anyway(self):
        # achado ao vivo (2026-09): issabel-helper retorna código != 0 sempre
        # que QUALQUER componente individual falha (banco que não existe,
        # integração Phonevox sem suporte no host que virou ERR em vez de
        # WARN, etc.) mesmo com o arquivo de backup gerado com sucesso --
        # mesmo comportamento já corrigido no módulo issabel mais novo
        # (backup_ops.export_backup), nunca portado de volta pra cá. Uma
        # central real gerou o .tar be-a-bá (confirmado por ls -lat) e o pvx
        # ainda assim reportava falha fatal.
        with patch("issabel_upload_ops.os.path.isfile", return_value=True), \
             patch("issabel_upload_ops.subprocess.run", return_value=_run_result(returncode=1, stderr="boom")):
            path = ops.generate_config_backup()
        self.assertTrue(path.endswith(".tar"))

    def test_logs_a_warning_when_the_helper_reported_issues_but_the_file_exists(self):
        logger = Mock()
        with patch("issabel_upload_ops.os.path.isfile", return_value=True), \
             patch("issabel_upload_ops.subprocess.run", return_value=_run_result(returncode=1, stderr="boom")):
            ops.generate_config_backup(logger=logger)
        logger.warning.assert_called_once()
        self.assertIn("boom", logger.warning.call_args.args[0])

    def test_no_warning_logged_on_a_clean_exit(self):
        logger = Mock()
        with patch("issabel_upload_ops.os.path.isfile", return_value=True), \
             patch("issabel_upload_ops.subprocess.run", return_value=_run_result()):
            ops.generate_config_backup(logger=logger)
        logger.warning.assert_not_called()

    def test_raises_with_the_real_reason_when_the_file_is_genuinely_not_produced(self):
        def fake_isfile(path):
            return path == "/usr/bin/issabel-helper"  # nunca o arquivo de backup

        with patch("issabel_upload_ops.os.path.isfile", side_effect=fake_isfile), \
             patch("issabel_upload_ops.subprocess.run", return_value=_run_result(returncode=1, stderr="boom")):
            with self.assertRaises(ops.IssabelUploadError) as ctx:
                ops.generate_config_backup()
        self.assertIn("boom", str(ctx.exception))

    def test_falls_back_to_stdout_when_the_error_is_written_there(self):
        def fake_isfile(path):
            return path == "/usr/bin/issabel-helper"  # nunca o arquivo de backup

        with patch("issabel_upload_ops.os.path.isfile", side_effect=fake_isfile), \
             patch("issabel_upload_ops.subprocess.run", return_value=_run_result(returncode=1, stdout="deu ruim")):
            with self.assertRaises(ops.IssabelUploadError) as ctx:
                ops.generate_config_backup()
        self.assertIn("deu ruim", str(ctx.exception))

    def test_names_the_exit_code_when_both_streams_are_silent_and_the_file_is_missing(self):
        # achado ao vivo: issabel-helper às vezes erra sem escrever nada em
        # NENHUM dos dois streams -- sem esse fallback, o usuário recebe só
        # o rótulo fixo do erro, sem pista nenhuma do que rolou.
        def fake_isfile(path):
            return path == "/usr/bin/issabel-helper"  # nunca o arquivo de backup

        with patch("issabel_upload_ops.os.path.isfile", side_effect=fake_isfile), \
             patch("issabel_upload_ops.subprocess.run", return_value=_run_result(returncode=1)):
            with self.assertRaises(ops.IssabelUploadError) as ctx:
                ops.generate_config_backup()
        self.assertIn("issabel-helper", str(ctx.exception))
        self.assertIn("código 1", str(ctx.exception))


class ArchiveRecentRecordingsTest(unittest.TestCase):
    def test_archives_only_the_days_that_exist_on_disk(self):
        today = datetime.date(2026, 9, 4)
        existing = {
            "/var/spool/asterisk/monitor/2026/09/03",  # ontem -- existe
        }
        with patch("issabel_upload_ops.datetime") as mock_dt, \
             patch("issabel_upload_ops.os.path.isdir", side_effect=lambda p: p in existing), \
             patch("issabel_upload_ops.tarfile.open") as mock_tar_open:
            mock_dt.date.today.return_value = today
            mock_dt.timedelta = datetime.timedelta
            archives = ops.archive_recent_recordings("/tmp/xyz")

        self.assertEqual(len(archives), 1)
        local, remote = archives[0]
        self.assertEqual(local, "/tmp/xyz/recordings-1d.tar.gz")
        self.assertEqual(remote, "/recordings/2026/09/03")
        mock_tar_open.assert_called_once_with(local, "w:gz")

    def test_empty_when_no_recent_recordings_exist(self):
        with patch("issabel_upload_ops.os.path.isdir", return_value=False), \
             patch("issabel_upload_ops.tarfile.open") as mock_tar_open:
            archives = ops.archive_recent_recordings("/tmp/xyz")
        self.assertEqual(archives, [])
        mock_tar_open.assert_not_called()


class ExportAndUploadTest(unittest.TestCase):
    def test_requires_at_least_one_of_configuration_or_recordings(self):
        with self.assertRaises(ops.IssabelUploadError):
            ops.export_and_upload("http://uoe.example/v1/upload", "tok", configuration=False, recordings=False)

    def test_configuration_only_uploads_and_cleans_up_on_success(self):
        with patch("issabel_upload_ops.generate_config_backup", return_value="/var/www/backup/x.tar") as mock_gen, \
             patch("issabel_upload_ops.archive_recent_recordings") as mock_rec, \
             patch("issabel_upload_ops.subprocess.run", return_value=_run_result()) as mock_run, \
             patch("issabel_upload_ops.os.path.isfile", return_value=True), \
             patch("issabel_upload_ops.os.remove") as mock_remove:
            ops.export_and_upload("http://uoe.example/v1/upload", "tok123", configuration=True, recordings=False)

        mock_gen.assert_called_once_with(logger=None)
        mock_rec.assert_not_called()
        upload_call = mock_run.call_args
        self.assertEqual(upload_call.args[0][0], "pbackup")
        files_index = upload_call.args[0].index("--files") + 1
        self.assertEqual(upload_call.args[0][files_index], "/var/www/backup/x.tar:/configuration")
        self.assertIn("--to", upload_call.args[0])
        self.assertEqual(upload_call.args[0][upload_call.args[0].index("--to") + 1], "http://uoe.example/v1/upload:/")
        mock_remove.assert_called_once_with("/var/www/backup/x.tar")

    def test_recordings_only_never_touches_issabel_helper(self):
        with patch("issabel_upload_ops.generate_config_backup") as mock_gen, \
             patch("issabel_upload_ops.archive_recent_recordings", return_value=[("/tmp/x/r1.tar.gz", "/recordings/2026/09/03")]), \
             patch("issabel_upload_ops.subprocess.run", return_value=_run_result()) as mock_run:
            ops.export_and_upload("http://uoe.example/v1/upload", "tok123", configuration=False, recordings=True)

        mock_gen.assert_not_called()
        files_index = mock_run.call_args.args[0].index("--files") + 1
        self.assertEqual(mock_run.call_args.args[0][files_index], "/tmp/x/r1.tar.gz:/recordings/2026/09/03")

    def test_combines_configuration_and_recordings_in_one_upload_call(self):
        with patch("issabel_upload_ops.generate_config_backup", return_value="/var/www/backup/x.tar"), \
             patch(
                 "issabel_upload_ops.archive_recent_recordings",
                 return_value=[("/tmp/x/r1.tar.gz", "/recordings/2026/09/03")],
             ), \
             patch("issabel_upload_ops.subprocess.run", return_value=_run_result()) as mock_run, \
             patch("issabel_upload_ops.os.path.isfile", return_value=True), \
             patch("issabel_upload_ops.os.remove"):
            ops.export_and_upload("http://uoe.example/v1/upload", "tok123", configuration=True, recordings=True)

        self.assertEqual(mock_run.call_count, 1)
        files_index = mock_run.call_args.args[0].index("--files") + 1
        files_arg = mock_run.call_args.args[0][files_index]
        self.assertIn("/tmp/x/r1.tar.gz:/recordings/2026/09/03", files_arg)
        self.assertIn("/var/www/backup/x.tar:/configuration", files_arg)

    def test_upload_failure_raises_and_keeps_the_config_file(self):
        with patch("issabel_upload_ops.generate_config_backup", return_value="/var/www/backup/x.tar"), \
             patch("issabel_upload_ops.subprocess.run", return_value=_run_result(returncode=1, stderr="401")), \
             patch("issabel_upload_ops.os.remove") as mock_remove:
            with self.assertRaises(ops.IssabelUploadError) as ctx:
                ops.export_and_upload("http://uoe.example/v1/upload", "tok123", configuration=True, recordings=False)
        self.assertIn("401", str(ctx.exception))
        mock_remove.assert_not_called()

    def test_forwards_the_logger_to_generate_config_backup(self):
        logger = Mock()
        with patch("issabel_upload_ops.generate_config_backup", return_value="/var/www/backup/x.tar") as mock_gen, \
             patch("issabel_upload_ops.subprocess.run", return_value=_run_result()), \
             patch("issabel_upload_ops.os.path.isfile", return_value=True), \
             patch("issabel_upload_ops.os.remove"):
            ops.export_and_upload("http://uoe.example/v1/upload", "tok123", configuration=True, logger=logger)
        mock_gen.assert_called_once_with(logger=logger)

    def test_a_silent_pbackup_failure_still_names_the_exit_code(self):
        # achado ao vivo (2026-09): "Error: falha ao enviar o backup pro
        # UOE" sem nenhum detalhe -- pbackup saiu != 0 sem escrever nada em
        # stdout/stderr (ex.: host de upload não resolve via DNS).
        with patch("issabel_upload_ops.generate_config_backup", return_value="/var/www/backup/x.tar"), \
             patch("issabel_upload_ops.subprocess.run", return_value=_run_result(returncode=1)), \
             patch("issabel_upload_ops.os.remove") as mock_remove:
            with self.assertRaises(ops.IssabelUploadError) as ctx:
                ops.export_and_upload("http://uoe.example/v1/upload", "tok123", configuration=True, recordings=False)
        self.assertIn("pbackup", str(ctx.exception))
        self.assertIn("código 1", str(ctx.exception))
        mock_remove.assert_not_called()


if __name__ == "__main__":
    unittest.main()
