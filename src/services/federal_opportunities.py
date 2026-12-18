"""Prazos dos portais federais, sem inferir vigencia por listagem."""
from __future__ import annotations

import re
import json
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup

from src.config import DATA_DIR
from src.services.deadline_evidence import (
    DATE_TOKEN, NEGATIVE_PHASE, OPENING_PHASE, REGISTRATION, extract_registration_deadlines,
    fold, parse_date_token,
)

BRASILIA = ZoneInfo('America/Sao_Paulo')
RANGE = re.compile(r'\binscric(?:ao|oes)\s*:\s*(\d{1,2}/\d{1,2}/\d{4})\s*(?:a|ate)\s*(\d{1,2}/\d{1,2}/\d{4})')
EXCLUDED = re.compile(r'\b(?:cadastramento|duvidas|questionamentos|impugnacao|documentacao adicional|segunda fase|2a fase|2ª fase)\b')
HOUR = re.compile(r'\b(?:as|ate)\s+(\d{1,2})(?:h(?:\s*(\d{2}))?|:(\d{2}))\b')


def _deadline_with_hour(day: str, line: str) -> str:
    # Nao supor horario ou fuso: usar horario somente quando Brasilia e explicita.
    normalized = fold(line)
    times = list(HOUR.finditer(normalized))
    if len(times) == 1 and 'brasilia' in normalized:
        hour, minute1, minute2 = times[0].groups()
        try:
            return datetime.fromisoformat(day).replace(
                hour=int(hour), minute=int(minute1 or minute2 or '0'), tzinfo=BRASILIA
            ).isoformat()
        except ValueError:
            pass
    return day


def enrich_federal(item: dict[str, Any], soup: BeautifulSoup | None, pdf_text: str) -> dict[str, Any]:
    # A data de publicacao/modificacao, o resultado e o deadline de
    # cadastramento da instituicao nao sao encerramento de propostas.
    if soup is not None:
        body = soup.select_one('#page-document') or soup.select_one('#content-core') or soup.select_one('main')
        if body is None:
            return item
        for obsolete in body.select('del,s,strike'):
            obsolete.decompose()
        rows = [r.get_text(' ', strip=True) for r in body.select('tr')]
        paragraphs = [p.get_text(' ', strip=True) for p in body.select('p') if not p.find_parent(['tr', 'li'])]
        list_items = [li.get_text(' ', strip=True) for li in body.select('li')
                      if not li.find_parent('tr') and not li.find('li')]
        lines = rows + paragraphs + list_items
        if any(re.search(r'\b(?:ficam encerrados os ciclos mensais de inscricao|inscricoes encerradas)\b', fold(p))
               for p in paragraphs):
            item['status'] = 'encerrado'
            return item
        summary = next((p for p in paragraphs if len(p) >= 100 and
                        not re.match(r'^(?:publicado|atualizado|inscric|compartilhe)', fold(p))), '')
        if summary:
            item['resumo'] = summary[:900]
        for p in paragraphs:
            if re.match(r'^publico[- ]alvo\s*:', fold(p)):
                audience = p.split(':', 1)[1].strip()
                if audience:
                    item['publico_alvo'] = audience[:500]
                    break
    else:
        lines = pdf_text.splitlines()

    ranges = set()
    candidates: dict[str, set[str]] = {}
    invalid_range = False
    for line in lines:
        line = re.sub(r"\s+", " ", line).strip()
        normalized = fold(line)
        matches = RANGE.findall(normalized)
        if matches:
            for start_token, end_token in matches:
                start, end = parse_date_token(start_token), parse_date_token(end_token)
                if not start or not end or start > end:
                    invalid_range = True
                    continue
                ranges.add((start, end))
                candidates.setdefault(end, set()).add(_deadline_with_hour(end, line))
            continue
        if not REGISTRATION.search(normalized) or NEGATIVE_PHASE.search(normalized) or OPENING_PHASE.search(normalized):
            continue
        if EXCLUDED.search(normalized):
            continue
        for evidence in extract_registration_deadlines(line):
            day = evidence['data']
            candidates.setdefault(day, set()).add(_deadline_with_hour(day, line))
    if invalid_range or len(candidates) != 1 or len(ranges) > 1:
        # Data conflitante, ausente ou inconsistente = nenhuma data inferida.
        return item
    day, values = next(iter(candidates.items()))
    exact = {v for v in values if 'T' in v}
    if len(exact) > 1:
        return item
    item['data_expiracao'] = next(iter(exact)) if exact else day
    if ranges:
        item['data_abertura'] = next(iter(ranges))[0]
    # Evidencia manual especifica, vinculada ao mesmo URL e prazo confirmado.
    # Uma retificacao que mude o prazo impede reutilizar o texto automaticamente.
    path = DATA_DIR / 'evidencias_federais.json'
    if item.get('link') and path.exists():
        evidence = json.loads(path.read_text(encoding='utf-8')).get(item['link'], {})
        if evidence.get('data_expiracao') == item['data_expiracao']:
            for key in ('resumo', 'publico_alvo'):
                if evidence.get(key):
                    item[key] = evidence[key]
    return item
