"""Receive data from the protected Brazilian collector; never grant publication."""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

import requests

from src.models import Edital
from src.services.deadline_evidence import fold
from src.services.normalize_service import NormalizeService
from src.services.opportunity_guard import opportunity_gate

# Pin the reviewed deployment until the production release is approved.
ENDPOINT = 'https://fomenta-rede-h4vb7qa25-brauliorrs-projects.vercel.app/api/fapdf'
EXTRACTOR_COMMIT = 'c1f521e041d544dbd4f62a9464eb0dca601f5b81'
HOSTS = {'www.fap.df.gov.br', 'fap.df.gov.br'}
MAX_BYTES = 2_000_000
MAX_ROWS = 40


def official_document(url):
    try:
        p = urlsplit(url)
        return (p.scheme == 'https' and p.hostname in HOSTS
                and not p.username and not p.password and p.port in (None, 443)
                and (p.path.startswith('/documents/d/fap/') or p.path.lower().endswith('.pdf')))
    except (TypeError, ValueError):
        return False


def checked_text(row, key, limit, required=False):
    value = row.get(key, '')
    if not isinstance(value, str) or len(value) > limit or (required and not value.strip()):
        raise ValueError('invalid_field_' + key)
    return value


def checked_day(value, required=False):
    if value is None and not required:
        return None
    if not isinstance(value, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', value):
        raise ValueError('invalid_date')
    datetime.strptime(value, '%Y-%m-%d')
    return value


def validate_batch(payload, now=None):
    now = now or datetime.now(timezone.utc)
    if not isinstance(payload, dict) or payload.get('schema_version') != 1:
        raise ValueError('invalid_schema')
    if (payload.get('source') != 'FAPDF' or payload.get('region') != 'gru1'
            or payload.get('extractor_commit') != EXTRACTOR_COMMIT
            or payload.get('publication_authorized') is not False
            or payload.get('portal_http') != 200
            or not re.fullmatch(r'[0-9a-f]{64}', str(payload.get('portal_sha256','')))):
        raise ValueError('untrusted_batch_metadata')
    collected = datetime.fromisoformat(payload['collected_at'])
    if collected.tzinfo is None or not (now-timedelta(hours=6) <= collected <= now+timedelta(minutes=2)):
        raise ValueError('stale_or_future_batch')
    rows = payload.get('records')
    discovered = payload.get('discovered')
    if not isinstance(rows,list) or not rows or len(rows)>MAX_ROWS or type(discovered) is not int or not len(rows)<=discovered<=MAX_ROWS:
        raise ValueError('invalid_record_count')
    if not isinstance(payload.get('errors'),list) or type(payload.get('complete')) is not bool:
        raise ValueError('missing_collection_diagnostics')
    if payload['complete'] and (payload['errors'] or len(rows)!=discovered):
        raise ValueError('inconsistent_complete_batch')
    normalize = NormalizeService()
    accepted, rejected, seen = [], [], set()
    for index,row in enumerate(rows):
        try:
            if not isinstance(row,dict):
                raise ValueError('invalid_row')
            if (row.get('fonte')!='FAPDF' or row.get('uf')!='DF'
                or row.get('documento_lido') is not True
                or row.get('bloqueio_recuperacao_prazo') is not True
                or row.get('pronto_para_postagem') is not False):
                raise ValueError('missing_evidence_or_hold')
            link=checked_text(row,'link',1600,True)
            evidence=checked_text(row,'prazo_fonte_documental',1600,True)
            if not official_document(link) or evidence!=link:
                raise ValueError('invalid_document_provenance')
            if row.get('data_ultima_coleta') != payload['collected_at']:
                raise ValueError('inconsistent_timestamp')
            title=checked_text(row,'titulo',1000,True)
            org=checked_text(row,'orgao',250,True)
            if fold(org)!='fundacao de apoio a pesquisa do distrito federal':
                raise ValueError('invalid_organization')
            start=checked_day(row.get('data_abertura'))
            end=checked_day(row.get('data_expiracao'),True)
            if start and start>end:
                raise ValueError('invalid_period')
            record_id=normalize.build_edital_id(org,title,link)
            if row.get('id')!=record_id or record_id in seen:
                raise ValueError('duplicate_or_inconsistent_id')
            revision=row.get('revisao')
            if type(revision) is not int or revision<0:
                raise ValueError('invalid_revision')
            if row.get('retificacao_pendente') and not revision:
                raise ValueError('unresolved_amendment')
            out_of_scope=bool(re.search(r'\bchamamento publico de servidores\b',fold(title)))
            edital=Edital(id=record_id,titulo=title,orgao=org,fonte='FAPDF',uf='DF',
                categoria=checked_text(row,'categoria',100,True),link=link,
                resumo=checked_text(row,'resumo',10000),
                publico_alvo='Público-alvo não confirmado no documento oficial',
                data_abertura=start,data_expiracao=end,data_ultima_coleta=payload['collected_at'],
                prazo_fonte_documental=evidence,bloqueio_recuperacao_prazo=True,
                revisao_humana_obrigatoria=True,bloqueio_editorial_definitivo=out_of_scope,
                pronto_para_postagem=False)
            if opportunity_gate(edital.to_dict(),now=now)[0]:
                raise ValueError('unexpected_editorial_gate')
            seen.add(record_id)
            accepted.append(edital)
        except (KeyError,TypeError,ValueError) as exc:
            rejected.append({'index':index,'reason':str(exc)[:120]})
    return accepted,rejected


def fetch_batch(secret=None):
    secret=secret or os.environ.get('FOMENTA_BR_VERCEL_BYPASS')
    if not secret:
        raise RuntimeError('FOMENTA_BR_VERCEL_BYPASS not configured')
    # Fixed reviewed URL; never follow redirects or forward the credential.
    with requests.get(ENDPOINT,headers={'x-vercel-protection-bypass':secret,
                        'Accept':'application/json'},timeout=(10,125),
                        allow_redirects=False,stream=True) as response:
        if response.status_code!=200:
            raise RuntimeError('regional HTTP '+str(response.status_code))
        if 'application/json' not in response.headers.get('content-type','').lower():
            raise ValueError('unexpected_content_type')
        body=bytearray()
        for chunk in response.iter_content(65536):
            body.extend(chunk)
            if len(body)>MAX_BYTES:
                raise ValueError('response_too_large')
    payload=json.loads(body)
    accepted,rejected=validate_batch(payload)
    return payload,accepted,rejected
