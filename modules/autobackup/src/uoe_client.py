import json
import re
import urllib.error
import urllib.request

# https: o UOE redireciona http -> https, e o curl do pbackup não segue redirect de POST.
BASE_URL = "https://uoe.interno.falevox.com.br/v1"

# token de central (conta de serviço do UOE) e chave de provisionamento: prefixo + 32 bytes em base64url
_TOKEN_BODY = r"[A-Za-z0-9_-]{43}"
_CENTRAL_TOKEN = re.compile(rf"^uoe_svc_{_TOKEN_BODY}$")
_PROVISIONING_KEY = re.compile(rf"^uoe_prv_{_TOKEN_BODY}$")
# mesma regra do UOE pro nome da central
_CENTRAL_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{1,63}$")


class UOEError(Exception):
    def __init__(self, status, body):
        self.status = status
        self.body = body
        super().__init__(f"UOE respondeu {status}: {body}")


def is_central_token(value):
    return isinstance(value, str) and bool(_CENTRAL_TOKEN.match(value))


def is_provisioning_key(value):
    return isinstance(value, str) and bool(_PROVISIONING_KEY.match(value))


def is_valid_central_name(value):
    return isinstance(value, str) and bool(_CENTRAL_NAME.match(value))


def central_name_from(root_path):
    """Sugestão de nome: o último pedaço do root_path, no formato que o UOE aceita."""
    last = (root_path or "").rstrip("/").rsplit("/", 1)[-1]
    return re.sub(r"[^a-z0-9-]+", "-", last.lower()).strip("-")


def _request(method, path, payload=None, token=None):
    data = json.dumps(payload).encode() if payload is not None else None
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(f"{BASE_URL}{path}", data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            body = response.read()
            return json.loads(body) if body else None
    except urllib.error.HTTPError as e:
        raise UOEError(e.code, e.read().decode(errors="replace"))
    except urllib.error.URLError as e:
        raise UOEError(None, str(e.reason))


def provision_central(provisioning_key, name, root_path):
    """
    Cria a central no UOE com a chave de provisionamento e devolve {"token", "account"}.
    A chave só cria: central que já existe responde 409 e nada muda nela.
    """
    return _request(
        "POST", "/provision/centrals", {"name": name, "root_path": root_path}, token=provisioning_key,
    )
