import random
import sys

import click

from pvx import config as pvx_config
from pvx.interactive import widgets
from pvx.interactive.inputs import ask_checkbox, ask_confirm, ask_password, ask_select, ask_text
from pvx.modules.base import PvxModule

import backup_scripts
import crontab
import issabel_upload_ops
import magnus_upload_ops
import pbackup_ops
import state
import uoe_client

_STANDARD_ROOT_PATH_LABEL = "Convenção padrão (clientes/idcliente-idcontrato-empresa)"
_MANUAL_ROOT_PATH_LABEL = "Definir manualmente..."
_MAGNUS_MENU_SENTINEL = "_magnus_menu"
_SCRIPT_LABELS = {
    "IssabelPBX": "issabel",
    "MagnusBilling": _MAGNUS_MENU_SENTINEL,
    "Definir script...": "custom",
}
_ISSABEL_MODE_LABELS = {
    "Somente configurações": False,
    "Configurações e gravações": True,
}
_MAGNUS_MODE_LABELS = {
    "magnus.sh": "magnus",
    "pvx magnus": "magnus-pvx",
}
_MAGNUS_SPLIT_LABELS = {
    "Arquivo único (config + sons)": False,
    "Arquivos separados (config, gravações e sons)": True,
}
# UOE novo: a central tem conta própria (conta de serviço, token uoe_svc_...). Ou o técnico
# cria ela aqui com a chave de provisionamento (uoe_prv_..., só cria centrais), ou cola o
# token de uma central já criada no painel. Nenhuma senha de admin passa pela central.
_ACCOUNT_MODE_CREATE = "create"
_ACCOUNT_MODE_TOKEN = "token"
_CREATE_LABEL = "Criar a central no UOE (chave de provisionamento)"
_TOKEN_LABEL = "Usar o token de uma central já criada no painel"
_ACCOUNT_ACTION_LABELS = {_CREATE_LABEL: _ACCOUNT_MODE_CREATE, _TOKEN_LABEL: _ACCOUNT_MODE_TOKEN}
_CENTRAL_TOKEN_PROMPT = "Token da central (uoe_svc_...):"


def _is_interactive():
    return sys.stdin.isatty()


def _read_secret_file(path):
    # nunca senha/token em argumento de linha de comando (fica em ~/.bash_history,
    # ps aux, etc.) -- mesma convenção de scripts/publish.sh.
    if path is None:
        return None
    return open(path).read().strip()


def _state_path():
    path = pvx_config.modules_dir() / "autobackup" / "state"
    path.mkdir(parents=True, exist_ok=True)
    return path / "state.json"


def _redact(command):
    # nunca mostra o token inteiro na tela -- só sinaliza que ele existe ali.
    if "--token " not in command:
        return command
    head, _, rest = command.partition("--token ")
    token, _, tail = rest.partition(" ")
    shown = token[:8] + "..." if len(token) > 8 else "..."
    return f"{head}--token {shown}{(' ' + tail) if tail else ''}"


def _pbackup_version_str(version):
    return ".".join(str(p) for p in version) if version else "?"


def _ensure_pbackup(logger):
    pbackup_root = pbackup_ops.find_install()
    version = pbackup_ops.installed_version(pbackup_root) if pbackup_root else None

    if pbackup_root is None:
        with widgets.spinner("pbackup não encontrado -- instalando..."):
            pbackup_root = pbackup_ops.fresh_install()
        logger.info(f"pbackup instalado em {pbackup_root}.")
        widgets.success(f"pbackup instalado em {pbackup_root}.")
    elif not pbackup_ops.is_supported(version):
        with widgets.spinner(f"pbackup {_pbackup_version_str(version)} desatualizado -- atualizando..."):
            pbackup_ops.update_in_place(pbackup_root)
        logger.info(f"pbackup atualizado em {pbackup_root}.")
        widgets.success("pbackup atualizado.")
    else:
        widgets.state(f"pbackup {_pbackup_version_str(version)} ok ({pbackup_root}).", ok=True)

    return pbackup_root


