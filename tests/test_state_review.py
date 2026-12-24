import unittest
from types import SimpleNamespace

from bs4 import BeautifulSoup

from src.models import SourceConfig
from src.services.state_review import review_items, apply_state_decisions, evidence_digest, folder_digest, read_reviews
from src.services.render_service import RenderService
from src.models import Edital
from src.sources.fapesq import FAPESQSource
from src.sources.base_source import SourceParseError


class StateReviewTest(unittest.TestCase):
    def setUp(self):
        self.link = 'https://www.fapern.rn.gov.br/documentos/edital/'
        self.pdf = 'https://www.fapern.rn.gov.br/documentos/resultado.pdf'
        self.alias = 'https://www.fapern.rn.gov.br/materia/edital/'
        self.html = '<a class="document-link" data-file-title="Resultado final" href="/documentos/resultado.pdf">Resultado</a>'
        self.sha = folder_digest(BeautifulSoup(self.html,'html.parser'), self.link)
        self.raw = dict(link=self.link, _state_listing_sha=self.sha, bloqueio_recuperacao_prazo=True)
        self.response = SimpleNamespace(status_code=200, url=self.pdf, content=b'%PDF-resultado')
        self.rule = dict(fonte='FAPERN',link=self.link,aliases=[self.alias],lista_sha256=self.sha,
                         prazo='2026-03-23',documento=self.pdf,motivo='Resultado final conferido',
                         evidencias=[dict(url=self.pdf,tipo='pdf',sha256=evidence_digest('FAPERN',self.response,'pdf'))])

    def evaluate(self, day='2026-12-24', response=True, raw=True):
        return review_items('FAPERN',[self.raw] if raw else [],[self.rule],day,fetch=lambda s,u:self.response if response else None)

    def test_confirmed_closure_preserves_publication_identity(self):
        items,decisions=self.evaluate()
        self.assertEqual(items,[])
        self.assertEqual(decisions[0]['estado'],'encerrado')
        item=dict(id='old',fonte='FAPERN',link=self.alias,data_expiracao='2028-10-31',instagram_feed_publicado=True,instagram_feed_media_id='old-media')
        apply_state_decisions([item],decisions)
        self.assertEqual(item['data_expiracao'],'2026-03-23')
        self.assertFalse(item['pronto_para_postagem'])
        self.assertEqual(item['instagram_feed_media_id'],'old-media')
        self.assertTrue(item['instagram_feed_publicado'])

    def test_changed_listing_pdf_missing_or_future_preserves_hold(self):
        for mode in ('listing','pdf','missing','future','absent'):
            with self.subTest(mode=mode):
                self.setUp()
                if mode=='listing': self.raw['_state_listing_sha']='changed'
                if mode=='pdf': self.response.content=b'%PDF-new'
                items,decisions=self.evaluate(day='2026-03-23' if mode=='future' else '2026-12-24',response=mode!='missing',raw=mode!='absent')
                self.assertEqual(decisions[0]['estado'],'pendente_revalidacao')
                if mode!='absent': self.assertEqual(items,[self.raw])
                item=dict(fonte='FAPERN',link=self.alias,data_expiracao='2026-03-23',status='encerrado',pronto_para_postagem=True)
                apply_state_decisions([item],decisions)
                self.assertIsNone(item['data_expiracao'])
                self.assertFalse(item['pronto_para_postagem'])

    def test_registry_evidence_unique_and_sources_official(self):
        from src.services.editorial_release import official
        rules=read_reviews()
        self.assertEqual(len({(r['fonte'],r['link']) for r in rules}),len(rules))
        for r in rules:
            self.assertTrue(official(r['fonte'],r['link']))
            self.assertTrue(r['evidencias'])
            self.assertTrue(all(official(r['fonte'],e['url']) and len(e['sha256'])==64 for e in r['evidencias']))

    def test_fapesq_listing_canonicalizes_and_holds(self):
        c=SourceConfig('FAPESQ','FAPESQ','PB','https://fapesq.rpp.br','https://fapesq.rpp.br/noticias/editais-com-prazo-de-submissao-de-propostas-aberto','html')
        s=FAPESQSource(c)
        html='<div id="content-core"><div property="rnews:articleBody"><a href="https://fapesq.rpp.br/../../editais/2026/x">Edital nº 33/2026</a><p>Até 11/01/2027</p><a href="/editais/2026/y"> </a><a href="https://other.org/editais/2026/z">Edital externo</a></div></div>'
        items=s.parse(html)
        self.assertEqual(len(items),1)
        self.assertEqual(items[0]['link'],'https://fapesq.rpp.br/editais/2026/x')
        self.assertTrue(items[0]['bloqueio_recuperacao_prazo'])
        self.assertIsNone(items[0]['data_expiracao'])
        self.assertIn('1 links sem título',s.diagnostics[0])
        with self.assertRaises(SourceParseError): s.parse('<html>portal</html>')

    def test_closed_caption_never_invites_application(self):
        item=Edital('old','Edital','FAPERN','FAPERN','RN','bolsa',self.link,'Inscrições abertas','Público',None,'2026-03-23','2026-12-24',status='encerrado',bloqueio_recuperacao_prazo=True)
        renderer=RenderService()
        self.assertIn('Inscrições encerradas',renderer.build_caption(item))
        self.assertNotIn('#EditalAberto',renderer.build_caption(item))
        self.assertEqual(renderer.build_card_fields(item)['card_deadline'],'INSCRIÇÕES ENCERRADAS')
