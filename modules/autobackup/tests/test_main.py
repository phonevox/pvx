import tempfile
import unittest
from unittest.mock import patch

from click.testing import CliRunner

import issabel_upload_ops
import magnus_upload_ops
import pbackup_ops
import uoe_client
from main import _read_secret_file, _resolve_schedule, _resolve_script, cli

CENTRAL = "uoe_svc_" + "A" * 43
KEY = "uoe_prv_" + "B" * 43


def _secret_file(content):
    f = tempfile.NamedTemporaryFile(mode="w", suffix=".secret", delete=False)
    f.write(content)
    f.close()
    return f.name


KEY_FILE = _secret_file(KEY)
TOKEN_FILE = _secret_file(CENTRAL)
JWT_FILE = _secret_file("eyJhbGciOiJIUzI1NiJ9.eyJ1c2VybmFtZSI6ImEifQ.assinatura")
PASSWORD_FILE = _secret_file("rootpw")  # usado só no teste do _read_secret_file


def _without_flag(args, flag):
    # remove só o par <flag> <valor>
    result = list(args)
    if flag in result:
        i = result.index(flag)
        del result[i : i + 2]
    return result


BASE_SETUP_ARGS = [
    "setup",
    "--account-mode", "create",
    "--root-path", "clientes/1-2-empresa",
    "--provisioning-key-file", KEY_FILE,
    "--script", "issabel",
    "--issabel-config-only",
    "--cron-minute", "25",
    "--cron-hour", "2",
]
TOKEN_SETUP_ARGS = [
    "setup",
    "--account-mode", "token",
    "--token-file", TOKEN_FILE,
    "--script", "issabel",
    "--issabel-config-only",
    "--cron-minute", "25",
    "--cron-hour", "2",
]


class ReadSecretFileTest(unittest.TestCase):
    def test_reads_and_strips_the_file_content(self):
        self.assertEqual(_read_secret_file(PASSWORD_FILE), "rootpw")

    def test_none_when_no_path_given(self):
        self.assertIsNone(_read_secret_file(None))


