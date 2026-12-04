from datetime import datetime, timezone, timedelta
from copy import deepcopy
import unittest

from src.services.normalize_service import NormalizeService
from src.services.regional_collection_service import validate_batch, EXTRACTOR_COMMIT
from src.services.opportunity_guard import opportunity_gate

class RegionalTests(unittest.TestCase):
    def setUp(self):
        self.now=datetime(2026,12,4,20,30,tzinfo=timezone.utc)
        self.link='https://www.fap.df.gov.br/documents/d/fap/edital-teste-pdf'
        org='Fundacao de Apoio a Pesquisa do Distrito Federal'
        title='EDITAL 02/2026 — FAPDF PARTICIPA'
        row=dict(titulo=title,orgao=org,fonte='FAPDF',uf='DF',categoria='pesquisa',
            link=self.link,prazo_fonte_documental=self.link,resumo='Chamada de pesquisa',
            data_abertura='2026-09-14',data_expiracao='2026-09-18',
            data_ultima_coleta=self.now.isoformat(),documento_lido=True,
            revisao=0,retificacao_pendente=False,bloqueio_recuperacao_prazo=True,
            pronto_para_postagem=False,id=NormalizeService().build_edital_id(org,title,self.link))
        self.payload=dict(schema_version=1,source='FAPDF',region='gru1',
            extractor_commit=EXTRACTOR_COMMIT,publication_authorized=False,
            portal_http=200,portal_sha256='a'*64,collected_at=self.now.isoformat(),
            records=[row],discovered=1,complete=True,errors=[])
    def test_accept_with_local_hold(self):
        rows,rejected=validate_batch(self.payload,self.now)
        self.assertEqual(len(rows),1)
        self.assertEqual(rejected,[])
        self.assertFalse(opportunity_gate(rows[0].to_dict(),now=self.now)[0])
    def test_reject_wrong_region_stale_and_publish(self):
        for field,value in [('region','iad1'),('publication_authorized',True),
                            ('collected_at',(self.now-timedelta(days=1)).isoformat()),
                            ('extractor_commit','unknown')]:
            payload=deepcopy(self.payload);payload[field]=value
            with self.assertRaises(ValueError):
                validate_batch(payload,self.now)
    def test_reject_unsafe_or_incomplete_row(self):
        for field,value in [('link','https://example.org/doc.pdf'),('data_expiracao','2026-02-31'),
                            ('documento_lido',False),('pronto_para_postagem',True),
                            ('retificacao_pendente',True),('prazo_fonte_documental','https://example.org/evil.pdf')]:
            payload=deepcopy(self.payload);payload['records'][0][field]=value
            accepted,rejected=validate_batch(payload,self.now)
            self.assertFalse(accepted)
            self.assertEqual(len(rejected),1)
    def test_duplicate_stays_out(self):
        payload=deepcopy(self.payload)
        payload['records'].append(deepcopy(payload['records'][0]))
        payload['discovered']=2
        accepted,rejected=validate_batch(payload,self.now)
        self.assertEqual(len(accepted),1)
        self.assertEqual(len(rejected),1)
    def test_partial_batch_does_not_become_complete(self):
        payload=deepcopy(self.payload);payload['complete']=False
        payload['errors']=[{'error':'unresolved'}]
        payload['discovered']=2
        accepted,rejected=validate_batch(payload,self.now)
        self.assertEqual(len(accepted),1)
        self.assertFalse(payload['complete'])
