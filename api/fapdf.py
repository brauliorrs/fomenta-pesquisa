"""Regional auxiliary collection. Read only; no Instagram or GitHub token."""
from __future__ import annotations
import json
import logging
import os
import hashlib
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from http.server import BaseHTTPRequestHandler
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from src.models import SourceConfig
from src.sources.fapdf import FAPDFSource
from src.services.scraper_service import ScraperService
from src.services.normalize_service import NormalizeService
from src.services.render_service import RenderService
from src.services.opportunity_guard import is_listing_page

REGION = 'gru1'
SOURCE = SourceConfig(nome='Fundacao de Apoio a Pesquisa do Distrito Federal',
    sigla='FAPDF',uf='DF',site_oficial='https://www.fap.df.gov.br',
    pagina_editais='https://www.fap.df.gov.br/editais-fapdf-20261',tipo_coleta='html')
HOSTS = {'www.fap.df.gov.br','fap.df.gov.br'}
MAX_ROWS = 40

def official(url):
    try:
        p=urlsplit(url)
        return (p.scheme=='https' and p.hostname in HOSTS and not p.username
                and not p.password and p.port in (None,443))
    except (TypeError,ValueError):
        return False

def collect():
    now=datetime.now(ZoneInfo('America/Sao_Paulo')).isoformat()
    region=os.environ.get('VERCEL_REGION','unknown')
    result={'schema_version':1,'source':'FAPDF','region':region,'collected_at':now,
            'extractor_commit':'c1f521e041d544dbd4f62a9464eb0dca601f5b81',
            'publication_authorized':False,'complete':False,'records':[],'errors':[]}
    if region!=REGION:
        result['errors'].append('unexpected_region')
        return result
    source=FAPDFSource(SOURCE,timeout=12)
    try:
        response=source.request('GET',SOURCE.pagina_editais,timeout=(5,12),
                                allow_insecure=False,allow_redirects=False)
        if response.status_code!=200 or not official(response.url):
            raise ValueError('unexpected_portal_response')
        result['portal_http']=response.status_code
        result['portal_sha256']=hashlib.sha256(response.content).hexdigest()
        rows=source.parse(response.text)
        result['discovered']=len(rows)
        if not rows or len(rows)>MAX_ROWS:
            result['errors'].append('unexpected_row_count')
            return result
    except Exception as exc:
        result['errors'].append(type(exc).__name__)
        return result
    def read(row):
        if not official(row.get('link')) or is_listing_page(row.get('titulo'),row.get('link')):
            return None,{'title':row.get('titulo'),'error':'invalid_document'}
        try:
            service=ScraperService(logging.getLogger('regional-fapdf'),NormalizeService(),RenderService())
            row=service._enrich_item(row,now)
            edital=service._to_edital(row,now)
            if not official(edital.link):
                return None,{'title':edital.titulo,'error':'invalid_final_document'}
            # Return only opportunity data and evidence. Never editorial authorization/history.
            record={k:getattr(edital,k) for k in ('id','titulo','orgao','fonte','uf','categoria','link',
                'resumo','publico_alvo','data_abertura','data_expiracao','data_ultima_coleta',
                'prazo_fonte_documental')}
            record.update(documento_lido=bool(row.get('fapdf_documento_lido')),
                revisao=row.get('fapdf_revisao_documental'),
                retificacao_pendente=bool(row.get('fapdf_retificacao_pendente')),
                fora_escopo=bool(row.get('fapdf_fora_escopo')),
                bloqueio_recuperacao_prazo=True,pronto_para_postagem=False)
            if not record['documento_lido'] or not record['data_expiracao']:
                return record,{'title':edital.titulo,'error':row.get('fapdf_erro_documental') or 'deadline_unresolved'}
            return record,None
        except Exception as exc:
            return None,{'title':row.get('titulo'),'error':type(exc).__name__}
    with ThreadPoolExecutor(max_workers=2) as pool:
        for record,error in pool.map(read,rows):
            if record is not None:
                result['records'].append(record)
            if error:
                result['errors'].append(error)
    result['complete']=len(result['records'])==len(rows) and not result['errors']
    return result

class handler(BaseHTTPRequestHandler):
    def do_GET(self):
        data=collect()
        payload=json.dumps(data,ensure_ascii=False).encode('utf-8')
        self.send_response(200 if data.get('portal_http')==200 else 502)
        self.send_header('Content-Type','application/json; charset=utf-8')
        self.send_header('Cache-Control','no-store')
        self.end_headers()
        self.wfile.write(payload)