class ResolveScriptTest(unittest.TestCase):
    # pedido ao vivo: rótulos "IssabelPBX"/"MagnusBilling"/"Definir script..."
    # (não mais "Issabel (config + gravações)"/"Comando customizado"), e
    # escolher IssabelPBX abre um submenu -- só config (padrão) ou +gravações.
    def test_headless_with_issabel_flag_defaults_to_config_only(self):
        script, custom, recordings, split = _resolve_script("issabel", None, None, None, interactive=False)
        self.assertEqual(script, "issabel")
        self.assertFalse(recordings)

    def test_headless_respects_explicit_recordings_flag(self):
        script, custom, recordings, split = _resolve_script("issabel", None, True, None, interactive=False)
        self.assertTrue(recordings)

    def test_magnus_never_asks_the_issabel_submenu(self):
        with patch("main.ask_select") as mock_select:
            script, custom, recordings, split = _resolve_script("magnus", None, None, None, interactive=True)
        self.assertEqual(script, "magnus")
        self.assertIsNone(recordings)
        mock_select.assert_not_called()

    def test_interactive_offers_the_new_top_level_labels(self):
        with patch("main.ask_select", return_value=None) as mock_select:
            _resolve_script(None, None, None, None, interactive=True)
        choices = mock_select.call_args.args[1]
        self.assertEqual(choices, ["IssabelPBX", "MagnusBilling", "Definir script..."])

    def test_choosing_issabel_opens_the_config_vs_recordings_submenu(self):
        with patch(
            "main.ask_select",
            side_effect=["IssabelPBX", "Somente configurações"],
        ) as mock_select:
            script, custom, recordings, split = _resolve_script(None, None, None, None, interactive=True)
        self.assertEqual(script, "issabel")
        self.assertFalse(recordings)
        submenu_choices = mock_select.call_args_list[1].args[1]
        self.assertEqual(submenu_choices, ["Somente configurações", "Configurações e gravações"])

    def test_choosing_recordings_in_the_submenu(self):
        with patch(
            "main.ask_select",
            side_effect=["IssabelPBX", "Configurações e gravações"],
        ):
            script, custom, recordings, split = _resolve_script(None, None, None, None, interactive=True)
        self.assertTrue(recordings)

    def test_escaping_the_issabel_submenu_aborts_cleanly(self):
        with patch("main.ask_select", side_effect=["IssabelPBX", None]):
            script, custom, recordings, split = _resolve_script(None, None, None, None, interactive=True)
        self.assertIsNone(script)

    def test_choosing_magnusbilling_opens_the_native_vs_pvx_submenu(self):
        with patch(
            "main.ask_select",
            side_effect=["MagnusBilling", "magnus.sh"],
        ) as mock_select:
            script, custom, recordings, split = _resolve_script(None, None, None, None, interactive=True)
        self.assertEqual(script, "magnus")
        submenu_call = mock_select.call_args_list[1]
        self.assertEqual(submenu_call.args[1], ["magnus.sh", "pvx magnus"])
        self.assertEqual(submenu_call.kwargs.get("default"), "pvx magnus")

    def test_choosing_pvx_magnus_in_the_submenu(self):
        with patch("main.ask_select", side_effect=["MagnusBilling", "pvx magnus", "Arquivo único (config + sons)"]):
            script, custom, recordings, split = _resolve_script(None, None, None, None, interactive=True)
        self.assertEqual(script, "magnus-pvx")
        self.assertFalse(split)

    def test_escaping_the_magnusbilling_submenu_aborts_cleanly(self):
        with patch("main.ask_select", side_effect=["MagnusBilling", None]):
            script, custom, recordings, split = _resolve_script(None, None, None, None, interactive=True)
        self.assertIsNone(script)

    # pedido ao vivo: bkp do magnus (pvx) em arquivos separados em vez de um
    # único .tgz -- mesma ideia do submenu config-vs-recordings do issabel.
    def test_magnus_pvx_opens_the_split_submenu(self):
        with patch(
            "main.ask_select",
            side_effect=["MagnusBilling", "pvx magnus", "Arquivos separados (config, gravações e sons)"],
        ) as mock_select:
            script, custom, recordings, split = _resolve_script(None, None, None, None, interactive=True)
        self.assertEqual(script, "magnus-pvx")
        self.assertTrue(split)
        submenu_call = mock_select.call_args_list[2]
        self.assertEqual(
            submenu_call.args[1],
            ["Arquivo único (config + sons)", "Arquivos separados (config, gravações e sons)"],
        )

    def test_magnus_native_never_asks_the_split_submenu(self):
        with patch("main.ask_select", side_effect=["MagnusBilling", "magnus.sh"]) as mock_select:
            script, custom, recordings, split = _resolve_script(None, None, None, None, interactive=True)
        self.assertEqual(script, "magnus")
        self.assertEqual(mock_select.call_count, 2)

    def test_headless_magnus_pvx_defaults_to_single_file(self):
        script, custom, recordings, split = _resolve_script("magnus-pvx", None, None, None, interactive=False)
        self.assertFalse(split)

    def test_headless_respects_explicit_split_flag(self):
        script, custom, recordings, split = _resolve_script("magnus-pvx", None, None, True, interactive=False)
        self.assertTrue(split)

    def test_escaping_the_split_submenu_aborts_cleanly(self):
        with patch("main.ask_select", side_effect=["MagnusBilling", "pvx magnus", None]):
            script, custom, recordings, split = _resolve_script(None, None, None, None, interactive=True)
        self.assertIsNone(script)


class ResolveScheduleTest(unittest.TestCase):
    # pedido ao vivo: nada de horário fixo sugerido -- toda cron nova cai num
    # horário diferente, pra não empilhar todo mundo rodando às 2h.
    def test_suggests_a_random_minute_and_hour_within_range(self):
        with patch("main.ask_text", side_effect=lambda _msg, default: default), \
             patch("main.random.randint", side_effect=[42, 3]) as mock_randint:
            minute, hour = _resolve_schedule(None, None, interactive=True)
        self.assertEqual(minute, "42")
        self.assertEqual(hour, "3")
        mock_randint.assert_any_call(0, 59)
        mock_randint.assert_any_call(0, 6)

    def test_explicit_values_skip_the_suggestion(self):
        with patch("main.random.randint") as mock_randint:
            minute, hour = _resolve_schedule("25", "2", interactive=True)
        self.assertEqual((minute, hour), ("25", "2"))
        mock_randint.assert_not_called()