def _review_legacy_cron(interactive):
    lines = crontab.read_crontab()
    candidates = crontab.find_legacy_candidates(lines)
    if not candidates or not interactive:
        return

    selected = ask_checkbox(
        "Rotinas de backup antigas encontradas na cron -- selecione as que quer remover "
        "(nenhuma pré-marcada, nada é apagado sem escolha explícita):",
        candidates,
    )
    if not selected:
        return

    lines = [line for line in lines if line.strip() not in selected]
    crontab.write_crontab(lines)
    widgets.success(f"{len(selected)} rotina(s) antiga(s) removida(s).")


def _resolve_root_path(root_path, id_cliente, id_contrato, empresa, interactive):
    if root_path:
        return root_path
    if id_cliente and id_contrato and empresa:
        return f"clientes/{id_cliente}-{id_contrato}-{empresa}"
    if not interactive:
        raise click.ClickException(
            "informe --root-path, ou --id-cliente/--id-contrato/--empresa juntos."
        )

    choice = ask_select("root_path:", [_STANDARD_ROOT_PATH_LABEL, _MANUAL_ROOT_PATH_LABEL])
    if choice is None:
        return None
    if choice == _MANUAL_ROOT_PATH_LABEL:
        return ask_text("root_path completo:")

    id_cliente = id_cliente or ask_text("ID do cliente:")
    if id_cliente is None:
        return None
    id_contrato = id_contrato or ask_text("ID do contrato:")
    if id_contrato is None:
        return None
    empresa = empresa or ask_text("Nome da empresa (slug, sem espaço):")
    if empresa is None:
        return None
    return f"clientes/{id_cliente}-{id_contrato}-{empresa}"


def _resolve_script(script, custom_command, issabel_recordings, magnus_split, interactive):
    if script is None:
        if not interactive:
            raise click.ClickException(
                "informe --script issabel|magnus|custom (com --custom-command se for custom)."
            )
        label = ask_select("Script pra rodar na cron:", list(_SCRIPT_LABELS))
        if label is None:
            return None, None, None, None
        script = _SCRIPT_LABELS[label]

        if script == _MAGNUS_MENU_SENTINEL:
            mode_label = ask_select(
                "MagnusBilling -- como gerar o backup:", list(_MAGNUS_MODE_LABELS),
                default="pvx magnus",
            )
            if mode_label is None:
                return None, None, None, None
            script = _MAGNUS_MODE_LABELS[mode_label]

    if script not in backup_scripts.SCRIPTS:
        raise click.ClickException(f"script inválido: {script} (opções: {', '.join(backup_scripts.SCRIPTS)}).")

    if script == "issabel" and issabel_recordings is None:
        if interactive:
            mode_label = ask_select(
                "IssabelPBX -- o que enviar:", list(_ISSABEL_MODE_LABELS),
                default="Somente configurações",
            )
            if mode_label is None:
                return None, None, None, None
            issabel_recordings = _ISSABEL_MODE_LABELS[mode_label]
        else:
            issabel_recordings = False

    if script == "magnus-pvx" and magnus_split is None:
        if interactive:
            mode_label = ask_select(
                "MagnusBilling (pvx) -- como enviar o backup:", list(_MAGNUS_SPLIT_LABELS),
                default="Arquivo único (config + sons)",
            )
            if mode_label is None:
                return None, None, None, None
            magnus_split = _MAGNUS_SPLIT_LABELS[mode_label]
        else:
            magnus_split = False

    if script == "custom" and custom_command is None:
        if not interactive:
            raise click.ClickException("--script custom exige --custom-command (com {TOKEN} literal).")
        custom_command = ask_text("Comando completo (use {TOKEN} onde o token deve entrar):")
        if custom_command is None:
            return None, None, None, None

    return script, custom_command, issabel_recordings, magnus_split


