from __future__ import annotations

import re
from typing import Any
from urllib.parse import urljoin, urlsplit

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

            lower_title = fold(title)
            if 'chamamento publico de servidores' in lower_title:
                continue
            if not any(token in lower_title for token in ('edital', 'chamada')):
                continue
            if any(token in lower_title for token in self.EXCLUDE_HINTS):
                continue

            collapse = button.find_next_sibling('div')
            if collapse is None:
                continue

            body = collapse.select_one('.panel-body') or collapse
            if body.select_one('button.panel-header'):
                continue  # O agrupador não é uma chamada individual.
            primary_link = self._extract_primary_link(body)
            if not primary_link or primary_link in seen:
                continue

            seen.add(primary_link)
            body_text = body.get_text('\n', strip=True)
            opening_date, expiration_date = self._extract_submission_period(body_text)
            retification, unresolved = self._latest_retification(body)
            if retification or unresolved:
                # O cronograma da listagem pode estar desatualizado.
                opening_date = expiration_date = None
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
                    'publico_alvo': self._infer_publico_alvo(title, summary),
                    'data_abertura': opening_date,
                    'data_expiracao': expiration_date,
                    'fapdf_documento_prazo': retification if not unresolved else None,
                    'fapdf_retificacao_pendente': bool(retification or unresolved),
                    'bloqueio_recuperacao_prazo': True,
                    'prazo_fonte_documental': self.config.pagina_editais if expiration_date else '',
                    'status': 'aberto',
                }
            )

        return items

    def _official_document(self, href: str) -> str | None:
        url = urljoin(self.config.pagina_editais, href)
        parts = urlsplit(url)
        if (parts.scheme != 'https' or parts.hostname not in {'www.fap.df.gov.br', 'fap.df.gov.br'}
                or parts.username or parts.password):
            return None
        if not parts.path.startswith('/documents/') and not parts.path.lower().endswith('.pdf'):
            return None
        return url

    def _extract_primary_link(self, body: BeautifulSoup) -> str | None:
        candidates = set()
        for anchor in body.select('a[href]'):
            label = fold(anchor.get_text(' ', strip=True))
            href = self._official_document(anchor.get('href', ''))
            if not href or not re.match(r'^(?:edital|chamada)\b', label):
                continue
            if re.search(r'\b(?:extrato|retificacao|republicacao|resultado|formulario|anexo|suplentes)\b', label):
                continue
            candidates.add(href)
        return next(iter(candidates)) if len(candidates) == 1 else None

    def _latest_retification(self, body: BeautifulSoup) -> tuple[str | None, bool]:
        versions: dict[int, set[str]] = {}
        unresolved = False
        for anchor in body.select('a[href]'):
            label = fold(anchor.get_text(' ', strip=True))
            if not re.search(r'\b(?:retificacao|republicacao)\b', label):
                continue
            if re.search(r'\b(?:resultado|habilitacao|suplentes|recurso)\b', label):
                continue
            # Extratos não são a íntegra do cronograma.
            if label.startswith('extrato'):
                continue
            url = self._official_document(anchor.get('href', ''))
            ordinal = re.search(r'(\d+)\s*[ªaºo]?\s*retificacao', label)
            if not url or not ordinal:
                unresolved = True
                continue
            versions.setdefault(int(ordinal.group(1)), set()).add(url)
        if not versions:
            return None, unresolved
        latest = versions[max(versions)]
        return (next(iter(latest)) if len(latest) == 1 else None,
                unresolved or len(latest) != 1)

    def _extract_submission_period(self, text: str) -> tuple[str | None, str | None]:
        # A listagem tem janelas sucessivas, meses de realização de eventos
        # e datas de resultados. Só considerar linhas do período de candidatura.
        header = re.compile(r'^\s*periodos?\s+de\s+(?:submiss(?:ao|oes)|inscric(?:ao|oes))\s*:?\s*')
        full = r'\d{1,2}/\d{1,2}/\d{4}|\d{1,2}\s+de\s+[a-z]+\s+de\s+\d{4}'
        interval = re.compile(rf'({full})\s+(?:a|ate)\s+({full})')
        short = re.compile(r'\b(\d{1,2})\s+(?:a|ate)\s+(\d{1,2}/\d{1,2}/\d{4})\b')
        windows = set()
        active = False
        for line in fold(text).splitlines():
            line = re.sub(r'\s+', ' ', line).strip().replace('\u200b', '').replace('\ufeff', '')
            if not line:
                continue
            m = header.match(line)
            if m:
                active = True
                line = line[m.end():]
            if re.match(r'^(?:resultados?|formularios?|extrato|retificacao|chamada de suplentes|edital)\b', line):
                active = False
            if not active:
                continue
            line = line.replace('º/', '/')
            match = interval.search(line)
            if match:
                start, end = map(parse_date_token, match.groups())
            else:
                match = short.search(line)
                if not match:
                    continue
                day, finish = match.groups()
                end = parse_date_token(finish)
                start = parse_date_token(day + '/' + finish.split('/', 1)[1])
            if start and end and start <= end:
                windows.add((start, end))
        if not windows:
            return None, None
        # Última janela anunciada, não a última data do documento.
        return max(windows, key=lambda w: (w[1], w[0]))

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
        return 'Público-alvo não confirmado no edital oficial'

    def _clean_text(self, value: Any) -> str:
        if value is None:
            return ''
        text = BeautifulSoup(str(value), 'html.parser').get_text(' ', strip=True)
        return ' '.join(text.replace('\xa0', ' ').split())