class SetupCommandTest(unittest.TestCase):
    def _invoke(self, args, is_tty=False, pbackup_root="/root/pbackup", pbackup_version=(1, 3, 2),
                provision_side_effect=None, cron=None):
        with patch("main._is_interactive", return_value=is_tty), \
             patch("main.pbackup_ops.find_install", return_value=pbackup_root), \
             patch("main.pbackup_ops.installed_version", return_value=pbackup_version), \
             patch(
                 "main.pbackup_ops.is_supported",
                 return_value=pbackup_version is not None and pbackup_version >= pbackup_ops.MIN_VERSION,
             ), \
             patch("main.pbackup_ops.fresh_install", return_value="/opt/pbackup") as mock_fresh, \
             patch("main.pbackup_ops.update_in_place") as mock_update, \
             patch("main.crontab.read_crontab", return_value=list(cron or [])), \
             patch("main.crontab.write_crontab") as mock_write_crontab, \
             patch(
                 "main.uoe_client.provision_central",
                 side_effect=provision_side_effect or (lambda key, name, root: {"token": CENTRAL, "account": {"name": name}}),
             ) as mock_provision, \
             patch("main.state.save") as mock_state_save, \
             patch("main.AutobackupModule.get_logger"):
            result = CliRunner().invoke(cli.cli_group(), args)
            return result, {
                "fresh_install": mock_fresh, "update_in_place": mock_update,
                "write_crontab": mock_write_crontab, "state_save": mock_state_save, "provision": mock_provision,
            }

    # ---- criar a central com a chave de provisionamento ----
    def test_create_provisions_the_central_and_writes_cron_and_state(self):
        result, mocks = self._invoke(BASE_SETUP_ARGS)
        self.assertEqual(result.exit_code, 0, result.output)
        mocks["provision"].assert_called_once_with(KEY, "1-2-empresa", "clientes/1-2-empresa")

        cron_lines = mocks["write_crontab"].call_args.args[0]
        self.assertIn("# gerenciado pelo pvx autobackup", cron_lines[-2])
        self.assertIn("25 2 * * *", cron_lines[-1])
        self.assertIn("issabel-upload", cron_lines[-1])
        self.assertIn("https://uoe.interno.falevox.com.br/v1/upload", cron_lines[-1])
        self.assertIn(CENTRAL, cron_lines[-1])

        saved = mocks["state_save"].call_args.args[1]
        self.assertEqual(saved["central"], "1-2-empresa")
        self.assertEqual(saved["token"], CENTRAL)
        self.assertEqual(saved["root_path"], "clientes/1-2-empresa")
        self.assertNotIn(KEY, str(saved))  # a chave nunca fica na central

    def test_central_name_flag_overrides_the_suggestion(self):
        result, mocks = self._invoke(BASE_SETUP_ARGS + ["--central-name", "matriz-sp"])
        self.assertEqual(result.exit_code, 0, result.output)
        mocks["provision"].assert_called_once_with(KEY, "matriz-sp", "clientes/1-2-empresa")

    def test_invalid_central_name_is_refused_before_calling_the_uoe(self):
        result, mocks = self._invoke(BASE_SETUP_ARGS + ["--central-name", "Matriz SP"])
        self.assertNotEqual(result.exit_code, 0)
        mocks["provision"].assert_not_called()

    def test_something_that_is_not_a_provisioning_key_is_refused(self):
        args = _without_flag(BASE_SETUP_ARGS, "--provisioning-key-file") + ["--provisioning-key-file", TOKEN_FILE]
        result, mocks = self._invoke(args)
        self.assertNotEqual(result.exit_code, 0)
        self.assertIn("uoe_prv_", result.output)
        mocks["provision"].assert_not_called()

    def test_existing_central_explains_how_to_use_its_token_instead(self):
        result, mocks = self._invoke(BASE_SETUP_ARGS, provision_side_effect=uoe_client.UOEError(409, '{"error":"existe"}'))
        self.assertNotEqual(result.exit_code, 0)
        self.assertNotIn("Traceback", result.output)
        self.assertIn("já existe", result.output)
        self.assertIn("token", result.output)
        mocks["state_save"].assert_not_called()

    def test_revoked_or_unknown_key_says_so(self):
        result, _ = self._invoke(BASE_SETUP_ARGS, provision_side_effect=uoe_client.UOEError(401, '{"message":"Invalid token"}'))
        self.assertNotEqual(result.exit_code, 0)
        self.assertIn("chave", result.output.lower())

    def test_headless_create_without_key_file_is_an_error(self):
        result, mocks = self._invoke(_without_flag(BASE_SETUP_ARGS, "--provisioning-key-file"))
        self.assertNotEqual(result.exit_code, 0)
        mocks["provision"].assert_not_called()

    def test_interactive_create_asks_the_key_with_a_hidden_prompt(self):
        args = _without_flag(BASE_SETUP_ARGS, "--provisioning-key-file")
        with patch("main.ask_password", return_value=KEY) as mock_password, \
             patch("main.ask_text", return_value="1-2-empresa"):
            result, mocks = self._invoke(args, is_tty=True)
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("chave de provisionamento", mock_password.call_args.args[0].lower())
        mocks["provision"].assert_called_once()

    def test_interactive_create_suggests_the_central_name_from_the_root_path(self):
        with patch("main.ask_text", return_value="1-2-empresa") as mock_text:
            result, _ = self._invoke(BASE_SETUP_ARGS, is_tty=True)
        self.assertEqual(result.exit_code, 0, result.output)
        name_prompt = [c for c in mock_text.call_args_list if "central" in c.args[0].lower()][0]
        self.assertEqual(name_prompt.kwargs.get("default"), "1-2-empresa")

    def test_headless_create_requires_root_path(self):
        result, mocks = self._invoke(_without_flag(BASE_SETUP_ARGS, "--root-path"))
        self.assertNotEqual(result.exit_code, 0)
        mocks["provision"].assert_not_called()

    # ---- token de uma central já criada no painel ----
    def test_token_mode_uses_the_token_and_never_calls_the_uoe(self):
        result, mocks = self._invoke(TOKEN_SETUP_ARGS)
        self.assertEqual(result.exit_code, 0, result.output)
        mocks["provision"].assert_not_called()
        saved = mocks["state_save"].call_args.args[1]
        self.assertEqual(saved["token"], CENTRAL)
        self.assertIn(CENTRAL, mocks["write_crontab"].call_args.args[0][-1])

    def test_token_mode_refuses_an_old_user_token(self):
        args = _without_flag(TOKEN_SETUP_ARGS, "--token-file") + ["--token-file", JWT_FILE]
        result, mocks = self._invoke(args)
        self.assertNotEqual(result.exit_code, 0)
        self.assertIn("uoe_svc_", result.output)
        mocks["state_save"].assert_not_called()

    def test_token_mode_prompts_for_the_token_when_interactive(self):
        args = _without_flag(TOKEN_SETUP_ARGS, "--token-file")
        with patch("main.ask_password", return_value=CENTRAL) as mock_password:
            result, mocks = self._invoke(args, is_tty=True)
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("uoe_svc_", mock_password.call_args.args[0])
        self.assertEqual(mocks["state_save"].call_args.args[1]["token"], CENTRAL)

    def test_token_mode_headless_without_token_file_is_an_error(self):
        result, _ = self._invoke(_without_flag(TOKEN_SETUP_ARGS, "--token-file"))
        self.assertNotEqual(result.exit_code, 0)

    # ---- qual modo ----
    def test_interactive_asks_create_vs_token_defaulting_to_create(self):
        args = _without_flag(BASE_SETUP_ARGS, "--account-mode")
        with patch("main.ask_select", return_value="Criar a central no UOE (chave de provisionamento)") as mock_select, \
             patch("main.ask_text", return_value="1-2-empresa"):
            result, mocks = self._invoke(args, is_tty=True)
        self.assertEqual(result.exit_code, 0, result.output)
        call = mock_select.call_args_list[0]
        self.assertEqual(call.args[1], [
            "Criar a central no UOE (chave de provisionamento)",
            "Usar o token de uma central já criada no painel",
        ])
        self.assertEqual(call.kwargs.get("default"), "Criar a central no UOE (chave de provisionamento)")
        mocks["provision"].assert_called_once()

    def test_escaping_the_mode_menu_aborts_cleanly(self):
        args = _without_flag(BASE_SETUP_ARGS, "--account-mode")
        with patch("main.ask_select", return_value=None):
            result, mocks = self._invoke(args, is_tty=True)
        self.assertEqual(result.exit_code, 0, result.output)
        mocks["provision"].assert_not_called()
        mocks["state_save"].assert_not_called()

    def test_headless_mode_is_inferred_from_the_file_given(self):
        result, mocks = self._invoke(_without_flag(TOKEN_SETUP_ARGS, "--account-mode"))
        self.assertEqual(result.exit_code, 0, result.output)
        mocks["provision"].assert_not_called()
        result, mocks = self._invoke(_without_flag(BASE_SETUP_ARGS, "--account-mode"))
        self.assertEqual(result.exit_code, 0, result.output)
        mocks["provision"].assert_called_once()

    def test_headless_without_mode_or_files_is_an_error(self):
        args = _without_flag(_without_flag(BASE_SETUP_ARGS, "--account-mode"), "--provisioning-key-file")
        result, _ = self._invoke(args)
        self.assertNotEqual(result.exit_code, 0)

    # ---- horário: reaproveita o da linha antiga ----
    def test_reuses_the_schedule_of_the_old_uoe_line(self):
        old = "40 3 * * * bash /root/pbackup/scripts/issabel.sh -t http://uoe.interno.falevox.com.br/v1/upload:/ --token eyJ"
        args = _without_flag(_without_flag(TOKEN_SETUP_ARGS, "--cron-minute"), "--cron-hour")
        result, mocks = self._invoke(args, cron=[old])
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertTrue(mocks["write_crontab"].call_args.args[0][-1].startswith("40 3 * * * "))

    def test_interactive_offers_the_old_schedule_as_default(self):
        old = "40 3 * * * bash issabel.sh -t http://uoe/v1/upload:/ --token eyJ"
        args = _without_flag(_without_flag(TOKEN_SETUP_ARGS, "--cron-minute"), "--cron-hour")
        with patch("main.ask_text", side_effect=lambda prompt, default=None: default) as mock_text, \
             patch("main.ask_checkbox", return_value=[]):
            result, _ = self._invoke(args, is_tty=True, cron=[old])
        self.assertEqual(result.exit_code, 0, result.output)
        defaults = [c.kwargs.get("default") for c in mock_text.call_args_list]
        self.assertEqual(defaults, ["40", "3"])

    # ---- pbackup e pausa (sem mudança) ----
    def test_installs_pbackup_when_missing(self):
        result, mocks = self._invoke(BASE_SETUP_ARGS, pbackup_root=None, pbackup_version=None)
        self.assertEqual(result.exit_code, 0, result.output)
        mocks["fresh_install"].assert_called_once()
        mocks["update_in_place"].assert_not_called()

    def test_updates_pbackup_when_below_minimum_version(self):
        result, mocks = self._invoke(BASE_SETUP_ARGS, pbackup_version=(1, 0, 0))
        self.assertEqual(result.exit_code, 0, result.output)
        mocks["update_in_place"].assert_called_once_with("/root/pbackup")
        mocks["fresh_install"].assert_not_called()

    @patch("main.widgets.pause")
    def test_pauses_when_interactive(self, mock_pause):
        with patch("main.ask_text", return_value="1-2-empresa"):
            result, _ = self._invoke(BASE_SETUP_ARGS, is_tty=True)
        self.assertEqual(result.exit_code, 0, result.output)
        mock_pause.assert_called_once_with()

    @patch("main.widgets.pause")
    def test_does_not_pause_when_not_interactive(self, mock_pause):
        result, _ = self._invoke(BASE_SETUP_ARGS, is_tty=False)
        self.assertEqual(result.exit_code, 0, result.output)
        mock_pause.assert_not_called()