def _resolve_schedule(minute, hour, interactive, previous=None):
    # previous: (minuto, hora) da linha que já mandava pro UOE -- na migração, o horário
    # da central continua o mesmo (às vezes foi combinado com o cliente).
    if minute is None:
        if previous:
            minute = ask_text("Minuto de execução (0-59):", default=previous[0]) if interactive else previous[0]
        elif not interactive:
            raise click.ClickException("informe --cron-minute e --cron-hour.")
        else:
            # sugestão aleatória (não um horário fixo) pra não empilhar toda cron
            # nova no mesmo minuto/hora dos outros clientes.
            minute = ask_text("Minuto de execução (0-59):", default=str(random.randint(0, 59)))
        if minute is None:
            return None, None
    if hour is None:
        if previous:
            hour = ask_text("Hora de execução (0-23):", default=previous[1]) if interactive else previous[1]
        elif not interactive:
            raise click.ClickException("informe --cron-minute e --cron-hour.")
        else:
            hour = ask_text("Hora de execução (0-23):", default=str(random.randint(0, 6)))
        if hour is None:
            return None, None
    return minute, hour


def _read_central_token(token_file, interactive):
    """Token de uma central (uoe_svc_...). None se o técnico desistiu no prompt."""
    token = _read_secret_file(token_file)
    if token is None:
        if not interactive:
            raise click.ClickException("informe --token-file (token da central, uoe_svc_...).")
        token = ask_password(_CENTRAL_TOKEN_PROMPT)
        if token is None:
            return None
    if not uoe_client.is_central_token(token):
        raise click.ClickException(
            "isso não é um token de central (uoe_svc_...). Crie a central no painel do UOE "
            "(contas > centrais) e cole o token dela, ou use a chave de provisionamento."
        )
    return token


def _resolve_account_mode(opts, interactive):
    mode = opts["account_mode"]
    if mode is not None:
        return mode
    if interactive:
        label = ask_select("Conta da central no UOE:", list(_ACCOUNT_ACTION_LABELS), default=_CREATE_LABEL)
        return _ACCOUNT_ACTION_LABELS[label] if label else None
    # headless: o arquivo informado diz o modo
    if opts["token_file"]:
        return _ACCOUNT_MODE_TOKEN
    if opts["provisioning_key_file"]:
        return _ACCOUNT_MODE_CREATE
    raise click.ClickException(
        "informe --account-mode create (com --provisioning-key-file) ou token (com --token-file)."
    )


def _create_central(logger, opts, interactive):
    """Cria a central com a chave de provisionamento. Devolve (nome, root_path, token) ou None."""
    root_path = _resolve_root_path(
        opts["root_path"], opts["id_cliente"], opts["id_contrato"], opts["empresa"], interactive,
    )
    if root_path is None:
        return None

    name = opts["central_name"]
    if name is None:
        suggestion = uoe_client.central_name_from(root_path)
        name = ask_text("Nome da central no UOE:", default=suggestion) if interactive else suggestion
        if name is None:
            return None
    if not uoe_client.is_valid_central_name(name):
        raise click.ClickException(
            f"nome de central inválido: '{name}' (use letras minúsculas, números e -, de 2 a 64 caracteres)."
        )

    # a chave nunca fica gravada na central: é pedida a cada central nova, como a senha do root era
    key = _read_secret_file(opts["provisioning_key_file"])
    if key is None:
        if not interactive:
            raise click.ClickException("informe --provisioning-key-file (chave de provisionamento, uoe_prv_...).")
        key = ask_password("Chave de provisionamento do UOE (uoe_prv_...):")
        if key is None:
            return None
    if not uoe_client.is_provisioning_key(key):
        raise click.ClickException(
            "isso não é uma chave de provisionamento (uoe_prv_...). Peça uma em contas > chaves, no painel do UOE."
        )

    try:
        with widgets.spinner(f"Criando a central '{name}' no UOE..."):
            result = uoe_client.provision_central(key, name, root_path)
    except uoe_client.UOEError as e:
        logger.error(f"criação da central '{name}' falhou: {e}")
        if e.status == 409:
            raise click.ClickException(
                f"a central '{name}' já existe no UOE. Gere um token novo pra ela no painel "
                "(contas > centrais) e rode o setup escolhendo usar o token."
            )
        if e.status == 401:
            raise click.ClickException("chave de provisionamento inválida ou revogada.")
        raise click.ClickException(f"falha ao criar a central '{name}' no UOE: {e}")
    widgets.success(f"central '{name}' criada no UOE (root_path={root_path}).")
    return name, root_path, result["token"]


