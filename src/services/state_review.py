"""Documented state-source decisions; changed evidence always returns to HOLD."""
from __future__ import annotations

import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup

from src.config import DATA_DIR
from src.services.editorial_release import fetch_official, official

PATH = DATA_DIR / 'triagem_estadual_documentada.json'


def read_reviews():
    raw = json.loads(PATH.read_text(encoding='utf-8'))
    if raw.get('schema_version') != 1 or not isinstance(raw.get('registros'), list):
        raise ValueError('Registro de triagem estadual inválido')
    return raw['registros']


def card_digest(card, base):
    body = ' '.join(card.stripped_strings)
    links = [urljoin(base, a['href']) for a in card.select('a[href]')]
    return hashlib.sha256(json.dumps([body, links], ensure_ascii=False).encode()).hexdigest()


def folder_digest(soup, base):
    docs = [(a['data-file-title'], urljoin(base, a['href']))
            for a in soup.select('a.document-link[data-file-title][href]')]
    pages = [urljoin(base, a['href']) for a in soup.select('.pagination a[href]')]
    return hashlib.sha256(json.dumps([docs, pages], ensure_ascii=False).encode()).hexdigest() if docs else None


def evidence_digest(source, response, kind):
    if response is None or response.status_code != 200 or not official(source, response.url):
        return None
    if kind == 'pdf':
        return hashlib.sha256(response.content).hexdigest() if response.content.startswith(b'%PDF') else None
    if kind == 'noticia':
        soup = BeautifulSoup(response.content, 'html.parser')
        root = soup.select_one('article') or soup.select_one('main')
        if root:
            return card_digest(root, response.url)
    return None


def review_items(source, raw_items, rules, today, *, fetch=fetch_official):
    """Suppress only exact, still-proven closures; retain unresolved candidates."""
    today = date.fromisoformat(today)
    by_link = {i['link']: i for i in raw_items if i.get('link')}
    relevant = [r for r in rules if r['fonte'] == source]
    ready = [r for r in relevant if r['link'] in by_link and r.get('lista_sha256')
             and by_link[r['link']].get('_state_listing_sha') == r['lista_sha256']]
    jobs = sorted({e['url'] for r in ready for e in r['evidencias'] if official(source, e['url'])})
    with ThreadPoolExecutor(max_workers=6) as pool:
        results = dict(zip(jobs, pool.map(lambda url: fetch(source, url), jobs)))
    ready_links = {r['link'] for r in ready}
    decisions = []
    closed = set()
    for rule in relevant:
        deadline = rule.get('prazo')
        valid = (rule['link'] in ready_links and bool(rule['evidencias'])
                 and (not deadline or date.fromisoformat(deadline) < today)
                 and all(evidence_digest(source, results.get(e['url']), e['tipo']) == e['sha256']
                         for e in rule['evidencias']))
        if valid:
            closed.add(rule['link'])
        decisions.append(dict(fonte=source, link=rule['link'], aliases=rule.get('aliases', []),
                              estado='encerrado' if valid else 'pendente_revalidacao',
                              prazo=deadline if valid else None,
                              documento=rule['documento'] if valid else None,
                              motivo=rule['motivo'] if valid else 'Documento ou diretório estadual mudou, está inacessível ou não comprova encerramento; renovar revisão.'))
    return [i for i in raw_items if i.get('link') not in closed], decisions


def apply_state_decisions(catalog, decisions):
    by_link = {(d['fonte'], link): d for d in decisions for link in [d['link'], *d['aliases']]}
    for item in catalog:
        decision = by_link.get((item.get('fonte'), item.get('link')))
        if not decision:
            continue
        item.update(status=decision['estado'], data_expiracao=decision['prazo'],
                    prazo_fonte_documental=decision['documento'] or '',
                    bloqueio_recuperacao_prazo=True, pronto_para_postagem=False,
                    revisao_humana_obrigatoria=True,
                    motivo_bloqueio_postagem=decision['motivo'],
                    pendencias_editoriais=[decision['motivo']])