class TokenCommandTest(unittest.TestCase):
    # troca o token da central (gerado de novo no painel) e reescreve a cron com o
    # mesmo horário e as mesmas opções -- também é como uma central antiga passa pro https.
    SAVED = {
        "central": "1-2-empresa", "token": "uoe_svc_" + "Z" * 43, "root_path": "clientes/1-2-empresa",
        "script": "issabel", "custom_command": None, "pbackup_root": "/root/pbackup",
        "cron_minute": "25", "cron_hour": "2",
    }
    OLD_STATE = {
        "username": "empresa", "token": "eyJ.antigo.jwt", "root_path": "clientes/1-2-empresa",
        "script": "issabel", "custom_command": None, "pbackup_root": "/root/pbackup",
        "cron_minute": "25", "cron_hour": "2",
    }
    _UNSET = object()

    def _invoke(self, args, is_tty=False, saved=_UNSET):
        if saved is self._UNSET:
            saved = self.SAVED
        with patch("main._is_interactive", return_value=is_tty), \
             patch("main.state.load", return_value=saved), \
             patch("main.state.save") as mock_save, \
             patch("main.crontab.read_crontab", return_value=[]), \
             patch("main.crontab.write_crontab") as mock_write, \
             patch("main.AutobackupModule.get_logger"):
            result = CliRunner().invoke(cli.cli_group(), args)
            return result, {"save": mock_save, "write_crontab": mock_write}

    def test_requires_existing_setup(self):
        result, _ = self._invoke(["token", "--token-file", TOKEN_FILE], saved=None)
        self.assertNotEqual(result.exit_code, 0)

    def test_updates_token_in_state_and_cron_keeping_the_schedule(self):
        result, mocks = self._invoke(["token", "--token-file", TOKEN_FILE])
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(mocks["save"].call_args.args[1]["token"], CENTRAL)
        line = mocks["write_crontab"].call_args.args[0][-1]
        self.assertTrue(line.startswith("25 2 * * * "))
        self.assertIn(CENTRAL, line)
        self.assertIn("https://uoe.interno.falevox.com.br/v1/upload", line)

    def test_migrates_a_central_set_up_with_an_old_user_account(self):
        result, mocks = self._invoke(["token", "--token-file", TOKEN_FILE], saved=self.OLD_STATE)
        self.assertEqual(result.exit_code, 0, result.output)
        saved = mocks["save"].call_args.args[1]
        self.assertEqual(saved["token"], CENTRAL)
        self.assertNotIn("username", saved)

    def test_refuses_something_that_is_not_a_central_token(self):
        result, mocks = self._invoke(["token", "--token-file", JWT_FILE])
        self.assertNotEqual(result.exit_code, 0)
        self.assertIn("uoe_svc_", result.output)
        mocks["save"].assert_not_called()

    @patch("main.ask_password", return_value=None)
    def test_escaping_the_token_prompt_aborts_cleanly(self, mock_password):
        result, mocks = self._invoke(["token"], is_tty=True)
        self.assertEqual(result.exit_code, 0, result.output)
        mocks["save"].assert_not_called()

    def test_relogin_still_works_as_an_alias(self):
        # o marcador antigo da cron mandava usar `pvx autobackup relogin`
        result, mocks = self._invoke(["relogin", "--token-file", TOKEN_FILE])
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(mocks["save"].call_args.args[1]["token"], CENTRAL)

    @patch("main.widgets.pause")
    def test_pauses_when_interactive(self, mock_pause):
        result, _ = self._invoke(["token", "--token-file", TOKEN_FILE], is_tty=True)
        self.assertEqual(result.exit_code, 0, result.output)
        mock_pause.assert_called_once_with()