def _run_setup(logger, opts, interactive):
    pbackup_root = _ensure_pbackup(logger)
    # horário da linha que já mandava pro UOE (antes do review, que pode apagar ela)
    previous_schedule = crontab.legacy_uoe_schedule(crontab.read_crontab())
    _review_legacy_cron(interactive)

    account_mode = _resolve_account_mode(opts, interactive)
    if account_mode is None:
        return

    if account_mode == _ACCOUNT_MODE_CREATE:
        created = _create_central(logger, opts, interactive)
        if created is None:
            return
        central, root_path, token = created
    else:
        token = _read_central_token(opts["token_file"], interactive)
        if token is None:
            return
        central, root_path = opts["central_name"] or "-", opts["root_path"] or "-"

    script, custom_command, issabel_recordings, magnus_split = _resolve_script(
        opts["script"], opts["custom_command"], opts["issabel_recordings"], opts["magnus_split"], interactive,
    )
    if script is None:
        return

    minute, hour = _resolve_schedule(opts["cron_minute"], opts["cron_hour"], interactive, previous=previous_schedule)
    if minute is None:
        return

    command = backup_scripts.build_command(
        script, token, pbackup_root=pbackup_root, custom_template=custom_command,
        issabel_recordings=issabel_recordings, magnus_split=magnus_split,
    )
    cron_line = f"{minute} {hour} * * * {command}"
    crontab.write_crontab(crontab.upsert_managed_entry(crontab.read_crontab(), cron_line))
    widgets.success("cron atualizada.")

    state.save(_state_path(), {
        "central": central, "token": token, "root_path": root_path,
        "script": script, "custom_command": custom_command, "issabel_recordings": issabel_recordings,
        "magnus_split": magnus_split, "pbackup_root": pbackup_root, "cron_minute": minute, "cron_hour": hour,
    })
    logger.info(f"autobackup setup concluído -- central={central} script={script}")


def _run_token(logger, token_file, interactive):
    saved = state.load(_state_path())
    if saved is None:
        raise click.ClickException("nada configurado ainda -- rode `pvx autobackup setup` primeiro.")

    token = _read_central_token(token_file, interactive)
    if token is None:
        return

    # mesmo script, opções e horário; o endereço sai do uoe_client (https)
    command = backup_scripts.build_command(
        saved["script"], token,
        pbackup_root=saved.get("pbackup_root"), custom_template=saved.get("custom_command"),
        issabel_recordings=saved.get("issabel_recordings", False),
        magnus_split=saved.get("magnus_split", False),
    )
    cron_line = f"{saved['cron_minute']} {saved['cron_hour']} * * * {command}"
    crontab.write_crontab(crontab.upsert_managed_entry(crontab.read_crontab(), cron_line))

    saved["token"] = token
    # estado de antes do UOE novo guardava o usuário (conta de pessoa); a central agora tem conta própria
    if "username" in saved:
        saved["central"] = saved.pop("username")
    state.save(_state_path(), saved)
    logger.info(f"autobackup token trocado -- central={saved.get('central', '-')}.")
    widgets.success("token trocado e cron atualizada.")


