"""Explicit editorial decisions, bound to the current official documents.

No automatic release from an inferred deadline. Recheck at collection and again
before publication. Any inaccessible/changed document returns the item to HOLD.
"""
from __future__ import annotations
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from urllib.parse import urlsplit, urljoin
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup

from src.config import DATA_DIR
from src.services.capes_review import fingerprint as capes_fingerprint
from src.services.normalize_service import NormalizeService
from src.services.opportunity_guard import _parse, opportunity_gate

PATH = DATA_DIR / 'liberacoes_editoriais_vigentes.json'
ZONE = ZoneInfo('America/Sao_Paulo')
FACEPE_DIRECTORY = 'https://www2.facepe.br/editais/todos/?c=aberto'


def read_releases():
    if not PATH.exists():
        raise ValueError('Registro obrigatório de liberações editoriais ausente')
    payload = json.loads(PATH.read_text(encoding='utf-8'))
    if payload.get('schema_version') != 1 or not isinstance(payload.get('registros'), dict):
        raise ValueError('Registro de liberação editorial inválido')
    return payload['registros']


def official(source, url):
    p = urlsplit(url)
    if p.scheme != 'https' or p.username or p.password or p.port not in (None, 443):
        return False
    if source in {'CNPQ', 'CAPES'}:
        return p.hostname == 'www.gov.br' and p.path.startswith('/' + source.lower() + '/pt-br/')
    if source == 'FACEPE':
        return p.hostname in {'www.facepe.br', 'www2.facepe.br', 'facepe.br'}
    if source == 'FAPESQ':
        return p.hostname == 'fapesq.rpp.br' and (p.path.startswith('/editais/') or p.path == '/noticias/editais-com-prazo-de-submissao-de-propostas-aberto')
    if source == 'FAPERN':
        return p.hostname in {'www.fapern.rn.gov.br', 'fapern.rn.gov.br'}
    return False


def fingerprint(source, response, anchor=None):
    if response is None or response.status_code != 200 or not official(source, response.url):
        return None
    if response.content.startswith(b'%PDF'):
        return hashlib.sha256(response.content).hexdigest() if not anchor else None
    if source == 'CAPES' and not anchor:
        return capes_fingerprint(response)
    soup = BeautifulSoup(response.content, 'html.parser')
    if source in {'CAPES', 'CNPQ'} and anchor:
        from src.sources.capes import CAPESSource
        from src.sources.cnpq import CNPQSource
        from src.models import SourceConfig
        config = SourceConfig(source, source, 'BR', 'https://www.gov.br/' + source.lower() + '/pt-br', response.url, 'html')
        parser = CAPESSource if source == 'CAPES' else CNPQSource
        try:
            matches = [i for i in parser(config).parse(response.text) if i['link'] == anchor]
        except ValueError:
            return None
        if len(matches) != 1:
            return None
        return hashlib.sha256(json.dumps([matches[0]['titulo'], anchor], ensure_ascii=False).encode()).hexdigest()
    if source == 'FACEPE' and anchor:
        cards = [c for c in soup.select('.card-edital-grupo')
                 if any(urljoin(response.url, a['href']) == anchor
                        for a in c.select('a.btn-download-principal[href]'))]
        if len(cards) != 1:
            return None
        root = cards[0]
    else:
        root = soup.select_one('#page-document') or soup.select_one('#content-core')
    if root is None:
        return None
    body = ' '.join(root.stripped_strings)
    links = [urljoin(response.url, a['href']) for a in root.select('a[href]')]
    return hashlib.sha256(json.dumps([body, links], ensure_ascii=False).encode()).hexdigest()


def fetch_official(source, url):
    if not official(source, url):
        return None
    for attempt in range(2):
        try:
            response = requests.get(url, timeout=(8, 20), headers={'User-Agent': 'Mozilla/5.0 editais-pesquisa'})
            response.raise_for_status()
            return response if official(source, response.url) else None
        except requests.HTTPError as exc:
            if exc.response is not None and exc.response.status_code not in {429, 500, 502, 503, 504}:
                return None
        except (requests.RequestException, ValueError):
            pass
    return None