class RemoveCommandTest(unittest.TestCase):
    MANAGED_LINE = "25 2 * * * bash issabel.sh --token abcdefgh1234"

    def _invoke(self, args, is_tty=False, saved=None, managed=None):
        with patch("main._is_interactive", return_value=is_tty), \
             patch("main.state.load", return_value=saved), \
             patch("main.state.remove") as mock_remove_state, \
             patch("main.crontab.read_crontab", return_value=["x", managed] if managed else []), \
             patch(
                 "main.crontab.find_managed_entry",
                 return_value=(1, managed) if managed else None,
             ), \
             patch("main.crontab.remove_managed_entry", return_value=([], True)) as mock_remove_entry, \
             patch("main.crontab.write_crontab") as mock_write, \
             patch("main.AutobackupModule.get_logger"):
            result = CliRunner().invoke(cli.cli_group(), args)
            return result, {"remove_state": mock_remove_state, "remove_entry": mock_remove_entry, "write_crontab": mock_write}

    def test_reports_nothing_to_remove(self):
        result, mocks = self._invoke(["remove", "--yes"], saved=None, managed=None)
        self.assertEqual(result.exit_code, 0, result.output)
        mocks["remove_state"].assert_not_called()

    def test_yes_flag_skips_confirmation_and_removes(self):
        result, mocks = self._invoke(["remove", "--yes"], saved={"central": "empresa"}, managed=self.MANAGED_LINE)
        self.assertEqual(result.exit_code, 0, result.output)
        mocks["remove_entry"].assert_called_once()
        mocks["remove_state"].assert_called_once()

    def test_points_to_the_panel_to_revoke_the_central(self):
        # a central não alcança as rotas de admin do UOE: revogar/apagar é no painel
        result, _ = self._invoke(["remove", "--yes"], saved={"central": "empresa"}, managed=self.MANAGED_LINE)
        self.assertIn("painel", result.output)

    def test_declining_confirmation_removes_nothing(self):
        with patch("main.ask_confirm", return_value=False):
            result, mocks = self._invoke(
                ["remove"], is_tty=True, saved={"central": "empresa"}, managed=self.MANAGED_LINE,
            )
        self.assertEqual(result.exit_code, 0, result.output)
        mocks["remove_state"].assert_not_called()

    def test_never_shows_the_full_token_when_confirming(self):
        result, _ = self._invoke(["remove", "--yes"], saved={"central": "empresa"}, managed=self.MANAGED_LINE)
        self.assertNotIn("abcdefgh1234", result.output)

    @patch("main.widgets.pause")
    def test_pauses_when_interactive_even_with_nothing_to_remove(self, mock_pause):
        result, _ = self._invoke(["remove", "--yes"], is_tty=True, saved=None, managed=None)
        self.assertEqual(result.exit_code, 0, result.output)
        mock_pause.assert_called_once_with()


