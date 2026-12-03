from __future__ import annotations

import re
from typing import Any
from urllib.parse import urljoin, urlsplit, unquote

from bs4 import BeautifulSoup

from src.sources.base_source import BaseSource
from src.services.deadline_evidence import fold, parse_date_token


class FAPDFSource(BaseSource):
    EXCLUDE_HINTS = ('resultado', 'homologa', 'encerrad', 'revogad', 'cancelad')
    LINK_EXCLUDE_HINTS = ('retifica', 'extrato', 'contrapartidas', 'resultado', 'formulario', 'republicacao')

    def parse(self, raw_content: str) -> list[dict[str, Any]]:
        soup = self.soup(raw_content)
        items: list[dict[str, Any]] = []
        seen: set[str] = set()

        for button in soup.select('button.panel-header'):
            title_node = button.select_one('.panel-title')
            title = self._clean_text(title_node.get_text(' ', strip=True) if title_node else button.get_text(' ', strip=True))
            if not title:
                continue

            lower_title = title.lower()
            if not any(token in lower_title for token in ('edital', 'chamada')):
                continue
            if any(token in lower_title for token in self.EXCLUDE_HINTS):
                continue

            collapse = button.find_next_sibling('div')
            if collapse is None:
                continue

            body = collapse.select_one('.panel-body') or collapse
            primary_link = self._extract_primary_link(body)
            if not primary_link or primary_link in seen:
                continue

            seen.add(primary_link)
            for obsolete in body.select('s, del, strike'):
                obsolete.decompose()
            body_text = body.get_text('\n', strip=True)
            opening_date, expiration_date = self._extract_submission_period(body_text)
            amended = any(re.search(r'\b(?:retifica\w*|republica\w*|prorroga\w*|errata)\b', fold(a.get_text(' ', strip=True) + ' ' + unquote(a.get('href', '')))) for a in body.select('a[href]'))
            if amended:
                opening_date, expiration_date = None, None
            summary = self._build_summary(title, body)

            items.append(
                {
                    'titulo': title,
                    'orgao': self.config.nome,
                    'fonte': self.config.sigla,
                    'uf': self.config.uf,
                    'categoria': self._infer_categoria(title, summary),
                    'link': primary_link,
                    'resumo': summary,
                    'publico_alvo': 'Público-alvo não confirmado no documento oficial',
                    'data_abertura': opening_date,
                    'data_expiracao': expiration_date,
                    'fapdf_retificacao_pendente': amended,
                    'bloqueio_recuperacao_prazo': True,
                    'status': 'aberto',
                }
            )

        return items

    def _extract_primary_link(self, body: BeautifulSoup) -> str | None:
        candidates = {}
        for anchor in body.select('a[href]'):
            full_href = urljoin(self.config.site_oficial, anchor.get('href', ''))
            parts = urlsplit(full_href)
            if (parts.scheme != 'https' or parts.hostname not in
                    {'www.fap.df.gov.br', 'fap.df.gov.br'} or parts.username or parts.password):
                continue
            label = fold(anchor.get_text(' ', strip=True))
            path = fold(unquote(parts.path))
            signal = re.sub(r'[_/.-]+', ' ', label + ' ' + path)
            if re.search(r'\b(?:anexos?|retifica\w*|extrato|contrapartidas?|resultado\w*|formulario\w*|republica\w*|prorroga\w*|errata|manual|modelo|homologa\w*)\b', signal):
                continue
            if not re.search(r'\b(?:edital|chamada)\b', signal):
                continue
            if not (parts.path.lower().endswith('.pdf') or parts.path.startswith('/documents/d/fap/')):
                continue
            candidates[full_href] = 2 if re.search(r'\b(?:edital|chamada)\b', label) else 1
        best = max(candidates.values(), default=0)
        selected = [url for url, score in candidates.items() if score == best]
        return selected[0] if len(selected) == 1 else None

    def _extract_submission_period(self, text: str) -> tuple[str | None, str | None]:
        matches = set()
        for m in re.finditer(
            r'periodo\s+de\s+(?:submissao|inscricoes|inscricao)\s*:?\s*(\d{1,2}/\d{1,2}/\d{4})\s*(?:a|ate|-|–)\s*(\d{1,2}/\d{1,2}/\d{4})',
            fold(text)
        ):
            start, end = map(parse_date_token, m.groups())
            if start and end and start <= end:
                matches.add(m.groups())
        return next(iter(matches)) if len(matches) == 1 else (None, None)

    def _build_summary(self, title: str, body: BeautifulSoup) -> str:
        for paragraph in body.select('p'):
            text = self._clean_text(paragraph.get_text(' ', strip=True))
            lower = text.lower()
            if not text:
                continue
            if any(lower.startswith(prefix) for prefix in ('extrato', 'periodo de submissao', 'período de submissão', 'formularios', 'formulários', 'resultados')):
                continue
            if any(token in lower for token in ('retifica', 'contrapartidas de comunicacao')):
                continue
            if len(text) >= 70:
                return text

        return title

    def _infer_categoria(self, title: str, summary: str) -> str:
        combined = f'{title} {summary}'.lower()
        if any(token in combined for token in ('learning', 'startup', 'inovadora', 'inovacao')):
            return 'inovacao'
        if any(token in combined for token in ('premio', 'pesquisador destaque')):
            return 'divulgacao'
        if any(token in combined for token in ('mestrado', 'doutorado', 'pdpg', 'bolsa')):
            return 'bolsa'
        return 'pesquisa'

    def _infer_publico_alvo(self, title: str, summary: str) -> str:
        combined = f'{title} {summary}'.lower()
        if any(token in combined for token in ('startup', 'inovadora', 'learning', 'empresa')):
            return 'Pesquisadores, empresas, startups e instituicoes do Distrito Federal'
        if any(token in combined for token in ('mestrado', 'doutorado', 'pdpg', 'pos-graduacao')):
            return 'Programas de pos-graduacao, pesquisadores e instituicoes do Distrito Federal'
        if 'extensao' in combined:
            return 'Instituicoes de ensino superior, pesquisadores e projetos de extensao do Distrito Federal'
        return 'Pesquisadores, grupos de pesquisa e instituicoes cientificas do Distrito Federal'

    def _clean_text(self, value: Any) -> str:
        if value is None:
            return ''
        text = BeautifulSoup(str(value), 'html.parser').get_text(' ', strip=True)
        return ' '.join(text.replace('\xa0', ' ').split())
