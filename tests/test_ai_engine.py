"""All tokens here are synthetic. No test touches the network."""
import base64
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import httpx
from openpyxl import Workbook

from ai_engine import errors as e
from ai_engine import knox_provider
from ai_engine.excel_analyzer import read_template
from ai_engine.http_client import HttpClient
from ai_engine.knox_provider import KnoxContract
from ai_engine.mapping_engine import MappingEngine, build_result
from ai_engine.provider_manager import ProviderManager
from ai_engine.response_parser import extract_json, parse_mapping
from ai_engine.schema_analyzer import DatabaseSchema, Table
from ai_engine.settings import AISettings, ProviderConfig, load_settings, save_settings
from security.credential_store import CredentialError, CredentialStore
from security.tokens import jwt_expiry


class FakeKeyring:
    def __init__(self):
        self.data = {}

    def set_password(self, service, key, value):
        if len(value) > 1280:
            raise OSError("too long for Credential Manager")
        self.data[key] = value

    def get_password(self, service, key):
        return self.data.get(key)

    def delete_password(self, service, key):
        if key not in self.data:
            from keyring.errors import PasswordDeleteError
            raise PasswordDeleteError(key)
        del self.data[key]


def fake_jwt(exp):
    part = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip("=")
    return f"{part({'alg': 'none'})}.{part({'exp': exp})}.sig"


def col(table, column):
    return {"kind": "column", "table": table, "column": column}


def agg(function, argument):
    return {"kind": "aggregate", "function": function, "argument": argument}


SCHEMA = DatabaseSchema(
    {
        "dbo.Orders": Table("dbo", "Orders", {"Id": "int", "CustomerId": "int", "Amount": "money", "Qty": "int"}, [{"Id"}]),
        "dbo.Customers": Table("dbo", "Customers", {"Id": "int", "Name": "nvarchar"}, [{"Id"}]),
        "dbo.Notes": Table("dbo", "Notes", {"OrderId": "int", "Odd]Name": "nvarchar"}),
    },
    [("dbo.Orders", "CustomerId", "dbo.Customers", "Id")],
)
TEMPLATE = {"headers": [{"cell": "A1", "header": "Customer"}, {"cell": "B1", "header": "Total"}]}
JOIN = {"type": "LEFT", "table": "dbo.Customers",
        "on": [{"left": {"table": "dbo.Orders", "column": "CustomerId"},
                "right": {"table": "dbo.Customers", "column": "Id"}}]}


def mapping(a, b, joins=(JOIN,), base="dbo.Orders"):
    return parse_mapping({"base_table": base, "joins": list(joins), "fields": [
        {"cell": "A1", "expression": a, "confidence": 0.9},
        {"cell": "B1", "expression": b, "confidence": 0.9}]})


GOOD = mapping(col("dbo.Customers", "Name"), agg("SUM", col("dbo.Orders", "Amount")))


class Credentials(unittest.TestCase):
    def setUp(self):
        self.kr = FakeKeyring()
        self.store = CredentialStore(self.kr)

    def test_long_token_round_trip_replace_delete(self):
        self.store.set("knox", "t", "Bearer " + "a" * 2500)
        self.assertEqual(self.store.get("knox", "t"), "Bearer " + "a" * 2500)
        self.store.set("knox", "t", "short")
        self.assertEqual(self.store.get("knox", "t"), "short")
        self.store.delete("knox", "t")
        self.assertEqual(self.kr.data, {})

    def test_damage_and_bad_input_are_rejected(self):
        self.store.set("knox", "t", "b" * 1500)
        del self.kr.data["knox/t#1"]
        with self.assertRaises(CredentialError):
            self.store.get("knox", "t")
        with self.assertRaises(CredentialError):
            self.store.set("knox", "t", "a\r\nX-Evil: 1")

    def test_jwt_expiry(self):
        self.assertEqual(jwt_expiry("Bearer " + fake_jwt(1000)).timestamp(), 1000)
        self.assertIsNone(jwt_expiry("sk-not-a-jwt"))