class CheckCommandTest(unittest.TestCase):
    def _invoke(self, is_tty=False, saved=None, managed=None):
        with patch("main._is_interactive", return_value=is_tty), \
             patch("main.state.load", return_value=saved), \
             patch("main.crontab.read_crontab", return_value=[]), \
             patch("main.crontab.find_managed_entry", return_value=managed):
            return CliRunner().invoke(cli.cli_group(), ["check"])

    def test_reports_not_configured_when_no_state(self):
        result = self._invoke(saved=None)
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("não configurado", result.output.lower())

    def test_shows_a_title_header(self):
        result = self._invoke(saved=None)
        self.assertIn("pvx > autobackup > check", result.output)

    def test_not_configured_is_a_warning_not_an_error(self):
        # achado ao vivo: "ainda não configurado" saía vermelho (mesmo nível
        # visual de um erro de verdade) -- nada quebrou, só falta rodar o
        # setup. Isso é aviso, não erro.
        with patch("main.widgets.check_result") as mock_check_result, \
             patch("main._is_interactive", return_value=False), \
             patch("main.state.load", return_value=None):
            CliRunner().invoke(cli.cli_group(), ["check"])
        mock_check_result.assert_called_once()
        self.assertEqual(mock_check_result.call_args.args[1], "warn")

    def test_fully_configured_is_a_success(self):
        saved = {"central": "empresa", "root_path": "x", "script": "issabel", "cron_minute": "0", "cron_hour": "2"}
        with patch("main.widgets.check_result") as mock_check_result, \
             patch("main._is_interactive", return_value=False), \
             patch("main.state.load", return_value=saved), \
             patch("main.crontab.read_crontab", return_value=[]), \
             patch("main.crontab.find_managed_entry", return_value=(1, "0 2 * * * bash issabel.sh")):
            CliRunner().invoke(cli.cli_group(), ["check"])
        levels = [call.args[1] for call in mock_check_result.call_args_list]
        self.assertEqual(levels, ["ok"])

    @patch("main.widgets.pause")
    def test_pauses_when_interactive(self, mock_pause):
        self._invoke(is_tty=True, saved=None)
        mock_pause.assert_called_once_with()

    @patch("main.widgets.pause")
    def test_does_not_pause_when_not_interactive(self, mock_pause):
        self._invoke(is_tty=False, saved=None)
        mock_pause.assert_not_called()

    def test_shows_state_and_redacts_the_token_in_the_cron_line(self):
        saved = {
            "central": "empresa", "root_path": "clientes/1-2-empresa", "script": "issabel",
            "cron_minute": "25", "cron_hour": "2",
        }
        result = self._invoke(saved=saved, managed=(1, "25 2 * * * bash issabel.sh --token abcdefgh1234"))
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("empresa", result.output)
        self.assertIn("clientes/1-2-empresa", result.output)
        self.assertNotIn("abcdefgh1234", result.output)

    def test_warns_when_managed_entry_is_missing_despite_saved_state(self):
        saved = {"central": "empresa", "root_path": "x", "script": "issabel", "cron_minute": "0", "cron_hour": "2"}
        result = self._invoke(saved=saved, managed=None)
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("não encontrada", result.output.lower())

    def test_missing_managed_entry_uses_warning_level(self):
        saved = {"central": "empresa", "root_path": "x", "script": "issabel", "cron_minute": "0", "cron_hour": "2"}
        with patch("main.widgets.check_result") as mock_check_result, \
             patch("main._is_interactive", return_value=False), \
             patch("main.state.load", return_value=saved), \
             patch("main.crontab.read_crontab", return_value=[]), \
             patch("main.crontab.find_managed_entry", return_value=None):
            CliRunner().invoke(cli.cli_group(), ["check"])
        levels = [call.args[1] for call in mock_check_result.call_args_list]
        self.assertEqual(levels, ["ok", "warn"])


