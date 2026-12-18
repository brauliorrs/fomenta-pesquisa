import logging
import unittest
from unittest.mock import Mock, patch
from bs4 import BeautifulSoup
import requests

from src.models import SourceConfig
from src.services.federal_opportunities import enrich_federal, cnpq_primary_pdf_link, recover_cnpq_pdf
from src.services.normalize_service import NormalizeService
from src.services.opportunity_guard import opportunity_gate
from src.services.render_service import RenderService
from src.services.scraper_service import ScraperService
from src.services.source_health import update_health
from src.sources.base_source import SourceParseError
from src.sources.capes import CAPESSource
from src.sources.cnpq import CNPQSource

NOW = '2026-12-18T09:00:00-03:00'
CAPES_LIST = 'https://www.gov.br/capes/pt-br/assuntos/editais-e-resultados-capes/'
CNPQ_LIST = 'https://www.gov.br/cnpq/pt-br/chamadas/Busca_abertas'
CATEDRA = '/capes/pt-br/acesso-a-informacao/acoes-e-programas/bolsas/programa-catedra-jorge-amado'
CALL = '/cnpq/pt-br/chamadas/todas-as-chamadas/chamadas-2026/chamada-no-33-2026/chamada-publica-cnpq-N-33-2026'

def config(sigla, url):
    return SourceConfig(sigla, sigla, 'BR', 'https://www.gov.br', url, 'html')


def document(html):
    return BeautifulSoup(f'<div id="page-document">{html}</div>', 'html.parser')


