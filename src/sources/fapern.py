from __future__ import annotations

import json
import logging
import re
from datetime import date
from typing import Any
from urllib.parse import parse_qs, unquote, urljoin, urlsplit

import requests
from bs4 import BeautifulSoup

from src.services.deadline_evidence import extract_registration_deadlines, fold
from src.services.deadline_audit_service import DeadlineAuditService
from src.services.source_triage import is_clear_non_application_news

from src.sources.base_source import BaseSource


class FAPERNSource(BaseSource):
    API_URL = 'https://www.fapern.rn.gov.br/wp-json/wp/v2/materia'
    USER_AGENT = {'User-Agent': 'editais-bot/1.0'}
    PER_PAGE = 20
    MAX_PAGES = 4
    INCLUDE_HINTS = ('edital', 'chamada', 'inscri', 'submiss', 'selec', 'bolsa')
    TITLE_EXCLUDE_HINTS = ('seminario', 'evento', 'reuniao', 'parceria', 'palestra', 'resultado', 'homologa')
    MONTHS = {
        'janeiro': 1,
        'fevereiro': 2,
        'marco': 3,
        'março': 3,
        'abril': 4,
        'maio': 5,
        'junho': 6,
        'julho': 7,
        'agosto': 8,
        'setembro': 9,
        'outubro': 10,
        'novembro': 11,
        'dezembro': 12,
    }

    def collect(self) -> list[dict[str, Any]]:
        # Priorizar o diretório oficial, não o feed de matérias.
        try:
            folders = self._fetch_notice_folders(date.today().year)
        except (requests.RequestException, ValueError) as exc:
            logging.getLogger(__name__).warning('Diretorio FAPERN indisponivel: %s', exc)
            folders = []
        if folders:
            items = []
            # Limite de trabalho por ciclo: não paralisar as demais fontes.
            for title, url in folders[:24]:
                try:
                    row = self._read_notice_folder(title, url)
                except (requests.RequestException, ValueError) as exc:
                    logging.getLogger(__name__).warning('Pasta FAPERN indisponivel %s: %s', url, exc)
                    continue
                if row:
                    items.append(row)
            return items
        return self._collect_news()

    def _collect_news(self) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        seen: set[str] = set()
        empty_pages = 0

        for page in range(1, self.MAX_PAGES + 1):
            payload = self._fetch_page(page)
            if payload is None:
                break
            if not payload:
                empty_pages += 1
                if page > 1:
                    break
                continue

            page_relevant = 0
            for entry in payload:
                item = self._build_item(entry)
                if not item or item['link'] in seen:
                    continue
                seen.add(item['link'])
                items.append(item)
                page_relevant += 1

            if page_relevant == 0:
                empty_pages += 1
                if empty_pages >= 2:
                    break
            else:
                empty_pages = 0

        return items

    @staticmethod
    def _official_url(href: str, base: str) -> str | None:
        url = urljoin(base, href)
        parts = urlsplit(url)
        if (parts.scheme != 'https' or parts.hostname not in
                {'www.fapern.rn.gov.br', 'fapern.rn.gov.br'}
                or parts.username or parts.password):
            return None
        return url

    def _notice_folders(self, markup: str, base: str, year: int) -> list[tuple[str, str]]:
        folders = {}
        root = f'/documentos/Editais/Editais {year}/'
        for anchor in self.soup(markup).select('a[href]'):
            url = self._official_url(anchor.get('href', ''), base)
            if not url:
                continue
            path = unquote(urlsplit(url).path)
            if not path.startswith(root):
                continue
            name = path[len(root):].strip('/')
            if '/' in name or not re.match(rf'^Edital\s+\d{{1,3}}[-/]{year}\b', name, re.I):
                continue
            if 'convocacao' in fold(name):
                continue
            folders[url] = name
        return [(title, url) for url, title in folders.items()]

    def _fetch_notice_folders(self, year: int) -> list[tuple[str, str]]:
        url = f'https://www.fapern.rn.gov.br/documentos/Editais/Editais%20{year}/'
        response = self.request('GET', url, timeout=(5, 12), allow_insecure=False)
        return self._notice_folders(response.text, response.url, year)

    def _folder_documents(self, markup: str, folder_url: str) -> tuple[str | None, bool]:
        opening = set()
        has_amendment = False
        for anchor in self.soup(markup).select('a[href]'):
            url = self._official_url(anchor.get('href', ''), folder_url)
            if not url:
                continue
            parts = urlsplit(url)
            # Nextcloud publica o PDF na query filePath, não no path HTTP.
            if parts.path.rstrip('/') != '/wp-json/nextcloud/v1/download':
                continue
            file_path = parse_qs(parts.query).get('filePath', [''])[0]
            file_path = unquote(file_path)
            if not file_path.lower().endswith('.pdf'):
                continue
            folder = unquote(urlsplit(folder_url).path).rstrip('/').split('/')[-1]
            if fold(folder) != fold(file_path.rsplit('/', 2)[-2] if '/' in file_path else ''):
                continue
            name = fold(file_path.rsplit('/', 1)[-1] + ' ' + anchor.get_text(' ', strip=True))
            if re.search(r'errata|retific|prorrog|adendo|novo\s+cronograma', name):
                has_amendment = True
            elif re.search(r'\bedital\s+de\s+abertura\b', name):
                opening.add(url)
        return (next(iter(opening)) if len(opening) == 1 else None, has_amendment)

    @staticmethod
    def _restricted_document(raw: str) -> bool:
        lead = fold(re.sub(r'\s+', ' ', raw[:6500]))
        return bool(re.search(
            r'edital\s+de\s+convocacao.{0,100}prorrogacao|'
            r'pesquisadores[\s-]+bolsistas\s+que\s+ainda\s+estao\s+em\s+vigencia|'
            r'exclusiv[ao](?:mente)?\s+(?:aos|para os)\s+bolsistas\s+(?:atuais|em vigencia)',
            lead
        ))

    def _read_notice_folder(self, title: str, folder_url: str) -> dict[str, Any] | None:
        response = self.request('GET', folder_url, timeout=(5, 12), allow_insecure=False)
        document, has_amendment = self._folder_documents(response.text, folder_url)
        if not document:
            logging.getLogger(__name__).info('FAPERN sem PDF de abertura inequivoco: %s', title)
            return None
        raw, retrieved, error = DeadlineAuditService(logging.getLogger(__name__))._fetch_text(document, follow_pdf=False)
        if error or not raw:
            logging.getLogger(__name__).warning('FAPERN documento nao recuperado: %s (%s)', document, error)
            return None
        # Prorrogação de bolsas em execução não é chamada aberta a novos candidatos.
        if self._restricted_document(raw):
            logging.getLogger(__name__).info('FAPERN chamada restrita excluida: %s', title)
            return None
        # Não inferir que a abertura original prevalece sobre uma retificação.
        dates = {e['data'] for e in extract_registration_deadlines(raw)}
        expiration = next(iter(dates)) if len(dates) == 1 and not has_amendment else None
        return {'titulo': title, 'orgao': self.config.nome, 'fonte': self.config.sigla,
                'uf': self.config.uf, 'categoria': self._infer_categoria(title, ''),
                'link': retrieved, 'resumo': title,
                'publico_alvo': 'Público-alvo não confirmado no edital oficial',
                'data_abertura': None, 'data_expiracao': expiration,
                'fapern_documento_lido': True,
                'bloqueio_recuperacao_prazo': True,
                'prazo_fonte_documental': retrieved if expiration else '',
                'status': 'aberto'}

    def fetch(self) -> str:
        payload = self._fetch_page(1) or []
        return json.dumps(payload, ensure_ascii=False)

    def parse(self, raw_content: str) -> list[dict[str, Any]]:
        payload = json.loads(raw_content)
        if not isinstance(payload, list):
            return []

        items: list[dict[str, Any]] = []
        seen: set[str] = set()
        for entry in payload:
            item = self._build_item(entry)
            if not item or item['link'] in seen:
                continue
            seen.add(item['link'])
            items.append(item)
        return items

    def _fetch_page(self, page: int) -> list[dict[str, Any]] | None:
        try:
            response = self.request(
                'GET',
                self.API_URL,
                params={'categories': 4, 'per_page': self.PER_PAGE, 'page': page},
                headers=self.USER_AGENT,
            )
        except requests.HTTPError as exc:
            status_code = exc.response.status_code if exc.response is not None else None
            if page > 1 and status_code == 400:
                return None
            return []
        except requests.RequestException:
            return []

        payload = response.json()
        if not isinstance(payload, list):
            return []
        return [entry for entry in payload if isinstance(entry, dict)]

    def _build_item(self, entry: dict[str, Any]) -> dict[str, Any] | None:
        title = self._html_to_text(entry.get('title', {}).get('rendered'))
        link = self._clean_text(entry.get('link'))
        if not title or not link:
            return None

        lower_title = title.lower()
        if any(hint in lower_title for hint in self.TITLE_EXCLUDE_HINTS):
            return None

        acf = entry.get('acf') if isinstance(entry.get('acf'), dict) else {}
        summary = self._clean_text(acf.get('resumo'))
        content_html = self._clean_text(acf.get('materia'))
        content_text = self._html_to_text(content_html)
        combined = f'{title} {summary} {content_text}'.lower()
        if is_clear_non_application_news({'titulo': title}):
            return None
        # O corpo da notícia pode mencionar bolsas de seleções antigas.
        # Exigir indicação de abertura/inscrição no próprio título.
        if not re.search(r'\b(?:abre|abertas?|aberto|lanca|prorroga|seguem abertas|inscricoes|submissao|processo seletivo)\b', fold(title)):
            return None
        if not any(hint in combined for hint in self.INCLUDE_HINTS):
            return None

        official_link = self._extract_notice_link(content_html, link) or link
        opening_date = None  # data da notícia não comprova abertura das inscrições
        expiration_date = self._extract_deadline(summary, content_text, opening_date)
        final_summary = summary or self._first_sentence(content_text) or f'{title}.'

        return {
            'titulo': title,
            'orgao': self.config.nome,
            'fonte': self.config.sigla,
            'uf': self.config.uf,
            'categoria': self._infer_categoria(title, final_summary),
            'link': official_link,
            'resumo': final_summary,
            'publico_alvo': self._infer_publico_alvo(title, final_summary),
            'data_abertura': opening_date,
            'data_expiracao': expiration_date,
            'status': 'aberto',
        }

    def _extract_notice_link(self, html_content: str, page_url: str = 'https://www.fapern.rn.gov.br/') -> str | None:
        if not html_content:
            return None

        soup = BeautifulSoup(html_content, 'html.parser')
        best_href: str | None = None
        best_score = -1

        for anchor in soup.select('a[href]'):
            href = self._clean_text(anchor.get('href'))
            label = self._clean_text(anchor.get_text(' ', strip=True)).lower()
            if not href:
                continue

            href = urljoin(page_url, href)
            parsed = urlsplit(href)
            if parsed.scheme not in ('http', 'https') or parsed.hostname not in (
                'www.fapern.rn.gov.br', 'fapern.rn.gov.br',
            ) or parsed.username or parsed.password:
                continue
            document_path = unquote(unquote(parsed.path + '?' + parsed.query)).lower()
            # Nao substituir a noticia por um PDF qualquer, menu ou link
            # externo. Na duvida, preservar a pagina institucional.
            if not any(token in label or token in document_path
                       for token in ('edital', 'chamada')):
                continue
            score = 1
            if '.pdf' in document_path:
                score += 3
            if any(token in label for token in ('edital', 'chamada')):
                score += 4

            if score > best_score:
                best_score = score
                best_href = href

        return best_href

    def _extract_deadline(self, summary: str, content: str, opening_date: str | None) -> str | None:
        # A última data da notícia pode ser resultado, contratação ou bolsa.
        matches = extract_registration_deadlines(summary + '\n' + content)
        dates = {entry['data'] for entry in matches}
        return next(iter(dates)) if len(dates) == 1 else None

    def _format_date(self, day: str, month_name: str, year: str | int | None) -> str | None:
        if year is None:
            return None
        month = self.MONTHS.get(month_name.lower())
        if month is None:
            return None
        return f'{int(day):02d}/{month:02d}/{int(year):04d}'

    def _infer_categoria(self, title: str, summary: str) -> str:
        combined = f'{title} {summary}'.lower()
        if any(token in combined for token in ('bolsa', 'doutor', 'pos-graduacao')):
            return 'bolsa'
        if any(token in combined for token in ('inovacao', 'tecnologia', 'propin')):
            return 'inovacao'
        return 'pesquisa'

    def _infer_publico_alvo(self, title: str, summary: str) -> str:
        # A notícia pode mencionar edital sem descrever seus requisitos.
        # Nunca apresentar um público genérico como elegibilidade oficial.
        return 'Público-alvo não confirmado no edital oficial'

    def _first_sentence(self, text: str) -> str:
        parts = [part.strip() for part in text.replace('\n', ' ').split('. ') if part.strip()]
        if not parts:
            return ''
        sentence = parts[0]
        if not sentence.endswith('.'):
            sentence += '.'
        return sentence

    def _html_to_text(self, value: Any) -> str:
        if value is None:
            return ''
        return self._clean_text(BeautifulSoup(str(value), 'html.parser').get_text(' ', strip=True))

    def _clean_text(self, value: Any) -> str:
        if value is None:
            return ''
        return ' '.join(str(value).replace('\xa0', ' ').split())