class MagnusUploadCommandTest(unittest.TestCase):
    # comando alvo da cron gerada por backup_scripts pro script "magnus-pvx"
    # -- roda sem terminal (via cron), nunca deve pausar nem exigir --yes.
    def _invoke(self, args=None, error=None):
        args = args or ["magnus-upload", "--upload-url", "http://uoe.example/v1/upload", "--token", "tok123"]
        with patch("main.magnus_upload_ops.export_and_upload", side_effect=error) as mock_export, \
             patch("main.AutobackupModule.get_logger"), \
             patch("main.widgets.pause") as mock_pause:
            result = CliRunner().invoke(cli.cli_group(), args)
            return result, mock_export, mock_pause

    def test_calls_export_and_upload_with_the_given_args(self):
        result, mock_export, _ = self._invoke()
        self.assertEqual(result.exit_code, 0, result.output)
        mock_export.assert_called_once_with("http://uoe.example/v1/upload", "tok123", split=False)

    def test_split_flag_is_forwarded(self):
        result, mock_export, _ = self._invoke(
            args=["magnus-upload", "--upload-url", "http://uoe.example/v1/upload", "--token", "tok123", "--split"],
        )
        self.assertEqual(result.exit_code, 0, result.output)
        mock_export.assert_called_once_with("http://uoe.example/v1/upload", "tok123", split=True)

    def test_never_pauses_even_when_run_from_a_real_terminal(self):
        _, _, mock_pause = self._invoke()
        mock_pause.assert_not_called()

    def test_failure_becomes_a_clean_click_exception(self):
        result, _, _ = self._invoke(error=magnus_upload_ops.MagnusUploadError("falha ao gerar o backup: senha errada"))
        self.assertNotEqual(result.exit_code, 0)
        self.assertNotIn("Traceback", result.output)
        self.assertIn("senha errada", result.output)


