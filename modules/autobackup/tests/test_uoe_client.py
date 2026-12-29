import json
import unittest
import urllib.error
from unittest.mock import MagicMock, patch

import uoe_client

CENTRAL = "uoe_svc_" + "A" * 43
KEY = "uoe_prv_" + "B" * 43


def _response(payload):
    response = MagicMock()
    response.read.return_value = json.dumps(payload).encode()
    response.__enter__.return_value = response
    return response


class BaseUrlTest(unittest.TestCase):
    def test_uses_https(self):
        # o UOE redireciona http -> https, e o curl do pbackup não segue redirect de POST
        self.assertEqual(uoe_client.BASE_URL, "https://uoe.interno.falevox.com.br/v1")


class TokenShapeTest(unittest.TestCase):
    def test_central_token(self):
        self.assertTrue(uoe_client.is_central_token(CENTRAL))
        self.assertFalse(uoe_client.is_central_token(KEY))
        self.assertFalse(uoe_client.is_central_token("eyJhbGciOiJIUzI1NiJ9.eyJ1IjoiYSJ9.sig"))
        self.assertFalse(uoe_client.is_central_token("uoe_svc_curto"))
        self.assertFalse(uoe_client.is_central_token(None))

    def test_provisioning_key(self):
        self.assertTrue(uoe_client.is_provisioning_key(KEY))
        self.assertFalse(uoe_client.is_provisioning_key(CENTRAL))
        self.assertFalse(uoe_client.is_provisioning_key("uoe_prv_curto"))


class ProvisionCentralTest(unittest.TestCase):
    @patch("uoe_client.urllib.request.urlopen")
    def test_sends_the_key_and_payload_and_returns_the_central_token(self, mock_urlopen):
        mock_urlopen.return_value = _response({"token": CENTRAL, "account": {"name": "1-2-empresa"}})
        result = uoe_client.provision_central(KEY, "1-2-empresa", "clientes/1-2-empresa")
        request = mock_urlopen.call_args.args[0]
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(request.get_full_url(), "https://uoe.interno.falevox.com.br/v1/provision/centrals")
        self.assertEqual(request.get_header("Authorization"), f"Bearer {KEY}")
        self.assertEqual(json.loads(request.data), {"name": "1-2-empresa", "root_path": "clientes/1-2-empresa"})
        self.assertEqual(result["token"], CENTRAL)

    @patch("uoe_client.urllib.request.urlopen")
    def test_raises_uoe_error_with_status_on_http_failure(self, mock_urlopen):
        mock_urlopen.side_effect = urllib.error.HTTPError(
            "url", 409, "Conflict", {}, fp=MagicMock(read=lambda: b'{"error":"ja existe"}')
        )
        with self.assertRaises(uoe_client.UOEError) as ctx:
            uoe_client.provision_central(KEY, "1-2-empresa", "clientes/1-2-empresa")
        self.assertEqual(ctx.exception.status, 409)
        self.assertIn("ja existe", ctx.exception.body)

    @patch("uoe_client.urllib.request.urlopen")
    def test_network_error_has_no_status(self, mock_urlopen):
        mock_urlopen.side_effect = urllib.error.URLError("Name or service not known")
        with self.assertRaises(uoe_client.UOEError) as ctx:
            uoe_client.provision_central(KEY, "x", "y")
        self.assertIsNone(ctx.exception.status)


class CentralNameTest(unittest.TestCase):
    def test_last_segment_of_the_root_path_in_the_central_format(self):
        self.assertEqual(uoe_client.central_name_from("clientes/1-2-empresa"), "1-2-empresa")
        self.assertEqual(uoe_client.central_name_from("clientes/395-375-Clinica_Ad_Astra/"), "395-375-clinica-ad-astra")
        self.assertEqual(uoe_client.central_name_from("internos/helpdesk"), "helpdesk")

    def test_valid_central_name(self):
        self.assertTrue(uoe_client.is_valid_central_name("1-2-empresa"))
        self.assertFalse(uoe_client.is_valid_central_name("Empresa"))
        self.assertFalse(uoe_client.is_valid_central_name("a"))
        self.assertFalse(uoe_client.is_valid_central_name("com_underline"))


if __name__ == "__main__":
    unittest.main()
