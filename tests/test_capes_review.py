from datetime import datetime
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock
from zoneinfo import ZoneInfo

from src.services.capes_review import apply_decisions, fingerprint, review, read_reviews
from src.services.opportunity_guard import opportunity_gate
from src.services.scraper_service import ScraperService
from src.models import SourceConfig
from src.services.normalize_service import NormalizeService
from src.services.render_service import RenderService
import logging

URL = 'https://www.gov.br/capes/pt-br/programa'
PDF = 'https://www.gov.br/capes/pt-br/edital.pdf'
ZONE = ZoneInfo('America/Sao_Paulo')


def response(url=URL, content=b'<main id="page-document"><p>Cronograma</p></main>'):
    return SimpleNamespace(status_code=200, url=url, content=content)


class CapesReviewTests(TestCase):
    def setUp(self):
        self.page = response()
        self.pdf = response(PDF, b'%PDF-v1')
        self.rules = {URL: {'sha256': fingerprint(self.page), 'documento': PDF,
                           'documentos': [{'url': PDF, 'sha256': fingerprint(self.pdf)}],
                           'motivo': 'Retificação validada', 'janelas': [
                               {'inicio': '2026-12-20', 'prazo': '2027-01-10T17:00:00-03:00', 'fase': 'Primeira chamada'},
                               {'inicio': None, 'prazo': '2028-01-10T17:00:00-03:00', 'fase': 'Segunda chamada'}]}}
        self.request = Mock(return_value=self.pdf)

    def check(self, when, page=None):
        return review(URL, page or self.page, self.request,
                      datetime.fromisoformat(when).replace(tzinfo=ZONE), self.rules)

    def test_selects_nearest_and_independent_windows(self):
        self.assertEqual(self.check('2026-12-18')['estado'], 'agendado')
        self.assertEqual(self.check('2026-12-20')['estado'], 'prazo_confirmado')
        self.assertEqual(self.check('2027-01-10T16:59:00')['fase'], 'Primeira chamada')
        next_call = self.check('2027-01-10T17:00:00')
        self.assertEqual(next_call['fase'], 'Segunda chamada')
        self.assertEqual(next_call['estado'], 'abertura_nao_confirmada')
        self.assertEqual(self.check('2028-01-11')['estado'], 'encerrado')

    def test_changed_or_unavailable_document_clears_deadline(self):
        for invalid in (None, response(PDF, b'%PDF-v2'), response('https://other.org/file', b'%PDF-v1')):
            self.request.return_value = invalid
            decision = self.check('2026-12-21')
            self.assertEqual(decision['estado'], 'pendente_revalidacao')
            self.assertIsNone(decision['prazo'])
        self.request.return_value = self.pdf
        self.assertEqual(self.check('2026-12-21',response(content=b'<main id="page-document">changed</main>'))['estado'], 'pendente_revalidacao')

    def test_catalog_keeps_id_and_publication_history_and_never_releases_hold(self):
        catalog = [{'id': 'stable', 'fonte': 'CAPES', 'link': URL, 'instagram_feed_media_id': '123',
                    'status': 'novo', 'data_expiracao': '2027-09-09', 'pronto_para_postagem': True}]
        d = self.check('2026-12-21')
        self.assertEqual(apply_decisions(catalog, [d]), 1)
        self.assertEqual(catalog[0]['data_expiracao'], '2027-01-10T17:00:00-03:00')
        self.assertEqual(catalog[0]['instagram_feed_media_id'], '123')
        self.assertEqual(catalog[0]['id'], 'stable')
        self.assertFalse(catalog[0]['pronto_para_postagem'])
        prior = catalog[0].copy()
        apply_decisions(catalog,[d])
        self.assertEqual(catalog[0], prior)
        self.request.return_value = None
        apply_decisions(catalog,[self.check('2026-12-21')])
        self.assertIsNone(catalog[0]['data_expiracao'])
        self.assertFalse(catalog[0]['pronto_para_postagem'])

    def test_closed_without_invented_deadline(self):
        self.rules[URL].pop('janelas')
        decision = self.check('2026-12-18')
        self.assertEqual(decision['estado'], 'encerrado')
        self.assertIsNone(decision['prazo'])

    def test_unknown_opening_blocked_even_if_hold_manually_cleared(self):
        for status in ('agendado','abertura_nao_confirmada','pendente_revalidacao'):
            self.assertFalse(opportunity_gate({'fonte':'CAPES','titulo':'Cátedra', 'publico_alvo':'Docentes de IES',
                'status':status,'data_expiracao':'2028-12-01'},datetime(2026,12,18,tzinfo=ZONE))[0])

    def test_missing_audited_program_is_degraded(self):
        service = ScraperService(logging.getLogger('test'), NormalizeService(), RenderService())
        service._capes_rules = self.rules
        source = Mock()
        source.collect.return_value = []
        source.diagnostics = []
        service._build_source = Mock(return_value=source)
        config = SourceConfig('CAPES','CAPES','BR',URL,URL,'html')
        rows, failures = service.collect([config], '2026-12-18T12:00:00-03:00')
        self.assertFalse(rows or failures)
        self.assertEqual(service.source_health['CAPES']['status'], 'cobertura_parcial')
        self.assertEqual(service.source_health['CAPES']['classificacoes_documentais'][0]['estado'], 'pendente_revalidacao')

    def test_ledger_has_fifteen_official_reviews(self):
        rules = read_reviews()
        self.assertEqual(len(rules), 15)
        self.assertEqual(sum(bool(r.get('janelas')) for r in rules.values()), 5)
