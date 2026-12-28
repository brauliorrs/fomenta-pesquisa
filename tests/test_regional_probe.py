from copy import deepcopy
from datetime import datetime, timezone
from unittest import TestCase, mock

from src.regional_probe import ProbeError, validate, fetch


class RegionalProbeTest(TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 28, 17, 53, tzinfo=timezone.utc)
        self.payload = {
            "captured_at": "2026-12-28T17:52:54Z", "region": "gru1",
            "mode": "read_only_connectivity_and_candidate_inventory",
            "editorial_validation": False, "results": [],
        }
        for source, url, key in [
            ("FAPERN", "https://www.fapern.rn.gov.br/documentos/Editais/Editais%202026/teste/", "candidate_folder_links"),
            ("FAPESQ", "https://fapesq.rpp.br/editais/2026/teste", "candidate_document_links"),
        ]:
            self.payload["results"].append({
                "source": source, "robots": {"http": 200},
                "page": {"http": 200, "milliseconds": 100, "sha256": "a"*64},
                "outcome": "public_structure_observed",
                "evidence": {"structure_ok": True, key: 1, "candidates": [
                    {"titulo": "Teste", "link": url, "estado": "pendente_revalidacao", "data_expiracao": None}
                ]},
            })

    def test_accepts_inventory_not_editorial_release(self):
        result = validate(self.payload, self.now)
        self.assertFalse(result["homologacao_editorial"])
        self.assertEqual(len(result["fontes"]), 2)
        self.assertEqual(result["fontes"][0]["candidatos"][0]["estado"], "pendente_revalidacao")

    def test_wrong_region_stale_or_incomplete(self):
        for field, value in [("region", "iad1"), ("captured_at", "2026-12-27T17:53:00Z"),
                             ("results", self.payload["results"][:1]), ("editorial_validation", True)]:
            with self.subTest(field=field):
                payload = deepcopy(self.payload)
                payload[field] = value
                with self.assertRaises(ProbeError):
                    validate(payload, self.now)

    def test_failed_robots_or_page_does_not_infer_candidates(self):
        self.payload["results"][0]["robots"]["http"] = 403
        result = validate(self.payload, self.now)
        self.assertEqual(result["fontes"][0]["status"], "falha_regional")
        self.assertEqual(result["fontes"][0]["candidatos"], [])

    def test_reject_external_duplicate_and_fabricated_deadline(self):
        for patch in [{"link": "https://other.example/editais/teste"},
                      {"data_expiracao": "2027-01-15"}, {"estado": "aberto"}]:
            payload = deepcopy(self.payload)
            payload["results"][0]["evidence"]["candidates"][0].update(patch)
            with self.assertRaises(ProbeError):
                validate(payload, self.now)
        evidence = self.payload["results"][0]["evidence"]
        evidence["candidates"].append(deepcopy(evidence["candidates"][0]))
        evidence["candidate_folder_links"] = 2
        with self.assertRaises(ProbeError):
            validate(self.payload, self.now)

    @mock.patch("src.regional_probe.requests.get")
    def test_missing_secret_and_redirect_fail_closed(self, get):
        with self.assertRaises(ProbeError):
            fetch("")
        get.assert_not_called()
        response = get.return_value.__enter__.return_value
        response.status_code = 302
        with self.assertRaises(ProbeError):
            fetch("test-secret")
        self.assertFalse(get.call_args.kwargs["allow_redirects"])
