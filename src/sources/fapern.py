from __future__ import annotations

import json
import re
from typing import Any
from datetime import datetime
from zoneinfo import ZoneInfo
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import unquote, urljoin, urlsplit

import requests
from bs4 import BeautifulSoup

from src.services.state_review import folder_digest
from src.services.deadline_evidence import extract_registration_deadlines

from src.sources.base_source import BaseSource, SourceParseError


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
        # The news API is not an authoritative calls directory.
        year = datetime.now(ZoneInfo('America/Sao_Paulo')).year
        root = 'https://www.fapern.rn.gov.br/documentos/Editais/'
        folders = {}
        directory_access_failures = 0
        for edition in (year, year - 1):
            directory = f'{root}Editais%20{edition}/'
            try:
                response = self.request('GET', directory, allow_insecure=False)
                if urlsplit(response.url).hostname != 'www.fapern.rn.gov.br':
                    raise SourceParseError('FAPERN: redirecionamento fora do portal')
                soup = self.soup(response.text)
                pages = {urljoin(directory, a['href']) for a in soup.select('.pagination a[href]')}
                for page in sorted(pages - {directory}):
                    if urlsplit(page).hostname != 'www.fapern.rn.gov.br':
                        raise SourceParseError('FAPERN: paginação externa')
                    soup.append(self.soup(self.request('GET', page, allow_insecure=False).text))
                count = 0
                for a in soup.select('a[title][href]'):
                    url = urljoin(directory, a['href'])
                    title = a['title']
                    if url.startswith(directory) and url != directory and re.match(r'Edital\s+\d+', title, re.I):
                        folders[url] = title
                        count += 1
                if not count:
                    self.diagnostics.append(f'FAPERN: diretório {edition} sem pastas reconhecidas')
            except (requests.RequestException, SourceParseError) as exc:
                directory_access_failures += int(isinstance(exc, requests.RequestException))
                self.diagnostics.append(f'FAPERN: falha diretório {edition}: {exc}')
        if not folders:
            message = '; '.join(self.diagnostics) or 'FAPERN: nenhum diretório reconhecido'
            if directory_access_failures == 2:
                raise requests.RequestException(message)
            raise SourceParseError(message)

        def examine(pair):
            link, title = pair
            try:
                response = self.request('GET', link, allow_insecure=False)
                if urlsplit(response.url).hostname != 'www.fapern.rn.gov.br':
                    raise SourceParseError('redirecionamento fora do portal')
                soup = self.soup(response.text)
                docs = soup.select('a.document-link[data-file-title]')
                if not docs:
                    raise SourceParseError('nenhum documento associado')
                labels = [d['data-file-title'] for d in docs]
                # Names are a triage signal, not a documentary decision.
                final = next((label for label in labels if re.search(r'homolog|resultado final(?! preliminar)', label, re.I)), '')
                return dict(titulo=title, orgao=self.config.nome, fonte=self.config.sigla,
                            uf=self.config.uf, categoria=self._infer_categoria(title, ''),
                            link=link, resumo=title + (f' — documento de fase posterior: {final}' if final else ''),
                            publico_alvo='Público-alvo não confirmado no edital oficial',
                            data_abertura=None, data_expiracao=None, status="pendente_revalidacao", bloqueio_recuperacao_prazo=True,
                            _state_listing_sha=folder_digest(soup, response.url)), None
            except (requests.RequestException, SourceParseError) as exc:
                return None, (f'FAPERN: {link}: {exc}', isinstance(exc, requests.RequestException))
        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(examine, folders.items()))
        items = []
        folder_access_failures = 0
        for item, error in results:
            if error:
                message, access_failure = error
                folder_access_failures += int(access_failure)
                self.diagnostics.append(message)
            else:
                items.append(item)
        self.diagnostics.append(f'{len(items)}/{len(folders)} pastas oficiais: cronogramas e público exigem revisão documental.')
        if not items:
            if folder_access_failures == len(folders):
                raise requests.RequestException('; '.join(self.diagnostics))
            raise SourceParseError('; '.join(self.diagnostics))
        return items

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
            raise
        except requests.RequestException:
            raise

        payload = response.json()
        if not isinstance(payload, list):
            raise SourceParseError('FAPERN: resposta da API malformada')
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
        if not any(hint in combined for hint in self.INCLUDE_HINTS):
            return None

        official_link = self._extract_notice_link(content_html, link) or link
        opening_date = self._clean_text(entry.get('date')).split('T', 1)[0] or None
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
