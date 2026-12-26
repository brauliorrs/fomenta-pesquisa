from datetime import datetime
from types import SimpleNamespace
import unittest
from zoneinfo import ZoneInfo
from src.services.editorial_release import apply_releases, fingerprint
from src.sources.facepe import FACEPESource
from src.models import SourceConfig, Edital
from src.services.dedup_service import DedupService
from src.sources.base_source import SourceParseError

class EditorialReleaseTest(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026,12,24,10,tzinfo=ZoneInfo('America/Sao_Paulo'))
        self.link = 'https://www.gov.br/cnpq/pt-br/chamadas/edital'
        self.pdf = self.link + '/edital.pdf'
        self.responses = {self.link: SimpleNamespace(url=self.link,status_code=200,content=b'<div id="content-core">Edital oficial</div>'),
                          self.pdf: SimpleNamespace(url=self.pdf,status_code=200,content=b'%PDF-document')}
        self.row = dict(id='x',fonte='CNPQ',link=self.link,titulo='Chamada CNPq para pesquisa',status='novo',bloqueio_recuperacao_prazo=True)
        self.rule = {'x':dict(fonte='CNPQ',link=self.link,decisao='APROVADO',inicio='2026-12-01',
                         prazo='2027-01-15T23:59:00-03:00',fase='Submissão',publico_alvo='Doutores com vínculo formal em ICT',
                         resumo='Apoio a projetos de pesquisa apresentados por coordenadores.',documento=self.pdf,
                         evidencias=[dict(url=u,sha256=fingerprint('CNPQ',r)) for u,r in self.responses.items()])}
    def fetch(self,source,url):
        return self.responses.get(url)
    def test_release_and_recheck(self):
        self.assertEqual(apply_releases([self.row],self.rule,self.now,fetch=self.fetch)['x'],'aprovado')
        self.assertTrue(self.row['pronto_para_postagem'])
        self.assertEqual(apply_releases([self.row],self.rule,self.now,fetch=self.fetch,recheck_only=True)['x'],'aprovado')
        self.responses[self.pdf].content=b'%PDF-retificado'
        self.assertEqual(apply_releases([self.row],self.rule,self.now,fetch=self.fetch,recheck_only=True)['x'],'hold')
        self.assertFalse(self.row['pronto_para_postagem'])
    def test_inaccessible_and_final_day_unknown_hour(self):
        self.responses.pop(self.pdf)
        self.assertEqual(apply_releases([self.row],self.rule,self.now,fetch=self.fetch)['x'],'hold')
        self.rule['x']['prazo']='2026-12-24'
        self.assertFalse(self.row['pronto_para_postagem'])
    def test_changed_id_matching_audited_link_is_held(self):
        self.row.update(id='new',pronto_para_postagem=True,bloqueio_recuperacao_prazo=False)
        apply_releases([self.row],self.rule,self.now,fetch=self.fetch)
        self.assertFalse(self.row['pronto_para_postagem'])
    def test_facepe_grouped_layout_does_not_auto_approve(self):
        c=SourceConfig('FACEPE','FACEPE','PE','https://www.facepe.br','https://www2.facepe.br/editais/todos/?c=aberto','html')
        html='<div class="card-edital-grupo"><h4 class="titulo-pai">36/2026 - Edital Facepe nº36/2026 – Ciência</h4><a class="btn-download-principal" href="https://www2.facepe.br/edital.pdf">Baixar</a><a class="link-sub" href="/retificacao.pdf">Errata</a></div>'
        items=FACEPESource(c).parse(html)
        self.assertEqual(len(items),1)
        self.assertTrue(items[0]['bloqueio_recuperacao_prazo'])
        self.assertIsNone(items[0]['data_expiracao'])
        with self.assertRaises(SourceParseError): FACEPESource(c).parse('<html>erro</html>')
    def test_fapern_directory_failed_access_is_not_empty_success(self):
        from src.sources.fapern import FAPERNSource
        from unittest.mock import patch
        import requests
        config=SourceConfig('FAPERN','FAPERN','RN','https://www.fapern.rn.gov.br','https://www.fapern.rn.gov.br/documentos/Editais/','html')
        source=FAPERNSource(config)
        def request(method,url,**kwargs):
            if 'Edital%20' in url.split('/Editais%20')[-1]:
                return SimpleNamespace(url=url,text='<a class="document-link" data-file-title="Termo de Homologação.pdf" href="/resultado.pdf">Resultado</a>')
            year=url.rstrip('/').rsplit('%20',1)[-1]
            return SimpleNamespace(url=url,text=f'<a href="{url}Edital%2001-{year}/" title="Edital 01-{year}">Chamada</a>')
        with patch.object(source,'request',side_effect=requests.ConnectionError('falha')):
            with self.assertRaises(requests.RequestException): source.collect()
        with patch.object(source,'request',side_effect=lambda method,url,**kw: SimpleNamespace(url=url,text='<html>sem pastas</html>')):
            with self.assertRaises(SourceParseError): source.collect()
        def folder_offline(method,url,**kwargs):
            if 'Edital%20' in url.split('/Editais%20')[-1]:
                raise requests.Timeout('pasta inacessível')
            return request(method,url,**kwargs)
        with patch.object(source,'request',side_effect=folder_offline):
            with self.assertRaises(requests.RequestException): source.collect()
        with patch.object(source,'request',side_effect=request):
            rows=source.collect()
            self.assertTrue(rows)
            self.assertTrue(all(r['bloqueio_recuperacao_prazo'] and r['data_expiracao'] is None for r in rows))
    def test_facepe_mirror_does_not_duplicate_published(self):
        row=Edital('old','Edital 35/2026','FACEPE','FACEPE','PE','bolsa','https://www.facepe.br/p.pdf','Resumo','Público',None,None,'2026-12-24',instagram_feed_publicado=True)
        new=Edital('new','Edital 35/2026','FACEPE','FACEPE','PE','bolsa','https://www2.facepe.br/p.pdf','Resumo','Público',None,None,'2026-12-24')
        svc=DedupService()
        merged,_=svc.merge(svc.index_existing([row.to_dict()]),[new])
        self.assertEqual([x.id for x in merged],['old'])