class IssabelUploadCommandTest(unittest.TestCase):
    # comando alvo da cron gerada por backup_scripts pro script "issabel"
    # -- roda sem terminal (via cron), nunca deve pausar nem exigir --yes.
    def _invoke(self, args=None, error=None):
        args = args or ["issabel-upload", "--upload-url", "http://uoe.example/v1/upload", "--token", "tok123"]
        with patch("main.issabel_upload_ops.export_and_upload", side_effect=error) as mock_export, \
             patch("main.AutobackupModule.get_logger") as mock_get_logger, \
             patch("main.widgets.pause") as mock_pause:
            result = CliRunner().invoke(cli.cli_group(), args)
            return result, mock_export, mock_pause, mock_get_logger.return_value

    def test_defaults_to_configuration_only(self):
        result, mock_export, _, logger = self._invoke()
        self.assertEqual(result.exit_code, 0, result.output)
        mock_export.assert_called_once_with(
            "http://uoe.example/v1/upload", "tok123", configuration=True, recordings=False, logger=logger,
        )

    def test_recordings_flag_is_passed_through(self):
        result, mock_export, _, logger = self._invoke(args=[
            "issabel-upload", "--upload-url", "http://uoe.example/v1/upload", "--token", "tok123", "--recordings",
        ])
        self.assertEqual(result.exit_code, 0, result.output)
        mock_export.assert_called_once_with(
            "http://uoe.example/v1/upload", "tok123", configuration=True, recordings=True, logger=logger,
        )

    def test_never_pauses_even_when_run_from_a_real_terminal(self):
        _, _, mock_pause, _ = self._invoke()
        mock_pause.assert_not_called()

    def test_failure_becomes_a_clean_click_exception(self):
        result, _, _, _ = self._invoke(error=issabel_upload_ops.IssabelUploadError("falha ao enviar o backup: 401"))
        self.assertNotEqual(result.exit_code, 0)
        self.assertNotIn("Traceback", result.output)
        self.assertIn("401", result.output)


if __name__ == "__main__":
    unittest.main()