class TestFederalSources(unittest.TestCase):
    def test_capes_lista_programas_sem_depender_de_noticias(self):
        source = CAPESSource(config('CAPES', CAPES_LIST))
        html = f'<h2>Editais Abertos</h2><ul><li><a href="{CATEDRA}">Programa Cátedra Jorge Amado</a></li><li><a href="{CATEDRA}">Duplicado</a></li></ul><h2>Resultados de editais</h2><ul><li><a href="/capes/pt-br/resultado">Resultado</a></li></ul>'
        items = source.parse(html)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]['link'], 'https://www.gov.br' + CATEDRA)
        self.assertEqual(items[0]['categoria'], 'bolsa')
        self.assertIsNone(items[0]['data_expiracao'])

    def test_capes_url_edicao_publica_e_periodo_cern(self):
        source = CAPESSource(config('CAPES', CAPES_LIST))
        items = source.parse(f'<h2>Editais Abertos</h2><ul><li><a href="{CATEDRA}/edit">Programa Cátedra</a></li><li><a href="{CATEDRA}">Duplicado</a></li></ul>')
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]['link'], 'https://www.gov.br' + CATEDRA)
        row = enrich_federal({}, document('<table><tr><td>Período de inscrição</td><td>23/12/2026 a 11/01/2027, até às 17h (horário oficial de Brasília)</td></tr></table>'), '')
        self.assertEqual(row['data_abertura'], '2026-12-23')
        self.assertEqual(row['data_expiracao'], '2027-01-11T17:00:00-03:00')

    def test_cnpq_pdf_primario_e_retificacao(self):
        link = 'https://www.gov.br' + CALL
        pdf = link.rsplit('/', 1)[0] + '/Chamada.pdf'
        soup = document(f'<a href="{pdf}">Chamada</a>')
        self.assertEqual(cnpq_primary_pdf_link(soup, link), pdf)
        self.assertIsNone(cnpq_primary_pdf_link(document(f'<a href="{pdf}">Chamada</a><a href="{pdf.replace("Chamada", "Retificacao")}">Retificação</a>'), link))
        content = ('2 – CRONOGRAMA\nLançamento da Chamada no Diário Oficial da União e na página do CNPq 15/12/2026\n'
                   'Data-limite para submissão das propostas 31/03/2027 (até as\n23h59)\n'
                   '3 – CRITÉRIOS DE ELEGIBILIDADE\n6.2 Horário de Brasília')
        item = recover_cnpq_pdf({}, pdf, content)
        self.assertEqual(item['data_expiracao'], '2027-03-31T23:59:00-03:00')
        self.assertTrue(item['bloqueio_recuperacao_prazo'])
        self.assertEqual(item['prazo_fonte_documental'], pdf)
        self.assertNotIn('data_expiracao', recover_cnpq_pdf({}, pdf, content.replace('2027', '2026')))

    def test_cnpq_pagina_todos_os_lotes(self):
        source = CNPQSource(config('CNPQ', CNPQ_LIST))
        first = f'<h2 class="tileHeadline"><a href="{CALL}">Chamada CNPq 33/2026</a></h2><a href="?b_start:int=5">Próximo</a>'
        second = f'<h2 class="tileHeadline"><a href="{CALL.replace("33", "34")}">Chamada CNPq 34/2026</a></h2><a href="?b_start:int=0">Anterior</a>'
        responses = {CNPQ_LIST: first, CNPQ_LIST+'?b_start:int=5': second, CNPQ_LIST+'?b_start:int=0': first}
        with patch.object(source, 'request', side_effect=lambda method, url, **kw: Mock(text=responses[url])):
            self.assertEqual(len(source.collect()), 2)
            self.assertEqual(source.diagnostics, [])

    def test_paginacao_repetida_sinaliza_cobertura_parcial(self):
        source = CNPQSource(config('CNPQ', CNPQ_LIST))
        html = f'<h2 class="tileHeadline"><a href="{CALL}">Chamada CNPq 33/2026</a></h2><a href="?b_start:int=5">Próximo</a>'
        with patch.object(source, 'request', return_value=Mock(text=html)):
            self.assertEqual(len(source.collect()), 1)
            self.assertTrue(source.diagnostics)

    def test_acesso_403_nao_vira_ausencia(self):
        source = CAPESSource(config('CAPES', CAPES_LIST))
        response = Mock(status_code=403)
        with patch.object(source, 'fetch', side_effect=requests.HTTPError('403 Forbidden', response=response)):
            with self.assertRaises(requests.HTTPError):
                source.collect()
            service = ScraperService(logging.getLogger('test'), NormalizeService(), RenderService())
            with patch.object(service, '_build_source', return_value=source):
                records, errors = service.collect([source.config], NOW)
            self.assertEqual(records, [])
            self.assertEqual(len(errors), 1)
            self.assertEqual(service.source_health['CAPES']['status'], 'falha_acesso')

    def test_html_incompativel_nao_vira_ausencia(self):
        for source in (CAPESSource(config('CAPES', CAPES_LIST)), CNPQSource(config('CNPQ', CNPQ_LIST))):
            with self.assertRaises(SourceParseError):
                source.parse('<html>Erro ou manutencao</html>')

    def test_ausencia_explicita(self):
        self.assertEqual(CAPESSource(config('CAPES', CAPES_LIST)).parse(
            '<h2>Editais Abertos</h2><p>Nenhum edital aberto</p>'), [])
        self.assertEqual(CNPQSource(config('CNPQ', CNPQ_LIST)).parse(
            '<main>Nenhum resultado encontrado</main>'), [])

    def test_catedra_separa_cadastramento_resultado_e_hora(self):
        soup = document('<table><tr><td>Cadastro da instituição</td><td>28 de dezembro de 2026</td></tr>'
                        '<tr><td>Inscrição das propostas</td><td>Até às 17h do dia 30 de dezembro de 2026 (horário de Brasília)</td></tr>'
                        '<tr><td>Divulgação do resultado</td><td>30 de junho de 2027</td></tr></table>')
        row = enrich_federal({}, soup, '')
        self.assertEqual(row['data_expiracao'], '2026-12-30T17:00:00-03:00')

    def test_cnpq_intervalo_e_ano_inconsistente(self):
        row = enrich_federal({}, document('<ul><li>Inscrições: 07/10/2026 a 07/01/2027</li></ul>'), '')
        self.assertEqual(row['data_abertura'], '2026-10-07')
        self.assertEqual(row['data_expiracao'], '2027-01-07')
        row = enrich_federal({}, document('<p>Inscrições: 15/12/2026 a 31/03/2026</p>'), '')
        self.assertNotIn('data_expiracao', row)

    def test_cnpq_35_documento_corrige_ano_sem_liberar_publicacao(self):
        from datetime import datetime
        from src.services.recovered_deadlines import read_documented_deadlines, reconcile_documented_deadlines
        ledger = read_documented_deadlines()
        key, record = next((key, value) for key, value in ledger['registros'].items()
                           if '/chamada-no-35-2026/' in value['link_catalogado'])
        row = {'id':key,'link':record['link_catalogado'],'status':'novo'}
        self.assertEqual(reconcile_documented_deadlines([row], ledger, now=datetime.fromisoformat(NOW))['aplicados'], 1)
        self.assertEqual(row['data_expiracao'], '2027-03-31T23:59:00-03:00')
        self.assertTrue(row['prazo_fonte_documental'].endswith('/Chamada_35_2026.pdf'))
        self.assertTrue(row['bloqueio_recuperacao_prazo'])
        self.assertFalse(row['pronto_para_postagem'])

    def test_hold_do_pdf_recuperado_em_registro_existente(self):
        from src.services.dedup_service import DedupService
        from src.models import Edital
        fields = dict(id='test-pdf', titulo='Chamada CNPq', orgao='CNPq', fonte='CNPQ', uf='BR',
                      categoria='pesquisa', link='https://www.gov.br' + CALL, resumo='Pesquisa',
                      publico_alvo='Pesquisadores', data_abertura=None, data_expiracao=None,
                      data_ultima_coleta=NOW)
        original = Edital(**fields).to_dict()
        incoming = Edital(**{**fields, 'data_expiracao':'2027-03-31', 'bloqueio_recuperacao_prazo':True,
                             'prazo_fonte_documental':'https://www.gov.br/chamada.pdf',
                             'prazo_fase_recuperada':'submissao_propostas'})
        merged, _ = DedupService().merge(DedupService().index_existing([original]), [incoming])
        self.assertTrue(merged[0].bloqueio_recuperacao_prazo)
        self.assertFalse(opportunity_gate(merged[0].to_dict())[0])

    def test_prazos_ambiguos_e_sem_publico_nao_liberam(self):
        soup = document('<table><tr><td>Inscrição das propostas até</td><td>30/12/2026</td></tr>'
                        '<tr><td>Inscrição de propostas até</td><td>31/12/2026</td></tr></table>')
        self.assertNotIn('data_expiracao', enrich_federal({}, soup, ''))
        self.assertFalse(opportunity_gate({'titulo':'Chamada CNPq', 'fonte':'CNPQ',
                         'data_expiracao':'2099-01-01', 'publico_alvo':''})[0])

    def test_saude_persistencia_e_recuperacao(self):
        row = {'status':'falha_acesso','encontrados':0,'coletados':0,'sem_prazo':0}
        report = update_health({}, {'CAPES': row}, NOW)
        report = update_health(report, {'CAPES':row}, NOW)
        self.assertEqual(report['fontes']['CAPES']['ciclos_degradados_consecutivos'], 2)
        report = update_health(report, {'CAPES':{**row,'status':'operacional','encontrados':3}}, NOW)
        self.assertEqual(report['fontes']['CAPES']['ciclos_degradados_consecutivos'], 0)
        self.assertEqual(report['fontes']['CAPES']['ultima_coleta_com_itens'], NOW)