class Settings(unittest.TestCase):
    def test_round_trip_and_validation(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "s.json"
            s = AISettings(active="openai")
            s.providers["openai"].model = "m"
            save_settings(s, path)
            self.assertEqual(load_settings(path), s)
            path.write_text("{oops")
            with self.assertRaises(e.ConfigurationError):
                load_settings(path)
        for bad in (dict(base_url="http://x.test"), dict(base_url="https://x.test", timeout=0),
                    dict(base_url="https://x.test", extra_headers={"Authorization": "x"})):
            with self.assertRaises(e.ConfigurationError):
                ProviderConfig(**bad).validate()


class Http(unittest.TestCase):
    def call(self, handler):
        self.sleeps = []
        client = HttpClient(5, ["Bearer SECRET"], httpx.MockTransport(handler), self.sleeps.append)
        return client.request_json("POST", "https://x.test/a", {}, {})

    def test_status_mapping(self):
        cases = [
            (401, "bad", e.AuthenticationError), (401, "token expired", e.TokenExpiredError),
            (403, "", e.ForbiddenError), (404, "", e.EndpointNotFoundError),
            (404, "model not found", e.UnsupportedModelError), (400, "bad", e.UnsupportedRequestError),
            (429, "", e.RateLimitError), (500, "", e.ServiceUnavailableError),
            (503, "", e.ServiceUnavailableError), (302, "", e.EndpointNotFoundError),
        ]
        for code, message, expected in cases:
            with self.subTest(code=code, message=message), self.assertRaises(expected) as c:
                self.call(lambda r: httpx.Response(code, json={"message": message}))
            self.assertIs(type(c.exception), expected)

    def test_secret_is_redacted_from_errors(self):
        with self.assertRaises(e.AuthenticationError) as c:
            self.call(lambda r: httpx.Response(401, json={"message": "bad token SECRET"}))
        self.assertNotIn("SECRET", str(c.exception))

    def test_retry_then_success_honours_retry_after(self):
        replies = iter([httpx.Response(429, headers={"retry-after": "7"}), httpx.Response(200, json={"a": 1})])
        self.assertEqual(self.call(lambda r: next(replies)), {"a": 1})
        self.assertEqual(self.sleeps, [7])

    def test_no_retry_on_auth_failure_or_long_wait(self):
        for response in (httpx.Response(401), httpx.Response(429, headers={"retry-after": "900"})):
            with self.assertRaises(e.AIProviderError):
                self.call(lambda r: response)
            self.assertEqual(self.sleeps, [])

    def test_timeout_network_and_bad_json(self):
        def fail(exc):
            def handler(request):
                raise exc
            return handler
        with self.assertRaises(e.RequestTimeoutError):
            self.call(fail(httpx.ReadTimeout("x")))
        self.assertEqual(len(self.sleeps), 2)
        with self.assertRaises(e.NetworkError):
            self.call(fail(httpx.ConnectError("x")))
        with self.assertRaises(e.InvalidResponseError):
            self.call(lambda r: httpx.Response(200, text="<html>"))


class Providers(unittest.TestCase):
    def setUp(self):
        self.store = CredentialStore(FakeKeyring())
        self.settings = AISettings()
        self.requests = []

    def manager(self, reply):
        def handler(request):
            self.requests.append(request)
            return httpx.Response(200, json=reply)
        return ProviderManager(self.settings, self.store, httpx.MockTransport(handler))

    def knox_credentials(self, exp=None):
        token = fake_jwt(exp or time.time() + 9999)
        self.store.set("knox", "x-openapi-token", "Bearer " + token)
        self.store.set("knox", "x-fabrix-client", token)

    def test_knox_sends_nothing_without_documentation(self):
        self.knox_credentials()
        knox = self.manager({}).get()
        with self.assertRaises(e.ContractNotVerifiedError):
            knox.test_connection()
        self.assertFalse(knox.authenticate().ok)
        self.assertEqual(self.requests, [])

    def test_expired_knox_token_is_caught_locally(self):
        self.knox_credentials(exp=1000)
        with self.assertRaises(e.TokenExpiredError):
            self.manager({}).get().authenticate()

    def test_knox_plumbing_with_made_up_contract(self):
        """Proves the slot works. This shape is fictional, not the FabriX API."""
        self.knox_credentials()
        self.store.set("openai", "api_key", "OPENAI-FAKE")
        self.settings.providers["knox"].base_url = "https://knox.test"
        self.settings.providers["knox"].endpoint = "made-up"
        contract = KnoxContract(lambda c, s, u: {"in": u}, lambda d: d["out"])
        with mock.patch.object(knox_provider, "KNOX_CONTRACT", contract):
            result = MappingEngine(self.manager({"out": json.dumps(GOOD)}).get()).generate(TEMPLATE, SCHEMA)
        self.assertIsNotNone(result.sql)
        headers = self.requests[0].headers
        self.assertTrue(headers["x-openapi-token"].startswith("Bearer "))
        self.assertIn("x-fabrix-client", headers)
        self.assertNotIn("OPENAI-FAKE", str(headers.raw))

    def test_openai_works_without_knox(self):
        self.settings.active = "openai"
        self.settings.providers["openai"].model = "some-model"
        self.store.set("openai", "api_key", "OPENAI-FAKE")
        reply = {"choices": [{"message": {"content": json.dumps(GOOD)}, "finish_reason": "stop"}]}
        result = MappingEngine(self.manager(reply).get()).generate(TEMPLATE, SCHEMA)
        self.assertIsNotNone(result.sql)
        self.assertEqual(str(self.requests[0].url), "https://api.openai.com/v1/chat/completions")


class Mapping(unittest.TestCase):
    def test_parser(self):
        self.assertEqual(extract_json('Sure:\n```json\n{"a": {"b": 1}}\n```'), {"a": {"b": 1}})
        for bad in ("", "no json", "[1]"):
            with self.assertRaises(e.InvalidResponseError):
                extract_json(bad)
        with self.assertRaises(e.InvalidResponseError):
            parse_mapping({"fields": [{"cell": "A1", "expression": {"kind": "sql", "value": "DROP"}}]})

    def test_sql(self):
        r = build_result(GOOD, TEMPLATE, SCHEMA)
        self.assertEqual(r.errors + r.warnings + r.missing, [])
        self.assertEqual(r.sql, (
            "SELECT [dbo].[Customers].[Name] AS [A1],\n"
            "       SUM([dbo].[Orders].[Amount]) AS [B1]\n"
            "FROM [dbo].[Orders]\n"
            "LEFT JOIN [dbo].[Customers] ON [dbo].[Orders].[CustomerId] = [dbo].[Customers].[Id]\n"
            "GROUP BY [dbo].[Customers].[Name];"))

    def test_invalid_mappings_give_no_sql(self):
        amount = col("dbo.Orders", "Amount")
        for m in (
            mapping(col("dbo.Customers", "Nope"), amount),
            mapping(col("dbo.Customers", "Name"), amount, joins=()),
            mapping(amount, agg("SUM", col("dbo.Customers", "Name"))),
            mapping(amount, agg("SUM", agg("SUM", amount))),
            mapping(amount, amount, base="dbo.Orders; DROP TABLE x"),
            mapping(None, None),
        ):
            r = build_result(m, TEMPLATE, SCHEMA)
            self.assertTrue(r.errors)
            self.assertIsNone(r.sql)

    def test_calculation_and_escaping(self):
        ratio = {"kind": "calc", "op": "/", "left": col("dbo.Orders", "Amount"), "right": col("dbo.Orders", "Qty")}
        r = build_result(mapping({"kind": "literal", "value": "x'; DROP"}, ratio, joins=()), TEMPLATE, SCHEMA)
        self.assertIn("N'x''; DROP'", r.sql)
        self.assertIn("(1.0 * [dbo].[Orders].[Amount] / NULLIF([dbo].[Orders].[Qty], 0))", r.sql)

    def test_warnings_for_missing_and_fan_out(self):
        notes = {"table": "dbo.Notes", "on": [{"left": {"table": "dbo.Orders", "column": "Id"},
                                               "right": {"table": "dbo.Notes", "column": "OrderId"}}]}
        r = build_result(mapping(None, agg("SUM", col("dbo.Orders", "Amount")), joins=(notes,)), TEMPLATE, SCHEMA)
        self.assertEqual(r.missing, ["Customer"])
        self.assertTrue(any("double-counted" in w for w in r.warnings))
        self.assertTrue(any("foreign key" in w for w in r.warnings))

    def test_excel_headers(self):
        with tempfile.TemporaryDirectory() as d:
            wb = Workbook()
            wb.active.append(["Monthly report"])
            wb.active.append(["Customer", "Total\nAmount", "Qty"])
            wb.active.append(["Private Name", 5, 1])
            wb.save(Path(d) / "t.xlsx")
            t = read_template(Path(d) / "t.xlsx")
        self.assertEqual([h["header"] for h in t["headers"]], ["Customer", "Total Amount", "Qty"])
        self.assertNotIn("Private Name", str(t))


if __name__ == "__main__":
    unittest.main()
