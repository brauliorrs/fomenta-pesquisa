from datetime import datetime, timedelta, timezone
from unittest import TestCase, mock

from src.monitor_sources import assess, probe_urls, probe_access


class MonitorSourcesTest(TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 26, 21, 52, tzinfo=timezone.utc)
        self.configs = [{'sigla': 'FAPERN'}, {'sigla': 'FACEPE'}, {'sigla': 'CAPES'}, {'sigla': 'CNPQ'}]
        self.report = {'gerado_em': self.now.isoformat(), 'escopo': 'coleta_completa',
                       'fontes': {c['sigla']: self.row() for c in self.configs}}

    def row(self, state='operacional', found=1):
        return dict(status=state, encontrados=found, coletados=found,
                    sem_prazo=0, ciclos_degradados_consecutivos=0)

    def test_healthy(self):
        self.assertEqual(assess(self.report, self.configs, self.now), ([], []))

    def test_partial_with_items_is_warning(self):
        self.report['fontes']['CAPES'] = self.row('cobertura_parcial', 37)
        faults, warnings = assess(self.report, self.configs, self.now)
        self.assertFalse(faults)
        self.assertIn('CAPES', warnings[0])

    def test_failure_and_unknown_zero_remain_critical(self):
        for state in ('falha_acesso', 'falha_extracao', 'zero_nao_confirmado', 'cobertura_parcial'):
            with self.subTest(state=state):
                self.report['fontes']['FAPERN'] = self.row(state, 0)
                faults, warnings = assess(self.report, self.configs, self.now)
                self.assertIn('FAPERN', faults[0])
                self.assertFalse(warnings)

    def test_stale_future_or_incomplete_report_is_critical(self):
        for ts in (self.now - timedelta(hours=27), self.now + timedelta(minutes=6)):
            with self.subTest(ts=ts):
                self.report['gerado_em'] = ts.isoformat()
                self.assertTrue(assess(self.report, self.configs, self.now)[0])
        self.report['gerado_em'] = self.now.isoformat()
        del self.report['fontes']['FAPERN']
        self.assertTrue(assess(self.report, self.configs, self.now)[0])

    def test_missing_malformed_report_and_unknown_state_are_critical(self):
        self.assertTrue(assess({}, self.configs, self.now)[0])
        self.assertTrue(assess(None, self.configs, self.now)[0])
        self.report['fontes']['FAPERN']['status'] = 'inventado'
        self.assertTrue(assess(self.report, self.configs, self.now)[0])

    def test_probe_uses_official_current_and_previous_year(self):
        self.assertEqual(probe_urls('FAPERN', self.now.date()), [
            'https://www.fapern.rn.gov.br/documentos/Editais/Editais%202026/',
            'https://www.fapern.rn.gov.br/documentos/Editais/Editais%202025/'])
        self.assertEqual(len(probe_urls('FAPESQ', self.now.date())), 1)

    def test_probe_success_does_not_erase_critical_failure(self):
        self.report['fontes']['FAPERN'] = self.row('falha_acesso', 0)
        url = probe_urls('FAPERN', self.now.date())[0]
        response = mock.MagicMock()
        response.__enter__.return_value = response
        response.status = 200
        response.geturl.return_value = url
        with mock.patch('src.monitor_sources.urlopen', return_value=response):
            self.assertIn('HTTP 200', probe_access(url))
        self.assertTrue(assess(self.report, self.configs, self.now)[0])
