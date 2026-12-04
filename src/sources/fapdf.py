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
            primary_link = self._extract_primary_link(body, title)
            if not primary_link or primary_link in seen:
                continue

            seen.add(primary_link)
            for obsolete in body.select('s, del, strike'):
                obsolete.decompose()
            body_text = body.get_text('\n', strip=True)
            opening_date, expiration_date = self._extract_submission_period(body_text)
            amended, revised_link, revision = self._amendment(body)
            if revised_link:
                primary_link = revised_link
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
                    'fapdf_revisao_documental': revision,
                    'fapdf_prazo_portal': bool(expiration_date),
                    'fapdf_fora_escopo': bool(re.search(r'\bchamamento publico de servidores\b', fold(title))),
                    'bloqueio_recuperacao_prazo': True,
                    'status': 'aberto',
                }
            )

        return items

    def _extract_primary_link(self, body: BeautifulSoup, title: str = '') -> str | None:
        candidates = {}
        panel_title = ' '.join(fold(title).split())
        number_pattern = r'\b(?:edital|chamada)(?:\s+publica)?(?:\s+fapdf)?\s*(?:n[º°o.]?\s*)?(\d{1,3})\s*[/_-]\s*(20\d{2})\b'
        panel_number = re.search(number_pattern, panel_title)
        for anchor in body.select('a[href]'):
            full_href = urljoin(self.config.site_oficial, anchor.get('href', ''))
            parts = urlsplit(full_href)
            if (parts.scheme != 'https' or parts.hostname not in
                    {'www.fap.df.gov.br', 'fap.df.gov.br'} or parts.username or parts.password):
                continue
            label = fold(anchor.get_text(' ', strip=True))
            path = fold(unquote(parts.path))
            signal = re.sub(r'[_/.-]+', ' ', label + ' ' + path)
            if re.search(r'\b(?:anexos?|retifica\w*|extrato|contrapartidas?|resultado\w*|formulario\w*|republica\w*|prorroga\w*|errata|manual|modelo|homologa\w*|suplentes?|comissao|acordo|termo)\b', signal):
                continue
            if not re.search(r'\b(?:edital|chamada)\b', signal):
                continue
            if not (parts.path.lower().endswith('.pdf') or parts.path.startswith('/documents/d/fap/')):
                continue
            # A indicação "1ª chamada" também ocorre em listas posteriores.
            # Preferir título integral e identificação formal número/ano
            # antes do sinal genérico "chamada".
            normalized_label = ' '.join(label.split())
            document_number = re.search(number_pattern, normalized_label)
            score = 2 if re.search(r'\b(?:edital|chamada)\b', label) else 1
            if panel_number and document_number:
                if (int(panel_number[1]), panel_number[2]) != (int(document_number[1]), document_number[2]):
                    continue
                score += 4
            if panel_title and normalized_label == panel_title:
                score += 8
            candidates[full_href] = max(candidates.get(full_href, 0), score)
        best = max(candidates.values(), default=0)
        selected = [url for url, score in candidates.items() if score == best]
        return selected[0] if len(selected) == 1 else None

    def _amendment(self, body: BeautifulSoup) -> tuple[bool, str | None, int]:
        revisions = {}
        pending = False
        for a in body.select('a[href]'):
            label = fold(a.get_text(' ', strip=True))
            signal = re.sub(r'[_/.-]+', ' ', label + ' ' + fold(unquote(a.get('href', ''))))
            if not re.search(r'\b(?:retifica\w*|republica\w*|prorroga\w*|errata)\b', signal):
                continue
            # Retificação de resultado não altera a fase de inscrição.
            if re.search(r'\b(?:resultado\w*|homologa\w*|recursal|recursos?)\b', signal):
                continue
            if re.search(r'\bextrato\b', signal):
                continue
            pending = True
            m = re.search(r'(\d+)\s*[ªºa°]?\s*retificacao', label)
            url = urljoin(self.config.site_oficial, a.get('href', ''))
            parts = urlsplit(url)
            if (m and re.search(r'\b(?:edital|chamada)\b', label)
                    and parts.scheme == 'https' and parts.hostname in {'www.fap.df.gov.br','fap.df.gov.br'}
                    and not parts.username and not parts.password
                    and (parts.path.startswith('/documents/d/fap/') or parts.path.endswith('.pdf'))):
                revisions.setdefault(int(m.group(1)), set()).add(url)
            else:
                # Uma alteração sem número não pode ser ordenada com segurança.
                return True, None, 0
        if revisions:
            last = max(revisions)
            if len(revisions[last]) == 1:
                return True, next(iter(revisions[last])), last
        return pending, None, 0

    def _extract_submission_period(self, text: str) -> tuple[str | None, str | None]:
        # Isolar o bloco de submissões, antes de resultados e formulários.
        normalized = fold(text)
        section = re.search(r'\bperiodos?\s+de\s+(?:submissoes|submissao|inscricoes|inscricao)\s*:?', normalized)
        if not section:
            return None, None
        tail = normalized[section.end():]
        tail = re.split(r'\b(?:resultados?|formularios?|chamada de suplentes|contratacao|homologacao)\s*:?', tail, maxsplit=1)[0]
        ranges = set()
        for m in re.finditer(
            r'(?<!\d)(\d{1,2})[º°]?(?:/(\d{1,2})/(\d{4}))?\s*(?:a|ate|–)\s*(\d{1,2})/(\d{1,2})/(\d{4})',
            tail
        ):
            d1, m1, y1, d2, m2, y2 = m.groups()
            start = parse_date_token(f'{d1}/{m1 or m2}/{y1 or y2}')
            end = parse_date_token(f'{d2}/{m2}/{y2}')
            if start and end and start <= end:
                ranges.add((start,end))
        if not ranges:
            return None, None
        # Um registro anual representa a última janela de submissão;
        # não confundir mês de realização do evento com inscrição.
        last = max(ranges, key=lambda pair: pair[1])
        if sum(pair[1] == last[1] for pair in ranges) != 1:
            return None, None
        return tuple('/'.join(reversed(day.split('-'))) for day in last)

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
