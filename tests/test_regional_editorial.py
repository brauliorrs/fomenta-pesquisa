import base64
import copy
import hashlib
import os
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import Mock, patch

import requests
from urllib3.exceptions import MaxRetryError, NewConnectionError

from src.services import regional_editorial as regional
from src.services.editorial_release import apply_releases, fingerprint


class RegionalEditorialTest(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 28, 18, 13, tzinfo=timezone.utc)
        self.entries = regional.read_manifest()
        self.keys = list(self.entries)
        self.jobs = [(e["source"], e["url"]) for e in self.entries.values()]
        self.payload = {
            "schema_version": 1, "region": "gru1", "mode": "official_evidence_bytes",
            "editorial_validation": False, "captured_at": self.now.isoformat(), "results": [],
        }
        for key, entry in self.entries.items():
            body = (b"%PDF-original" if entry["kind"] == "pdf" else
                    b'<html><div id="content-core">Edital de pesquisa<a href="/edital.pdf">PDF</a></div></html>')
            self.payload["results"].append(dict(key=key, **entry, http=200, robots_http=200,
                outcome="content_observed", content_type="application/pdf" if entry["kind"] == "pdf" else "text/html; charset=utf-8",
                bytes=len(body), sha256=hashlib.sha256(body).hexdigest(), content_base64=base64.b64encode(body).decode()))

    def validate(self, payload=None):
        return regional.validate(self.payload if payload is None else payload,
                                 self.entries, self.keys, self.now)

    def test_fresh_bytes_use_the_original_fingerprint_and_editorial_gate(self):
        responses = self.validate()
        self.assertEqual(set(responses), set(self.jobs))
        source, listing = self.jobs[0]
        _, link = self.jobs[1]
        _, pdf = self.jobs[2]
        key = "case"
        row = dict(id=key, fonte=source, link=link,
                   titulo="Chamada de pesquisa e inovação", status="atualizado",
                   bloqueio_recuperacao_prazo=True, pronto_para_postagem=False)
        rule = {key: dict(fonte=source, link=link, decisao="APROVADO", inicio="2026-12-01",
            prazo="2027-01-11T17:00:00-03:00", fase="Submissão de propostas",
            publico_alvo="Equipes vinculadas à instituição de pesquisa",
            resumo="Apoio a projetos de pesquisa das equipes elegíveis.", documento=pdf,
            evidencias=[dict(url=u, sha256=fingerprint(source, response))
                        for (_,u), response in responses.items()])}
        with patch("src.services.regional_editorial.collect_evidence", return_value=responses):
            self.assertEqual(apply_releases([row], rule, self.now, recheck_only=True)[key], "hold")
            self.assertEqual(apply_releases([row], rule, self.now)[key], "aprovado")
            self.assertEqual(apply_releases([row], rule, self.now, recheck_only=True)[key], "aprovado")
        changed = copy.deepcopy(self.payload)
        body = b"%PDF-retificacao"
        changed["results"][-1].update(content_base64=base64.b64encode(body).decode(),
            bytes=len(body), sha256=hashlib.sha256(body).hexdigest())
        # Transport is internally consistent, but the original approved fingerprint is NOT.
        responses = self.validate(changed)
        with patch("src.services.regional_editorial.collect_evidence", return_value=responses):
            self.assertEqual(apply_releases([row], rule, self.now, recheck_only=True)[key], "hold")
            self.assertFalse(row["pronto_para_postagem"])

    def test_reject_region_stale_duplicate_or_approval_claim(self):
        for field, value in [("region", "iad1"), ("captured_at", "2026-12-27T18:13:00+00:00"),
                             ("editorial_validation", True), ("results", self.payload["results"][:2]),
                             ("results", self.payload["results"][:2]+self.payload["results"][:1])]:
            with self.subTest(field=field):
                p = copy.deepcopy(self.payload); p[field] = value
                with self.assertRaises(regional.EvidenceError):
                    self.validate(p)

    def test_reject_mismatch_or_policy_failure(self):
        for changes in [{"url":"https://other.example/doc"}, {"robots_http":403},
                        {"http":429}, {"outcome":"robots_disallowed"},
                        {"sha256":"0"*64}, {"bytes":0}, {"content_base64":"!bad"},
                        {"kind":"html"}, {"content_type":"text/html"}]:
            with self.subTest(changes=changes):
                p=copy.deepcopy(self.payload); p["results"][-1].update(changes)
                with self.assertRaises(regional.EvidenceError):
                    self.validate(p)

    def test_only_preconnection_failures_are_eligible(self):
        dns = requests.ConnectionError(MaxRetryError(None, "/doc", NewConnectionError(None, "DNS")))
        self.assertTrue(regional._connection_failure(dns))
        self.assertTrue(regional._connection_failure(requests.ConnectTimeout()))
        for exc in (requests.exceptions.SSLError(),
                    requests.exceptions.ProxyError(), requests.ReadTimeout(),
                    requests.ConnectionError("reset"), requests.HTTPError()):
            self.assertFalse(regional._connection_failure(exc))

    @patch("src.services.regional_editorial.requests.get")
    def test_direct_denials_and_redirects_do_not_fallback(self, get):
        for status in (301, 401, 403, 429, 503):
            get.return_value.__enter__.return_value.status_code = status
            self.assertEqual(regional.direct(self.entries[self.keys[0]]), ("http_or_redirect", None))
            self.assertFalse(get.call_args.kwargs["allow_redirects"])

    def test_opt_in_only_and_do_not_bypass_denial(self):
        legacy = Mock(return_value=None)
        fallback = Mock(return_value={})
        direct = Mock(return_value=("connect_failure", None))
        with patch.dict(os.environ, {"REGIONAL_EDITORIAL_ENABLED":"false"}, clear=True):
            regional.collect_evidence(self.jobs, legacy, direct_fetch=direct, regional_fetch=fallback, pause=lambda _:None)
        direct.assert_not_called(); fallback.assert_not_called()
        with patch.dict(os.environ, {"REGIONAL_EDITORIAL_ENABLED":"true"}, clear=True):
            regional.collect_evidence(self.jobs, legacy, direct_fetch=direct, regional_fetch=fallback, pause=lambda _:None)
        fallback.assert_not_called()
        direct.side_effect=[("connect_failure",None),("http_or_redirect",None)]
        with patch.dict(os.environ, {"REGIONAL_EDITORIAL_ENABLED":"true","REGIONAL_PROBE_BYPASS_SECRET":"test"}, clear=True):
            result=regional.collect_evidence(self.jobs, legacy, direct_fetch=direct, regional_fetch=fallback, pause=lambda _:None)
        self.assertTrue(all(v is None for v in result.values()))
        fallback.assert_not_called()

    def test_only_failed_keys_relay_and_keep_successful_direct_content(self):
        direct_response=SimpleNamespace(status_code=200, url=self.jobs[0][1], content=b"documento")
        recovered=self.validate()
        direct=Mock(side_effect=[("ok",direct_response),("connect_failure",None),("connect_failure",None)])
        fallback=Mock(return_value={j:recovered[j] for j in self.jobs[1:]})
        with patch.dict(os.environ, {"REGIONAL_EDITORIAL_ENABLED":"true","REGIONAL_PROBE_BYPASS_SECRET":"test"}, clear=True):
            result=regional.collect_evidence(self.jobs,Mock(),direct_fetch=direct,regional_fetch=fallback,pause=lambda _:None)
        self.assertIs(result[self.jobs[0]],direct_response)
        fallback.assert_called_once_with(self.entries,self.keys[1:],"test")
        self.assertEqual(set(result),set(self.jobs))

    @patch("src.services.regional_editorial.requests.get")
    def test_protected_relay_does_not_follow_redirect(self,get):
        get.return_value.__enter__.return_value.status_code=302
        with self.assertRaises(regional.EvidenceError):
            regional.relay(self.entries,self.keys,"secret")
        self.assertFalse(get.call_args.kwargs["allow_redirects"])
        self.assertEqual(get.call_args.args[0],regional.ENDPOINT)