def _run_remove(logger, yes, interactive):
    lines = crontab.read_crontab()
    managed = crontab.find_managed_entry(lines)
    saved = state.load(_state_path())

    if managed is None and saved is None:
        click.echo("nada gerenciado pelo pvx autobackup encontrado nessa central.")
        return

    if managed is not None:
        click.echo(f"entrada de cron gerenciada encontrada: {_redact(managed[1])}")
    if not yes and not ask_confirm("Remover a entrada de cron e o estado local?", default=False):
        click.echo("nada foi alterado.")
        return

    if managed is not None:
        new_lines, _ = crontab.remove_managed_entry(lines)
        crontab.write_crontab(new_lines)

    state.remove(_state_path())
    logger.info("autobackup remove concluído.")
    widgets.success("removido.")
    # a central não alcança as rotas de admin do UOE: o token dela continua valendo até ser revogado lá
    central = (saved or {}).get("central") or (saved or {}).get("username")
    click.echo(
        f"Para a conta da central{f' {central}' if central else ''} parar de valer no UOE, "
        "revogue ou apague ela no painel (contas > centrais)."
    )


class AutobackupModule(PvxModule):
    name = "autobackup"
    version = "0.2.0"

    def cli_group(self):
        @click.group(name="autobackup")
        def group():
            pass

        @group.command(name="setup", help="cria (ou usa) a conta da central no UOE e agenda o backup na cron.")
        @click.option("--root-path", default=None)
        @click.option("--id-cliente", default=None)
        @click.option("--id-contrato", default=None)
        @click.option("--empresa", default=None)
        @click.option("--central-name", default=None, help="nome da central no UOE (padrão: o fim do root_path).")
        @click.option(
            "--account-mode", type=click.Choice([_ACCOUNT_MODE_CREATE, _ACCOUNT_MODE_TOKEN]), default=None,
            help="create cria a central com a chave de provisionamento; token usa o token de uma central "
                 "já criada no painel. Sem a flag, headless deduz pelo arquivo informado.",
        )
        @click.option("--provisioning-key-file", default=None, help="arquivo com a chave de provisionamento (uoe_prv_...).")
        @click.option("--token-file", default=None, help="arquivo com o token da central (uoe_svc_...).")
        @click.option("--script", type=click.Choice(backup_scripts.SCRIPTS), default=None)
        @click.option(
            "--issabel-recordings/--issabel-config-only", default=None,
            help="só se --script issabel (default: config-only).",
        )
        @click.option(
            "--magnus-split/--magnus-single", default=None,
            help="só se --script magnus-pvx -- arquivos separados (config/gravações/sons) "
                 "em vez de um único .tgz (default: single).",
        )
        @click.option("--custom-command", default=None, help="comando completo com {TOKEN} literal.")
        @click.option("--cron-minute", default=None)
        @click.option("--cron-hour", default=None)
        def setup_cmd(**opts):
            logger = self.get_logger()
            interactive = _is_interactive()
            try:
                _run_setup(logger, opts, interactive)
            except click.ClickException:
                raise
            else:
                if interactive:
                    widgets.pause()

        def _token_cmd(token_file):
            logger = self.get_logger()
            interactive = _is_interactive()
            _run_token(logger, token_file, interactive)
            if interactive:
                widgets.pause()

        @group.command(name="token", help="troca o token da central e atualiza a cron (mesmo horário e opções).")
        @click.option("--token-file", default=None, help="arquivo com o token da central (uoe_svc_...).")
        def token_cmd(token_file):
            _token_cmd(token_file)

        # o marcador antigo da cron mandava usar `relogin`: continua funcionando
        @group.command(name="relogin", hidden=True, help="o mesmo que `token`.")
        @click.option("--token-file", default=None, help="arquivo com o token da central (uoe_svc_...).")
        def relogin_cmd(token_file):
            _token_cmd(token_file)

        @group.command(name="remove", help="remove a cron e o estado local (a conta da central se revoga no painel).")
        @click.option("--yes", is_flag=True, help="pula a confirmação de remover a cron/estado local.")
        def remove_cmd(yes):
            logger = self.get_logger()
            interactive = _is_interactive()
            try:
                _run_remove(logger, yes, interactive)
            except click.ClickException:
                raise
            else:
                if interactive:
                    widgets.pause()

        @group.command(name="check", help="mostra a config salva e a entrada de cron atual.")
        def check_cmd():
            # achado ao vivo: widgets.state() só tem 2 níveis (ok=True/False) --
            # "ainda não configurado" não é um ERRO (nada quebrou, só falta rodar
            # o setup), mas saía vermelho igual uma falha de verdade. Usa
            # check_result() (sucesso/aviso/erro) pra cada estado real -- aqui
            # são checagens de verdade (configurado corretamente ou não), ao
            # contrário de "pvx module list" (fato de versão, não check).
            widgets.title("pvx > autobackup > check")
            widgets.section("Status")

            saved = state.load(_state_path())
            if saved is None:
                widgets.check_result("autobackup não configurado -- rode `pvx autobackup setup` primeiro.", "warn")
                if _is_interactive():
                    widgets.pause()
                return

            # estado de antes do UOE novo tinha "username" (conta de pessoa)
            central = saved.get("central") or saved.get("username", "-")
            widgets.check_result(f"autobackup configurado (central={central})", "ok")
            if "username" in saved:
                click.echo("  conta antiga de usuário: rode `pvx autobackup token` com o token da central.")
            click.echo(f"  root_path: {saved.get('root_path', '-')}")
            click.echo(f"  script: {saved.get('script', '-')}")
            click.echo(f"  cron: {saved.get('cron_minute', '?')} {saved.get('cron_hour', '?')} * * *")

            lines = crontab.read_crontab()
            managed = crontab.find_managed_entry(lines)
            if managed is None:
                widgets.check_result("entrada de cron gerenciada não encontrada -- rode `setup` de novo.", "warn")
            else:
                click.echo(f"  cron atual: {_redact(managed[1])}")

            if _is_interactive():
                widgets.pause()

        @group.command(
            name="magnus-upload", hidden=True,
            help="gera o backup do magnus e envia pro UOE (alvo da cron do script magnus-pvx, não roda à mão).",
        )
        @click.option("--upload-url", required=True)
        @click.option("--token", required=True)
        @click.option(
            "--split", is_flag=True,
            help="gera config/gravações/sons em arquivos separados, cada um na sua pasta remota.",
        )
        def magnus_upload_cmd(upload_url, token, split):
            # comando alvo de cron -- nunca pausa (rodaria preso esperando
            # enter num processo sem terminal de verdade) mesmo se alguém
            # rodar à mão num terminal real.
            logger = self.get_logger()
            try:
                magnus_upload_ops.export_and_upload(upload_url, token, split=split)
            except magnus_upload_ops.MagnusUploadError as e:
                logger.error(f"magnus-upload falhou: {e}")
                raise click.ClickException(str(e))
            logger.info("autobackup magnus-upload concluído.")
            widgets.success("backup do magnus gerado e enviado ao UOE.")

        @group.command(
            name="issabel-upload", hidden=True,
            help="gera o backup do Issabel (via issabel-helper) e envia pro UOE (alvo da cron do script issabel).",
        )
        @click.option("--upload-url", required=True)
        @click.option("--token", required=True)
        @click.option("--recordings", is_flag=True, help="também inclui as gravações dos últimos 3 dias.")
        def issabel_upload_cmd(upload_url, token, recordings):
            # comando alvo de cron -- nunca pausa (rodaria preso esperando
            # enter num processo sem terminal de verdade) mesmo se alguém
            # rodar à mão num terminal real.
            logger = self.get_logger()
            try:
                issabel_upload_ops.export_and_upload(
                    upload_url, token, configuration=True, recordings=recordings, logger=logger,
                )
            except issabel_upload_ops.IssabelUploadError as e:
                logger.error(f"issabel-upload falhou: {e}")
                raise click.ClickException(str(e))
            logger.info("autobackup issabel-upload concluído.")
            widgets.success("backup do Issabel gerado e enviado ao UOE.")

        return group


cli = AutobackupModule()