def apply_releases(catalog, rules, now: datetime, *, fetch=None, recheck_only=False):
    """Return per-ID outcomes; never bypass the independent opportunity gate."""
    now = now.replace(tzinfo=ZONE) if now.tzinfo is None else now.astimezone(ZONE)
    jobs = set()
    for item in catalog:
        rule = rules.get(item.get('id'))
        if rule and rule.get('fonte') == item.get('fonte') and rule.get('link') == item.get('link'):
            for evidence in rule.get('evidencias', []):
                jobs.add((rule['fonte'], evidence['url']))
    jobs = sorted(jobs)
    if fetch is None:
        from src.services.regional_editorial import collect_evidence
        results = collect_evidence(jobs, fetch_official)
    else:
        with ThreadPoolExecutor(max_workers=6) as pool:
            results = dict(zip(jobs, pool.map(lambda job: fetch(*job), jobs)))
    outcomes = {}
    for item in catalog:
        key = item.get('id')
        rule = rules.get(key)
        # Protect identity drift: a changed title/ID with the audited link
        # cannot inherit a previously approved record.
        if rule is None:
            if any(r.get('fonte') == item.get('fonte') and r.get('link') == item.get('link')
                   for r in rules.values()):
                item.update(bloqueio_recuperacao_prazo=True, pronto_para_postagem=False,
                            revisao_humana_obrigatoria=True)
            continue
        was_ready = item.get('pronto_para_postagem')
        item.update(bloqueio_recuperacao_prazo=True, pronto_para_postagem=False,
                    revisao_humana_obrigatoria=True)
        reason = 'Identidade ou documento oficial alterado; nova revisão editorial necessária.'
        source = rule.get('fonte')
        evidence = rule.get('evidencias', [])
        start = _parse(rule.get('inicio'), ZONE)
        end = _parse(rule.get('prazo'), ZONE)
        observed = _parse(rule.get('abertura_confirmada_em'), ZONE)
        opening_confirmed = ((start and start[0] <= now) or (not rule.get('inicio') and observed and observed[0] <= now and source == 'CAPES' and any(e.get('ancora') == rule.get('link') for e in evidence)))
        valid = (rule.get('decisao') == 'APROVADO' and source == item.get('fonte')
                 and rule.get('link') == item.get('link') and official(source, rule['link'])
                 and rule.get('fase') and rule.get('publico_alvo') and rule.get('resumo')
                 and opening_confirmed and end and end[0] > now
                 and (end[1] or end[0].date() > now.date()) and len(evidence) >= 2
                 and all(official(source, e['url']) and fingerprint(source, results.get((source, e['url'])), e.get('ancora')) == e['sha256']
                         for e in evidence))
        if valid:
            proposed = dict(item, data_abertura=rule['inicio'], data_expiracao=rule['prazo'],
                            publico_alvo=rule['publico_alvo'], resumo=rule['resumo'],
                            prazo_fase_recuperada=rule['fase'], prazo_fonte_documental=rule['documento'],
                            bloqueio_recuperacao_prazo=False, status='atualizado')
            allowed, reason, _ = opportunity_gate(proposed, now=now)
            # At publication time the data/caption must already be synchronized;
            # never mutate a ready card into a different unrendered opportunity.
            if allowed and (not recheck_only or (was_ready and all(item.get(k) == proposed.get(k)
                            for k in ('data_abertura', 'data_expiracao', 'publico_alvo', 'resumo')))):
                item.update(proposed, pronto_para_postagem=True, revisao_humana_obrigatoria=False,
                            motivo_bloqueio_postagem='', pendencias_editoriais=[])
                item['hash_conteudo'] = NormalizeService().content_hash(item)
                outcomes[key] = 'aprovado'
                continue
            reason = reason or 'Dados da publicação não sincronizados com a revisão.'
        item.update(motivo_bloqueio_postagem=reason, pendencias_editoriais=[reason])
        outcomes[key] = 'hold'
    return outcomes