class TestBackfill(unittest.TestCase):
    def test_backfill_conservador_e_idempotente(self):
        from datetime import datetime
        from src.models import Edital
        from src.reprocess_federal import prepare_backfill
        now = datetime.fromisoformat(NOW)
        row = Edital(id='test-catedra', titulo='Programa Cátedra', orgao='CAPES',
                     fonte='CAPES', uf='BR', categoria='bolsa',
                     link='https://www.gov.br/capes/pt-br/catedra',
                     resumo='Programa de mobilidade de pesquisadores', publico_alvo='',
                     data_abertura=None, data_expiracao='2026-12-30T17:00:00-03:00',
                     data_ultima_coleta=NOW).to_dict()
        expired = {**row,'id':'expirado','link':row['link']+'/expirado','data_expiracao':'2026-12-16'}
        missing = {**row,'id':'sem-prazo','link':row['link']+'/sem-prazo','data_expiracao':None}
        catalog, report = prepare_backfill([], [row, expired, missing], now)
        self.assertEqual(len(catalog), 1)
        self.assertEqual(len(report['pendentes']), 1)
        self.assertTrue(catalog[0]['bloqueio_recuperacao_prazo'])
        self.assertFalse(catalog[0]['pronto_para_postagem'])
        repeated, again = prepare_backfill(catalog, [row], now)
        self.assertEqual(repeated, catalog)
        self.assertEqual(again['adicionados'], [])


if __name__ == '__main__':
    unittest.main()
