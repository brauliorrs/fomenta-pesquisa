import logging
import unittest
from types import SimpleNamespace
from unittest.mock import patch


from src.services.deadline_audit_service import DeadlineAuditService
from src.services.scraper_service import ScraperService
from src.services.normalize_service import NormalizeService
from src.services.render_service import RenderService
from src.services.deadline_evidence import (
    assess_deadline, extract_registration_deadlines, parse_date_token,
)


def item(id, due=None, ready=False):
    return {
        'id': id, 'titulo': f'Edital {id}/2026 de fomento',
        'fonte': 'FAP', 'link': f'https://fap.org.br/editais/{id}',
        'data_expiracao': due, 'pronto_para_postagem': ready,
        'status': 'novo', 'bloqueio_editorial_definitivo': False,
    }


class EvidenceTests(unittest.TestCase):
    def test_data_do_evento_e_resultado_nao_sao_inscricao(self):
        raw = ('Feira de ciencia: realizada em 26/11/2026.\n'
               'Resultado e divulgado em 27/11/2026.\n'
               'Prazo de contratacao dos aprovados: 30/11/2026.')
        self.assertEqual(extract_registration_deadlines(raw), [])

    def test_uso_da_ultima_data_da_pagina_nao_e_aceito(self):
        raw = ('Inscricoes de 01/11/2026 ate 18/11/2026\n'
               'Resultado: 25/11/2026\n'
               'Contratacao: 30/11/2026.')
        self.assertEqual(
            [x['data'] for x in extract_registration_deadlines(raw)],
            ['2026-11-18'],
        )

    def test_prazo_apos_rotulo_na_linha_seguinte(self):
        raw = 'Data-limite para submissao de propostas\n03/12/2026'
        self.assertEqual(
            [x['data'] for x in extract_registration_deadlines(raw)],
            ['2026-12-03'],
        )

    def test_documento_em_ingles_com_retificacao_tem_duas_datas(self):
        raw = ('Deadline for submission of full proposals: '
               'November 19, 2026 December 3, 2026')
        self.assertEqual(
            [x['data'] for x in extract_registration_deadlines(raw)],
            ['2026-11-19', '2026-12-03'],
        )
        row = assess_deadline(item('a', '2026-12-03'), raw,
                              '2026-11-26T09:00:00-03:00', 'https://fap.org.br')
        self.assertEqual(row['classificacao'], 'multiplos_prazos_revisao')

    def test_nao_inferir_ano_ausente(self):
        self.assertEqual(extract_registration_deadlines(
            'Inscricoes abertas ate 23 de marco.'), [])

    def test_candidato_recuperacao_nao_autoriza_publicar(self):
        record = assess_deadline(
            item('test'), 'Inscricoes ate 14 de dezembro de 2026',
            '2026-11-26T09:00:00-03:00', 'https://fap.org.br/editais/test',
        )
        self.assertEqual(record['classificacao'], 'possivel_recuperacao')
        self.assertEqual(record['datas_identificadas'], ['2026-12-14'])
        self.assertFalse(record['publicacao_autorizada_pela_auditoria'])

    def test_divergencia_independente_de_data_futura(self):
        record = assess_deadline(
            item('test', '2027-12-31'),
            'Inscricoes abertas ate 23 de marco de 2026',
            '2026-11-26T09:00:00-03:00', 'https://fap.org.br',
        )
        self.assertEqual(record['classificacao'], 'prazo_de_inscricao_ja_decorrido')

    def test_prazo_cadastrado_corroborado_so_com_contexto(self):
        record = assess_deadline(
            item('test', '2026-12-14'),
            'Data-limite para submissao de propostas: 14/12/2026',
            '2026-11-26T09:00:00-03:00', 'https://fap.org.br',
        )
        self.assertEqual(record['classificacao'], 'prazo_corroborado_por_trecho')

    def test_pdf_ou_html_nao_visitam_servidores_locais(self):
        audit = DeadlineAuditService(logging.getLogger('test'))
        for bad in ('http://127.0.0.1/admin', 'http://localhost/editais',
                    'https://user:password@site.com/editais',
                    'http://10.2.3.4/', 'file:///etc/passwd'):
            with self.subTest(url=bad):
                self.assertFalse(audit.safe_url(bad))

    def test_sweep_rotativo_todos_os_sem_prazo(self):
        called = []
        def fetch(url):
            called.append(url)
            return 'Inscricoes ate 14/12/2026', url, ''
        audit = DeadlineAuditService(logging.getLogger('test'), fetch)
        audit.MAX_READY = 2
        audit.MAX_MISSING = 3
        records = [item(f'{x:02d}') for x in range(7)]
        state = {}
        for i in range(3):
            state = audit.run(records, state, f'2026-11-{26+i:02d}T09:00:00-03:00')
        self.assertEqual(len(state['registros']), 7)
        self.assertEqual(len(set(called)), 7)
        self.assertEqual(state['sumario']['sem_prazo_elegiveis_para_auditoria'], 7)

    def test_auditoria_nao_altera_os_editais_originais(self):
        edital = item('a', None)
        original = edital.copy()
        audit = DeadlineAuditService(
            logging.getLogger('test'),
            lambda url: ('Inscricoes ate 14/12/2026', url, ''),
        )
        audit.run([edital], {}, '2026-11-26T09:00:00-03:00')
        self.assertEqual(edital, original)


    def test_integracao_scraper_nao_adota_ultima_data_da_pagina(self):
        service = ScraperService(
            logging.getLogger('test-scraper'), NormalizeService(), RenderService(),
        )
        response = SimpleNamespace(
            url='https://fap.org.br/noticias/feira',
            headers={'content-type': 'text/html'},
            text='<main><p>Feira cientifica em 26/11/2026.</p>'
                 '<p>Prazo da contratacao: 30/11/2026.</p></main>',
        )
        with patch.object(service, '_request', return_value=response):
            edital = service._enrich_item(
                {'link': response.url, 'fonte': 'FAP', 'titulo': 'Feira cientifica'},
                '2026-11-26T09:00:00-03:00',
            )
        self.assertIsNone(edital.get('data_expiracao'))
        self.assertIsNone(edital.get('data_abertura'))

    def test_integracao_scraper_recupera_prazo_com_evidencia(self):
        service = ScraperService(
            logging.getLogger('test-scraper'), NormalizeService(), RenderService(),
        )
        response = SimpleNamespace(
            url='https://fap.org.br/editais/14',
            headers={'content-type': 'text/html'},
            text='<main><p>As inscricoes para a chamada estao abertas '
                 'ate 14/12/2026.</p><p>Resultado em 20/12/2026</p></main>',
        )
        with patch.object(service, '_request', return_value=response):
            edital = service._enrich_item(
                {'link': response.url, 'fonte': 'FAP', 'titulo': 'Chamada de pesquisa'},
                '2026-11-26T09:00:00-03:00',
            )
        self.assertEqual(edital['data_expiracao'], '2026-12-14')


    def test_recurso_administrativo_nao_conta_como_prazo_de_inscricao(self):
        raw = (
            '10.5 Prazo para recurso referente às propostas inelegíveis '
            'Até 2 (dois) dias úteis após a divulgação de elegibilidade; '
            '10.6 Divulgação final das propostas elegíveis '
            'A partir de 01 de dezembro de 2026;'
        )
        self.assertEqual(extract_registration_deadlines(raw), [])
        row = assess_deadline(
            item('fappr', '2026-11-30'), raw,
            '2026-11-26T19:00:00-03:00', 'https://fappr.pr.gov.br/cp20.pdf'
        )
        self.assertEqual(row['classificacao'], 'sem_evidencia_de_inscricao')

    def test_rodizio_sem_prazo_amostra_fontes_diversas(self):
        sampled_sources = []
        def fetch(url):
            sampled_sources.append(url.split('/')[-2])
            return '', url, ''
        audit = DeadlineAuditService(logging.getLogger('test'), fetch)
        audit.MAX_MISSING = 3
        registros = []
        for fonte in ('A', 'B', 'C'):
            for x in range(5):
                item_x = item(f'{fonte.lower()}-{x}')
                item_x['fonte'] = fonte
                item_x['link'] = f'https://fap.org.br/{fonte}/{x}'
                registros.append(item_x)
        report = audit.run(registros, {}, '2026-11-26T19:00:00-03:00')
        self.assertEqual(set(sampled_sources), {'A', 'B', 'C'})
        self.assertEqual(report['sumario']['fontes_distintas_sem_prazo_consultadas'], 3)

    def test_prazo_divergente_reavaliado_no_mesmo_dia(self):
        count = []
        def fetch(url):
            count.append(url)
            return ('Prazo de recurso referente às propostas elegíveis '
                    '01/12/2026', url, '')
        audit = DeadlineAuditService(logging.getLogger('test'), fetch)
        edital = item('fappr', '2026-11-30', True)
        old = {'registros': {
            'fappr': {
                'classificacao': 'prazo_divergente',
                'verificado_em': '2026-11-26T19:00:00-03:00',
            }
        }}
        report = audit.run([edital], old, '2026-11-26T19:15:00-03:00')
        self.assertEqual(len(count), 1)
        self.assertEqual(report['registros']['fappr']['classificacao'],
                         'sem_evidencia_de_inscricao')


    def test_inicio_do_prazo_nao_e_fim_da_submissao(self):
        texto = (
            'Início do prazo para submissão de propostas 13/07/2026\n'
            'Término do prazo para submissão de propostas (até às 17h) 09/11/2026'
        )
        self.assertEqual(
            [e['data'] for e in extract_registration_deadlines(texto)],
            ['2026-11-09'],
        )

    def test_avaliacao_de_inscricoes_nao_gera_prazo(self):
        texto = (
            'Encerramento das inscrições 20 de outubro de 2025\n'
            'Avaliação das inscrições pelo comitê de seleção 21 a 28 de outubro de 2025'
        )
        self.assertEqual(
            [e['data'] for e in extract_registration_deadlines(texto)],
            ['2025-10-20'],
        )

    def test_multiplas_datas_todas_passadas_nao_sao_ativas(self):
        texto = (
            'Prazo final de inscrições até 25 de janeiro de 2024\n'
            'Prazo final para submissão de propostas completas 4 de abril de 2024'
        )
        row = assess_deadline(
            item('serrapilheira'), texto, '2026-11-27T09:00:00-03:00',
            'https://serrapilheira.org/chamada',
        )
        self.assertEqual(row['classificacao'], 'prazo_de_inscricao_ja_decorrido')
        self.assertFalse(row['publicacao_autorizada_pela_auditoria'])

    def test_prio_dos_registros_que_ainda_nao_foram_visitados(self):
        vistos = []
        def fetch(url):
            vistos.append(url.split('/')[-1])
            return '', url, ''
        audit = DeadlineAuditService(logging.getLogger('test'), fetch)
        audit.MAX_MISSING = 2
        rows = [item(f'e{i}') for i in range(5)]
        prior = {'registros': {
            'e0': {'classificacao':'sem_evidencia_de_inscricao',
                   'link_cadastrado': rows[0]['link']},
            'e1': {'classificacao':'sem_evidencia_de_inscricao',
                   'link_cadastrado': rows[1]['link']},
        }}
        report = audit.run(rows, prior, '2026-11-27T09:00:00-03:00')
        self.assertEqual(len(vistos), 2)
        self.assertTrue(set(vistos).isdisjoint({'e0', 'e1'}))
        self.assertEqual(report['sumario']['consultados_nesta_execucao'], 2)

    def test_intervalo_explicito_ipea_tem_um_prazo_final(self):
        texto = 'Prazo de inscrição: 06/10/2026 a 19/10/2026'
        evidencias = extract_registration_deadlines(texto)
        self.assertEqual([x['data'] for x in evidencias], ['2026-10-19'])
        registro = assess_deadline(
            item('ipea'), texto, '2026-11-26T19:00:00-03:00',
            'https://ipea.gov.br/chamada-032',
        )
        self.assertEqual(registro['classificacao'], 'prazo_de_inscricao_ja_decorrido')

    def test_caso_ambiguo_sem_prazo_reavaliado_fora_do_rodizio(self):
        vistos = []
        def fetch(url):
            vistos.append(url)
            return 'Prazo de inscricao: 06/10/2026 a 19/10/2026', url, ''
        audit = DeadlineAuditService(logging.getLogger('test'), fetch)
        audit.MAX_MISSING = 1
        lista = [item('a'), item('b'), item('c')]
        old = {
            'cursor_sem_prazo': 0,
            'registros': {
                'c': {'classificacao': 'multiplos_prazos_revisao',
                      'verificado_em': '2026-11-26T19:00:00-03:00'},
            },
        }
        result = audit.run(lista, old, '2026-11-26T19:26:00-03:00')
        self.assertEqual(result['sumario']['revisoes_ambiguas_nesta_execucao'], 1)
        self.assertEqual(result['registros']['c']['classificacao'], 'prazo_de_inscricao_ja_decorrido')
        self.assertEqual(len(vistos), 2)

    def test_fapern_nao_adota_resultado_da_noticia_como_inscricao(self):
        from src.sources.fapern import FAPERNSource
        summary='Aberta chamada para projetos científicos'
        content=('Evento em 10/11/2026.\nPrazo de inscrição até 18/12/2026\n'
                 'Resultado final 20/01/2027. Contratação em 18/02/2027.')
        self.assertEqual(FAPERNSource._extract_deadline(None,summary,content,'2026-11-01'),
                         '2026-12-18')
        only_results=('Divulgação do resultado em 20/01/2027.\n'
                      'Prazo de contratação em 18/02/2027.')
        self.assertIsNone(FAPERNSource._extract_deadline(None,summary,only_results,'2026-11-01'))

    def test_fapesq_prazo_explicitado_e_datas_de_resultado(self):
        from src.sources.fapesq import FAPESQSource
        texto=('Lançamento do edital em 14/11/2026.\n'
               'Prazo para submissão de propostas até 19/12/2026.\n'
               'Resultado em 21/01/2027.')
        self.assertEqual(FAPESQSource._extract_deadline(None,texto),'2026-12-19')
        self.assertIsNone(FAPESQSource._extract_deadline(None,
            'Resultado de projetos em 21/01/2027. Contratação em 15/02/2027.'))

    def test_fapac_nao_trata_capa_jpg_como_edital(self):
        from src.models import SourceConfig
        from src.sources.fapac import FAPACSource
        cfg=SourceConfig(nome='FAPAC', sigla='FAPAC', uf='AC',
            site_oficial='https://fapac.ac.gov.br',
            pagina_editais='https://fapac.ac.gov.br/editais',
            tipo_coleta='html')
        html=('<main><a href="/wp-content/uploads/2026/05/EDITAL-PDPG-01.2026-pdf-724x1024.jpg">'
              'Edital PDPG 01/2026</a>'
              '<a href="/wp-content/uploads/2026/05/EDITAL-02-2026.pdf">'
              'Edital 02/2026 de pesquisa</a></main>')
        items=FAPACSource(cfg).parse(html)
        self.assertEqual(len(items),1)
        self.assertTrue(items[0]['link'].endswith('.pdf'))

    def test_auditor_falha_http_503_tem_um_retry_seguro(self):
        from unittest.mock import Mock
        service=DeadlineAuditService(logging.getLogger('retry-test'))
        fail=Mock()
        fail.status_code=503
        success=Mock()
        success.status_code=200
        success.content=b'<html><main>Inscricoes ate 14/12/2026</main></html>'
        success.text=success.content.decode()
        success.headers={'content-type':'text/html'}
        success.raise_for_status.return_value=None
        with patch('src.services.deadline_audit_service.requests.get',
                   side_effect=[fail,success]) as get:
            content, retrieved, error=service._fetch_text('https://fap.org.br/edital')
        self.assertEqual(error,'')
        self.assertIn('14/12/2026',content)
        self.assertEqual(get.call_count,2)

    def test_auditor_timeout_e_imagem_falham_sem_liberacao(self):
        from unittest.mock import Mock
        from requests import Timeout
        service=DeadlineAuditService(logging.getLogger('failure-test'))
        with patch('src.services.deadline_audit_service.requests.get',
                   side_effect=[Timeout('temporario'),Timeout('persistente')]) as get:
            raw,url,error=service._fetch_text('https://fap.org.br/edital')
        self.assertEqual(error,'timeout_http')
        self.assertEqual(get.call_count,2)
        response=Mock()
        response.status_code=200
        response.headers={'content-type':'image/jpeg'}
        response.content=b'jpeg'
        response.raise_for_status.return_value=None
        with patch('src.services.deadline_audit_service.requests.get',return_value=response):
            raw,url,error=service._fetch_text('https://fap.org.br/capa.jpg')
        self.assertEqual(error,'imagem_nao_e_documento_textual')

    def test_resumo_por_fonte_reconhece_recuperacao_transitoria(self):
        state={'registros':{'id':{'id':'id','fonte':'FAP',
                                 'link_cadastrado':'https://fap.org.br/editais/id',
                                 'classificacao':'falha_http_503'}}}
        service=DeadlineAuditService(logging.getLogger('recover-test'),
            lambda url:('Inscricoes ate 14/12/2026',url,''))
        now='2026-11-27T09:00:00-03:00'
        report=service.run([item('id')],state,now)
        self.assertEqual(report['sumario']['falhas_de_acesso_recuperadas_na_execucao'],1)
        self.assertEqual(report['sumario']['novos_candidatos_a_recuperacao'],1)
        self.assertFalse(report['registros']['id']['publicacao_autorizada_pela_auditoria'])

    def test_p1_anexo_pdf_unico_e_mesmo_dominio(self):
        from bs4 import BeautifulSoup
        audit = DeadlineAuditService(logging.getLogger('pdf-link-test'))
        base='https://fap.org.br/chamada/2026'
        single=BeautifulSoup('<article><a href="/edital-01.pdf">Edital completo</a></article>','html.parser')
        self.assertEqual(audit._single_official_pdf(single,base),
                         'https://fap.org.br/edital-01.pdf')
        foreign=BeautifulSoup('<a href="https://externo.org/edital.pdf">Edital</a>','html.parser')
        self.assertIsNone(audit._single_official_pdf(foreign,base))
        multiple=BeautifulSoup(
            '<a href="/a.pdf">Edital 1</a><a href="/b.pdf">Edital 2</a>',
            'html.parser')
        self.assertIsNone(audit._single_official_pdf(multiple,base))

    def test_p1_html_recupera_prazo_no_anexo_oficial_unico(self):
        from unittest.mock import Mock
        from types import SimpleNamespace
        audit=DeadlineAuditService(logging.getLogger('pdf-fallback'))
        html=Mock(status_code=200, headers={'content-type':'text/html'},
                  content=b'<main><a href="/edital.pdf">Edital</a></main>',
                  text='<main><a href="/edital.pdf">Edital</a></main>')
        pdf=Mock(status_code=200, headers={'content-type':'application/pdf'},
                 content=b'fake-pdf', text='')
        pages=[SimpleNamespace(extract_text=lambda: '') for i in range(14)]
        pages.append(SimpleNamespace(extract_text=lambda:
            'Prazo final de inscricoes ate 18/12/2026'))
        with patch('src.services.deadline_audit_service.requests.get',
                   side_effect=[html,pdf]) as get, patch(
                   'src.services.deadline_audit_service.PdfReader',
                   return_value=SimpleNamespace(pages=pages)):
            text,url,error=audit._fetch_text('https://fap.org.br/chamada')
        self.assertEqual(error,'')
        self.assertEqual(url,'https://fap.org.br/edital.pdf')
        self.assertIn('18/12/2026',text)
        self.assertEqual(get.call_count,2)

    def test_p1_multiplos_anexos_nao_sao_adivinhados(self):
        from unittest.mock import Mock
        audit=DeadlineAuditService(logging.getLogger('no-guess'))
        body=('<main><a href="/a.pdf">Edital 1</a>'
              '<a href="/b.pdf">Edital 2</a></main>')
        html=Mock(status_code=200,headers={'content-type':'text/html'},
                  content=body.encode(),text=body)
        with patch('src.services.deadline_audit_service.requests.get',
                   return_value=html) as get:
            text,url,error=audit._fetch_text('https://fap.org.br/listagem')
        self.assertEqual(error,'')
        self.assertEqual(url,'https://fap.org.br/listagem')
        self.assertEqual(get.call_count,1)

    def test_p1_concorrencia_limitada_por_host_e_sem_duplicidade(self):
        import time
        from threading import Lock
        counter={'active':0,'max_active':0}
        lock=Lock()
        def fetch(url):
            with lock:
                counter['active'] += 1
                counter['max_active'] = max(counter['max_active'],counter['active'])
            time.sleep(0.02)
            with lock:
                counter['active'] -= 1
            return 'Prazo final de inscricoes ate 14/12/2026',url,''
        service=DeadlineAuditService(logging.getLogger('parallel-audit'))
        service.fetch_text=fetch
        service._parallel_fetch=True
        service.MAX_MISSING=6
        rows=[item(f'host-{x}') for x in range(6)]
        result=service.run(rows,{},'2026-11-27T16:00:00-03:00')
        self.assertEqual(result['sumario']['consultados_nesta_execucao'],6)
        self.assertEqual(len(result['registros']),6)
        self.assertLessEqual(counter['max_active'],2)
        self.assertGreaterEqual(counter['max_active'],1)
        self.assertTrue(all(r['classificacao']=='possivel_recuperacao'
                            for r in result['registros'].values()))

    def test_issue27_tabela_intervalo_identifica_apenas_fim(self):
        raw='Cronograma: periodo de inscricoes de projetos | 01/11/2026 | 15/12/2026'
        self.assertEqual(
            [x['data'] for x in extract_registration_deadlines(raw)],
            ['2026-12-15'],
        )

    def test_issue27_tabela_celulas_com_inicio_e_fim(self):
        raw='Submissao de propostas\nInicio: 01/11/2026\nFim: 16/12/2026'
        self.assertEqual(
            [x['data'] for x in extract_registration_deadlines(raw)],
            ['2026-12-16'],
        )

    def test_issue27_rejeita_resultado_ou_recursos_mesmo_na_tabela(self):
        raw=('Resultado final | 20/12/2026\n'
             'Periodo de recursos | 21/12/2026 | 22/12/2026\n'
             'Contratacao | fim: 23/12/2026')
        self.assertEqual(extract_registration_deadlines(raw), [])

    def test_issue27_recupera_tabela_mas_deixa_publicacao_bloqueada(self):
        from src.services.deadline_candidates import build_deadline_candidates
        from datetime import date
        record=item('abc')
        source=('Periodo de inscricoes de projetos | 01/11/2026 | 15/12/2026')
        audit=assess_deadline(record,source,'2026-11-28T10:00:00-03:00',
                              record['link'])
        self.assertEqual(audit['classificacao'],'possivel_recuperacao')
        ledger=build_deadline_candidates([record],
            {'generated_at':'2026-11-28T10:00:00-03:00','registros':{'abc':audit}},
            date(2026,11,28))
        self.assertEqual(ledger['sumario']['candidatos_para_validacao'],1)
        self.assertEqual(ledger['registros']['abc']['prazo_candidato'],'2026-12-15')
        self.assertFalse(ledger['registros']['abc']['publicacao_autorizada'])
        self.assertIsNone(record['data_expiracao'])

    def test_issue27_sem_candidato_se_url_de_terceiro_ou_prazo_passado(self):
        from src.services.deadline_candidates import build_deadline_candidates
        from datetime import date
        original=item('abc')
        e=assess_deadline(original,
            'Inscricoes ate 15/12/2026','2026-11-28T10:00:00-03:00',
            'https://terceiro.example.org/edital')
        report={'generated_at':'2026-11-28T10:00:00-03:00','registros':{'abc':e}}
        self.assertFalse(build_deadline_candidates([original],report,date(2026,11,28))['registros'])
        e['url_consultada']=original['link']
        self.assertFalse(build_deadline_candidates([original],report,date(2026,12,16))['registros'])
        e['classificacao']='multiplos_prazos_revisao'
        self.assertFalse(build_deadline_candidates([original],report,date(2026,11,28))['registros'])

    def test_issue27_espelho_facepe_apenas_falha_transitoria(self):
        from requests import Timeout
        from unittest.mock import Mock
        from types import SimpleNamespace
        service=DeadlineAuditService(logging.getLogger('facepe-fallback'))
        original='https://www.facepe.br/wp-content/uploads/2026/11/edital.pdf'
        mirror='https://www2.facepe.br/wp-content/uploads/2026/11/edital.pdf'
        response=Mock(status_code=200,headers={'content-type':'application/pdf'},
                      content=b'pdf',text='')
        response.raise_for_status.return_value=None
        page=SimpleNamespace(extract_text=lambda:'Inscricoes ate 18/12/2026')
        with patch('src.services.deadline_audit_service.requests.get',
                   side_effect=[Timeout('offline'),Timeout('offline'),response]) as get, patch(
             'src.services.deadline_audit_service.PdfReader',
             return_value=SimpleNamespace(pages=[page])):
            raw,url,error=service._fetch_text(original)
        self.assertEqual(error,'')
        self.assertEqual(url,mirror)
        self.assertIn('18/12/2026',raw)
        self.assertEqual(get.call_count,3)
        self.assertIsNone(service._facepe_official_mirror(
            'https://www.facepe.br.evil.org/wp-content/uploads/x.pdf'))

    def test_issue27_nao_tenta_espelho_facepe_apos_403(self):
        from requests import HTTPError
        from unittest.mock import Mock
        service=DeadlineAuditService(logging.getLogger('facepe-403'))
        url='https://www.facepe.br/wp-content/uploads/2026/11/edital.pdf'
        denied=Mock(status_code=403,headers={},content=b'')
        denied.raise_for_status.side_effect=HTTPError('403',response=denied)
        with patch('src.services.deadline_audit_service.requests.get',
                   return_value=denied) as get:
            raw,retrieved,error=service._fetch_text(url)
        self.assertEqual(error,'falha_http_403')
        self.assertEqual(get.call_count,1)

    def test_issue27_filtra_noticia_sem_inscricao_mas_mantem_chamada(self):
        from src.services.source_triage import is_clear_non_application_news
        from src.services.opportunity_guard import opportunity_gate
        from datetime import datetime
        from zoneinfo import ZoneInfo
        news={'titulo':'Fapern celebra 23 anos de incentivo à ciência',
              'link':'https://www.fapern.rn.gov.br/materia/celebra',
              'data_expiracao':'2026-12-10','status':'novo'}
        self.assertTrue(is_clear_non_application_news(news))
        self.assertFalse(opportunity_gate(news,datetime(
            2026,11,28,10,tzinfo=ZoneInfo('America/Sao_Paulo')))[0])
        real={'titulo':'FAPERN abre inscrições para edital de pesquisa',
              'link':'https://www.fapern.rn.gov.br/materia/chamada',
              'data_expiracao':'2026-12-10'}
        self.assertFalse(is_clear_non_application_news(real))

    def test_issue27_candidato_facepe_espelho_mesma_fundacao(self):
        from src.services.deadline_candidates import _same_official_origin
        self.assertTrue(_same_official_origin(
            'https://www.facepe.br/wp-content/uploads/edital.pdf',
            'https://www2.facepe.br/wp-content/uploads/edital.pdf'))
        self.assertFalse(_same_official_origin(
            'https://www.facepe.br/wp-content/uploads/edital.pdf',
            'https://outro.org.br/wp-content/uploads/edital.pdf'))

    def test_errata_com_prazo_divergente_nao_escolhe_a_maior_data(self):
        from unittest.mock import Mock
        from types import SimpleNamespace
        audit = DeadlineAuditService(logging.getLogger('errata'))
        page = ('<main>Inscricoes ate 01/12/2026'
                '<a href="/errata-prazo.pdf">Errata 01</a></main>')
        html = Mock(status_code=200, headers={'content-type':'text/html'},
                    content=page.encode(), text=page)
        pdf = Mock(status_code=200, headers={'content-type':'application/pdf'},
                   content=b'pdf')
        pdf.raise_for_status.return_value = None
        html.raise_for_status.return_value = None
        page_text = SimpleNamespace(
            extract_text=lambda: 'Prazo de inscricoes ate 15/12/2026')
        with patch('src.services.deadline_audit_service.requests.get',
                   side_effect=[html, pdf]) as get, patch(
            'src.services.deadline_audit_service.PdfReader',
            return_value=SimpleNamespace(pages=[page_text])
        ):
            raw, url, error = audit._fetch_text('https://fap.org.br/edital')
        self.assertEqual(error, '')
        self.assertEqual(url, 'https://fap.org.br/errata-prazo.pdf')
        self.assertEqual(get.call_count, 2)
        assessed = assess_deadline(item('errata'), raw,
            '2026-11-29T10:00:00-03:00', url)
        self.assertEqual(assessed['classificacao'], 'multiplos_prazos_revisao')
        self.assertFalse(assessed['publicacao_autorizada_pela_auditoria'])

    def test_errata_inacessivel_nao_corroborra_prazo_antigo(self):
        from unittest.mock import Mock
        import requests
        audit = DeadlineAuditService(logging.getLogger('errata-hold'))
        page = ('<article>Inscricoes ate 01/12/2026'
                '<a href="/errata-01.pdf">Errata oficial</a></article>')
        html = Mock(status_code=200, headers={'content-type':'text/html'},
                    content=page.encode(), text=page)
        html.raise_for_status.return_value = None
        error_response = Mock(status_code=403, headers={}, content=b'')
        error_response.raise_for_status.side_effect = requests.HTTPError(
            '403', response=error_response)
        with patch('src.services.deadline_audit_service.requests.get',
                   side_effect=[html, error_response]) as get:
            raw, url, error = audit._fetch_text('https://fap.org.br/edital')
        self.assertEqual(error, 'errata_pendente_de_revisao')
        self.assertEqual(raw, '')
        self.assertEqual(get.call_count, 2)

    def test_erratas_multiplas_nao_escolhe_documento_arbitrario(self):
        from bs4 import BeautifulSoup
        audit = DeadlineAuditService(logging.getLogger('errata-multiple'))
        markup = ''.join('<a href="/errata-%d.pdf">Errata %d</a>' % (i,i)
                         for i in range(1,4))
        self.assertEqual(len(audit._official_errata_pdfs(
            BeautifulSoup(markup, 'html.parser'), 'https://fap.org.br/edital'
        )),3)

    def test_titulo_reune_mas_contem_submissao_ou_candidaturas_nao_excluido(self):
        from src.services.source_triage import is_clear_non_application_news
        self.assertFalse(is_clear_non_application_news({
            'titulo':'FAPERN reúne pesquisadores para submissão de propostas',
        }))
        self.assertFalse(is_clear_non_application_news({
            'titulo':'FAPERN reúne bolsistas para candidaturas até dezembro',
        }))
        self.assertTrue(is_clear_non_application_news({
            'titulo':'FAPERN reúne pesquisadores em evento comemorativo',
        }))




    def test_issue27_fapern_preserva_noticia_sem_anexo_inequivoco(self):
        from src.sources.fapern import FAPERNSource
        from src.models import SourceConfig
        cfg = SourceConfig(nome='FAPERN', sigla='FAPERN', uf='RN',
                           site_oficial='https://www.fapern.rn.gov.br',
                           pagina_editais='https://www.fapern.rn.gov.br/',
                           tipo_coleta='api', parser='generic', selectors={})
        source = FAPERNSource(cfg)
        news = 'https://www.fapern.rn.gov.br/materia/abertura/'
        html = '<a href="https://transforma.fbb.org.br/generate-pdf?id=263">PDF</a>'
        html += '<a href="/materia/outro/">Outra notícia</a>'
        self.assertIsNone(source._extract_notice_link(html, news))
        html += '<a href="/documentos/edital-11-2026.pdf">Edital 11/2026</a>'
        self.assertEqual(source._extract_notice_link(html, news),
                         'https://www.fapern.rn.gov.br/documentos/edital-11-2026.pdf')

    def test_issue27_facepe_titulo_completo_e_resultado_nao_e_edital(self):
        from src.sources.facepe import FACEPESource
        from src.models import SourceConfig
        cfg = SourceConfig(nome='FACEPE', sigla='FACEPE', uf='PE',
                           site_oficial='https://www.facepe.br',
                           pagina_editais='https://www2.facepe.br/editais/todos/',
                           tipo_coleta='html', parser='generic', selectors={})
        html = ('<h5><a href="/wp-content/uploads/edital.pdf">31/2026 -</a>'
                'Programa Cientista Arretado</h5><hr>'
                '<h5><a href="/wp-content/uploads/Resultado_Final.pdf">'
                '40/2024 -</a></h5><hr>'
                '<h5><a href="/wp-content/uploads/Anexo_III.DeclaracaoAmbiental.pdf">'
                'Anexo complementar</a></h5><hr>')
        items = FACEPESource(cfg).parse(html)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]['titulo'], '31/2026 - Programa Cientista Arretado')
        self.assertIsNone(items[0]['data_expiracao'])



    def test_issue27_facepe_cronograma_primeira_prorrogacao_fases_distintas(self):
        # Cronograma oficial de 03/11/2026: adendo 01, 22a rodada.
        # A homologacao em 14/12 nao e prazo de candidatura neste documento.
        text = ('Limite para submissão (Sistema AgilFAP) – 1ª Fase | 23/11/2026 (até 23h59)\n'
                'Resultado preliminar da 1ª Fase | A partir de 07/12/2026\n'
                'Homologação do resultado da 1ª Fase | A partir de 14/12/2026\n'
                'Disponibilização do formulário eletrônico para submissão | A partir de 15/12/2026\n'
                'Limite para submissão (Sistema AgilFAP) – 2ª Fase | 25/01/2027 (até 23h59)')
        row = assess_deadline({'id':'facepe-31','fonte':'FACEPE'}, text,
                              '2026-11-29T12:00:00-03:00',
                              'https://www2.facepe.br/wp-content/uploads/2026/11/2026.11.03-Adendo-01-Prorrogacao.pdf')
        self.assertEqual(row['datas_identificadas'], ['2026-11-23', '2027-01-25'])
        self.assertEqual(row['classificacao'], 'multiplos_prazos_revisao')
        self.assertFalse(row['publicacao_autorizada_pela_auditoria'])

    def test_issue27_facepe_segunda_prorrogacao_data_explicita_sem_resultados(self):
        # Fixture normalizada do comunicado oficial de 23/11/2026.
        # Ano explicitado na fixture; nao implica leitura automatica do PDF.
        text = ('Prazo de submissão da primeira fase até 14/12/2026 às 23h59\n'
                'Resultado preliminar da primeira fase a partir de 15/01/2027\n'
                'Homologação a partir de 29/01/2027')
        row = assess_deadline({'id':'facepe-31','fonte':'FACEPE'}, text,
                              '2026-11-29T12:00:00-03:00',
                              'https://www2.facepe.br/facepe-realiza-segunda-prorrogacao-das-inscricoes-do-edital-cientista-arretado-no-31-2026/')
        self.assertEqual(row['datas_identificadas'], ['2026-12-14'])
        self.assertEqual(row['classificacao'], 'possivel_recuperacao')
        self.assertFalse(row['publicacao_autorizada_pela_auditoria'])



    def test_confap_reconhece_edital_e_prazo_retificado_fapesp(self):
        service = ScraperService(logging.getLogger('confap'), NormalizeService(), RenderService())
        news_url = 'https://news.confap.org.br/fapesp-lanca-chamada-para-jovens-pesquisadores-internacionais/'
        call_url = 'https://fapesp.br/18389'
        news = SimpleNamespace(url=news_url, headers={'content-type':'text/html'},
            text='<article><a href="https://fapesp.br/pdf/peer_review.pdf">Peer review</a>'
                 '<a href="https://fapesp.br/18389">chamada de propostas</a>'
                 '<p>Prazo de submissão até 19/11/2026</p></article>')
        call = SimpleNamespace(url=call_url, headers={'content-type':'text/html'},
            text='<main><p>Deadline for submission of full proposals: '
                 '<s>November 19, 2026</s> December 3, 2026</p>'
                 '<a href="/pdf/peer_review.pdf">Peer review</a>'
                 '<p>Final result announcement: July 2027</p></main>')
        with patch.object(service,'_request',side_effect=[news,call]) as fetch:
            row=service._enrich_item({'fonte':'CONFAP','link':news_url,'titulo':'FAPESP lança chamada'},
                                     '2026-12-01T12:00:00-03:00')
        self.assertEqual(row['link'],call_url)
        self.assertEqual(row['data_expiracao'],'2026-12-03')
        self.assertEqual(fetch.call_count,2)

    def test_confap_nao_prioriza_anexo_ou_portal_generico(self):
        from bs4 import BeautifulSoup
        service = ScraperService(logging.getLogger('confap'), NormalizeService(), RenderService())
        url = 'https://www.bluepartnership.eu/funding-opportunity/sustainable-blue-economy-partnerships-fourth-joint-transnational-call'
        html = ('<article><a href="https://www.bluepartnership.eu/annex_g_co-branding_vf.pdf">Anexo</a>'
                '<a href="https://fapesp.br/sage">Inscrições</a>'
                '<a href="'+url+'">Acesse aqui a íntegra da 4ª chamada</a></article>')
        self.assertEqual(service._extract_official_link(BeautifulSoup(html,'html.parser')),url)

    def test_confap_apoio_complementar_nao_usa_prazo_europeu(self):
        service = ScraperService(logging.getLogger('confap'), NormalizeService(), RenderService())
        news_url = 'https://news.confap.org.br/chamada-msca/'
        local_url = 'https://confap.org.br/pt/editais/120/chamada-apoio-complementar'
        eu_url = 'https://marie-sklodowska-curie-actions.ec.europa.eu/funding/msca-doctoral-networks-2026'
        news = SimpleNamespace(url=news_url,headers={'content-type':'text/html'},
            text=f'<article><a href="{eu_url}">Chamada europeia</a><a href="{local_url}">Íntegra da chamada complementar</a></article>')
        local=SimpleNamespace(url=local_url,headers={'content-type':'text/html'},
            text='<main>Prazo de submissão das propostas na plataforma da União Europeia: 24 de novembro de 2026.'
                 '<p>Prazo de submissão às FAPs: datas a informar posteriormente.</p></main>')
        with patch.object(service,'_request',side_effect=[news,local]) as fetch:
            row=service._enrich_item({'fonte':'CONFAP','link':news_url,'titulo':'CONFAP lança chamada de apoio complementar MSCA'},
                                     '2026-12-01T12:00:00-03:00')
        self.assertEqual(row['link'],local_url)
        self.assertIsNone(row.get('data_expiracao'))
        self.assertEqual(fetch.call_count,2)

    def test_confap_nao_adota_data_antiga_se_edital_indisponivel(self):
        service = ScraperService(logging.getLogger('confap'), NormalizeService(), RenderService())
        news_url = 'https://news.confap.org.br/chamada/'
        news=SimpleNamespace(url=news_url,headers={'content-type':'text/html'},
            text='<article>Inscrições até 19/11/2026 <a href="https://fapesp.br/18389">chamada de propostas</a></article>')
        with patch.object(service,'_request',side_effect=[news,None]):
            row=service._enrich_item({'fonte':'CONFAP','link':news_url,'titulo':'Chamada'},
                                     '2026-12-01T12:00:00-03:00')
        self.assertEqual(row['link'],news_url)
        self.assertIsNone(row.get('data_expiracao'))



    def test_confap_prazo_recuperado_conserva_hold_apos_troca_de_url(self):
        from src.models import Edital
        from src.services.dedup_service import DedupService
        from src.main import normalize_payload_ids
        from src.services.opportunity_guard import opportunity_gate
        base = dict(titulo='FAPESP lança chamada para jovens pesquisadores internacionais',
                    orgao='CONFAP',fonte='CONFAP',uf='BR',categoria='pesquisa',
                    resumo='Chamada internacional',publico_alvo='Pesquisadores',
                    data_abertura=None,data_ultima_coleta='2026-12-01T12:00:00-03:00')
        old = Edital(id='anterior',link='https://fapesp.br/pdf/peer_review.pdf',
                     data_expiracao=None,**base)
        incoming = Edital(id='novo',link='https://fapesp.br/18389',
                          data_expiracao='2026-12-03',pronto_para_postagem=True,**base)
        dedup = DedupService()
        result, counters = dedup.merge(dedup.index_existing([old.to_dict()]), [incoming])
        payload = [row.to_dict() for row in result]
        normalize_payload_ids(payload, NormalizeService())
        self.assertEqual(len(payload),1)
        self.assertEqual(payload[0]['data_expiracao'],'2026-12-03')
        self.assertTrue(payload[0]['bloqueio_recuperacao_prazo'])
        self.assertFalse(payload[0]['pronto_para_postagem'])
        self.assertFalse(opportunity_gate(payload[0])[0])



    def test_fapdf_documento_principal_e_periodo_explicito(self):
        from src.sources.fapdf import FAPDFSource
        from src.models import SourceConfig
        cfg = SourceConfig(nome='FAPDF',sigla='FAPDF',uf='DF',
                           site_oficial='https://www.fap.df.gov.br',
                           pagina_editais='https://www.fap.df.gov.br/',tipo_coleta='html')
        source = FAPDFSource(cfg)
        url = cfg.site_oficial+'/documents/d/fap/edital-n-02-2026-fapdf-participa-pdf'
        markup = f'<button class="panel-header"><span class="panel-title">EDITAL 02/2026</span></button><div class="panel-body"><a href="{url}">Edital</a><a href="/documents/d/fap/anexo-edital-pdf">Anexo edital</a><a href="https://example.org/edital.pdf">Edital externo</a><p>Resultado 20/12/2026</p></div>'
        row = source.parse(markup)[0]
        self.assertEqual(row['link'],url)
        self.assertIsNone(row['data_abertura'])
        self.assertIsNone(row['data_expiracao'])
        self.assertEqual(source._extract_submission_period('Período de submissão: 01/12/2026 a 20/12/2026'),('01/12/2026','20/12/2026'))
        self.assertEqual(source._extract_submission_period('Período de submissão: 31/02/2026 a 20/12/2026'),(None,None))
        amended = markup.replace('</div>','<a href="/documents/d/fap/retificacao-pdf">Retificação</a></div>')
        row = source.parse(amended)[0]
        self.assertTrue(row['fapdf_retificacao_pendente'])
        service = ScraperService(logging.getLogger('fapdf'),NormalizeService(),RenderService())
        with patch.object(service,'_request') as fetch:
            self.assertIsNone(service._enrich_item(row,'2026-12-03T12:00:00-03:00')['data_expiracao'])
            fetch.assert_not_called()
        self.assertTrue(service._to_edital(row,'2026-12-03T12:00:00-03:00').bloqueio_recuperacao_prazo)



    def test_fapdf_multiplas_janelas_e_retificacao_de_resultado(self):
        from src.sources.fapdf import FAPDFSource
        from src.models import SourceConfig
        cfg=SourceConfig(nome='FAPDF',sigla='FAPDF',uf='DF',site_oficial='https://www.fap.df.gov.br',
                         pagina_editais='https://www.fap.df.gov.br/editais-fapdf-20261',tipo_coleta='html')
        src=FAPDFSource(cfg)
        self.assertEqual(src._extract_submission_period(
            'PERÍODOS DE SUBMISSÕES:\nABRIL e MAIO/2026 - 02 a 06/02/2026\n'
            'DEZEMBRO 2026, JANEIRO/2027 - 10 a 14/08/2026\n'
            'FEVEREIRO e MARÇO/2027 - 14/09/2026 a 18/09/2026\nRESULTADOS:\n20/12/2026 a 31/12/2026'),
            ('14/09/2026','18/09/2026'))
        self.assertEqual(src._extract_submission_period(
            'PERÍODOS DE SUBMISSÕES:\nEventos em MARÇO/ABRIL - De 1º/02/2026 a 18/02/2026\n'
            'Eventos em NOVEMBRO/DEZEMBRO - De 06/04/2026 a 20/04/2026'),
            ('06/04/2026','20/04/2026'))
        body=src.soup('<a href="/documents/d/fap/resultado-pdf">Retificação do Resultado Final</a>')
        self.assertEqual(src._amendment(body),(False,None,0))

    def test_fapdf_ultima_retificacao_e_fase_administrativa(self):
        from src.sources.fapdf import FAPDFSource
        from src.models import SourceConfig
        cfg=SourceConfig(nome='FAPDF',sigla='FAPDF',uf='DF',site_oficial='https://www.fap.df.gov.br',
                         pagina_editais='https://www.fap.df.gov.br/editais-fapdf-20261',tipo_coleta='html')
        src=FAPDFSource(cfg)
        original=cfg.site_oficial+'/documents/d/fap/chamada-original-pdf'
        revised=cfg.site_oficial+'/documents/d/fap/sei-chamada-publica-pdf'
        markup=f'<button class="panel-header"><span class="panel-title">CHAMADA 13/2026 PROFIX</span></button><div class="panel-body"><a href="{original}">Chamada 13/2026</a><a href="/documents/d/fap/segunda-pdf">2ª Retificação da Chamada 13/2026</a><a href="{revised}">3ª Retificação da Chamada 13/2026</a></div>'
        row=src.parse(markup)[0]
        self.assertEqual(row['link'],revised)
        self.assertEqual(row['fapdf_revisao_documental'],3)
        service=ScraperService(logging.getLogger('fapdf'),NormalizeService(),RenderService())
        with patch.object(DeadlineAuditService,'_fetch_text',return_value=(
                '3ª RETIFICAÇÃO\nData limite para submissão das propostas 23/11/2026\nResultado final 27/01/2027',
                revised,'')):
            result=service._enrich_item(row,'2026-12-03T12:00:00-03:00')
        self.assertEqual(result['data_expiracao'],'2026-11-23')
        self.assertTrue(service._to_edital(result,'2026-12-03T12:00:00-03:00').bloqueio_recuperacao_prazo)
        row={'fonte':'FAPDF','titulo':'Chamamento público de servidores','link':revised,
             'orgao':'FAPDF','fapdf_revisao_documental':1,'fapdf_retificacao_pendente':True,'fapdf_fora_escopo':True}
        with patch.object(DeadlineAuditService,'_fetch_text',return_value=(
                '1ª RETIFICAÇÃO\nOs servidores interessados poderão se inscrever no período de 22 de junho de 2026 a 31 de dezembro\nde 2026',
                revised,'')):
            result=service._enrich_item(row,'2026-12-03T12:00:00-03:00')
        self.assertEqual(result['data_expiracao'],'2026-12-31')
        self.assertTrue(service._to_edital(result,'2026-12-03T12:00:00-03:00').bloqueio_editorial_definitivo)



    def test_fapdf_tecnova_links_observados_20261204(self):
        from html import escape
        from src.sources.fapdf import FAPDFSource
        from src.models import SourceConfig
        cfg=SourceConfig(nome='FAPDF',sigla='FAPDF',uf='DF',
                         site_oficial='https://www.fap.df.gov.br',
                         pagina_editais='https://www.fap.df.gov.br/editais-fapdf-20261',tipo_coleta='html')
        src=FAPDFSource(cfg)
        title='CHAMADA PÚBLICA FAPDF Nº 12/2026 SELEÇÃO DE BOLSISTAS PARA ATUAÇÃO NO APOIO E DESENVOLVIMENTO DO TECNOVA III NO DISTRITO FEDERAL E CADASTRO RESERVA AÇÃO TRANSVERSAL - 1ª CHAMADA'
        original='/documents/d/fap/chamada-publica-fapdf-n-12-2026-selecao-de-bolsistas-para-atuacao-no-apoio-e-desenvolvimento-do-tecnova-iii-pdf'
        # Links e rótulos observados no relatório local de 04/12.
        links=[
            (title.replace('12/2026 ', '12/2026\u00a0').replace('RESERVA ', 'RESERVA\u00a0'),original),
            ('Extrato da Chamada Pública FAPDF Nº 12/2026','/documents/d/fap/sei-00193-00000830_2026-28-extrato-da-chamada-publica-12-2026-pdf'),
            ('Seleção de Bolsistas para atuação no Apoio e Desenvolvimento do Tecnova III','/documents/d/fap/visualizar_pdf-2-pdf'),
            ('Seleção de Bolsistas para atuação no Apoio e Desenvolvimento do Tecnova lll e Cadastro Reserva Ação Transversal - 1ª Chamada','/documents/d/fap/https_dodf-df-gov-br_dodf_jornal_visualizar_pdf_pasta_2026_07_julho_dodf_20138_2029_07_2026__arquivo_dodf_20138_2029_07_2026_20integra-1-pdf'),
            ('Seleção de Bolsistas para atuação no Apoio e Desenvolvimento do Tecnova lll e Cadastro Reserva Ação Transversal - 1ª Chamada (Resultado Final)','/documents/d/fap/visualizar_pdf-9-pdf'),
            ('Resultado Preliminar da Etapa ll: Entrevista Técnica Chamada Pública FAPDF Nº 12/2026','/documents/d/fap/visualizar_pdf-11-pdf'),
            ('Resultado final da Etapa II: Entrevista Técnica e Resultado Final – Chamada Pública FAPDF nº 12/2026 – Seleção de Bolsistas para Atuação no Apoio e Desenvolvimento do Tecnova III no Distrito Federal e Cadastro Reserva – Ação Transversal – 1ª Chamada','/documents/d/fap/visualizar_pdf-21-pdf')
        ]
        def markup(links):
            anchors=''.join(f'<a href="{escape(url)}">{escape(label)}</a>' for label,url in links)
            return f'<button class="panel-header"><span class="panel-title">{title}</span></button><div class="panel-body">{anchors}</div>'
        for ordered in [links,list(reversed(links))]:
            rows=src.parse(markup(ordered))
            self.assertEqual(len(rows),1)
            self.assertEqual(rows[0]['link'],cfg.site_oficial+original)
            self.assertTrue(rows[0]['bloqueio_recuperacao_prazo'])
            self.assertIsNone(rows[0]['data_expiracao'])
        self.assertEqual(src.parse(markup(links+[(title,'/documents/d/fap/outro-pdf')])),[])
        # O teste de seleção não comprova a extração do prazo real.
        # Nenhuma data é injetada no parser.


if __name__ == '__main__':
    unittest.main()
