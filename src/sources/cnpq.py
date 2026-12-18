from __future__ import annotations

import re
from typing import Any
from urllib.parse import parse_qs, urljoin, urlsplit, urlunsplit

from src.services.deadline_evidence import fold
from src.sources.base_source import BaseSource, SourceParseError


class CNPQSource(BaseSource):
    """Busca oficial de chamadas abertas, inclusive todas as paginas."""
    MAX_PAGES = 100
    CALL_PATH = re.compile(r'^/cnpq/pt-br/chamadas/todas-as-chamadas/chamadas-\d{4}/chamada-no-[^/]+/[^/]+/?$', re.I)

    def parse(self, raw_content: str) -> list[dict[str, Any]]:
        soup = self.soup(raw_content)
        items = []
        seen = set()
        for anchor in soup.select('h2.tileHeadline a[href], h3.tileHeadline a[href]'):
            title = anchor.get_text(' ', strip=True)
            url = urlsplit(urljoin(self.config.pagina_editais, anchor['href']))
            if not fold(title).startswith(('chamada', 'edital')) or not self.CALL_PATH.fullmatch(url.path) or url.scheme != 'https' or url.hostname != 'www.gov.br':
                continue
            link = urlunsplit((url.scheme, url.netloc, url.path.rstrip('/'), '', ''))
            if link in seen:
                continue
            seen.add(link)
            items.append({
                'titulo': title, 'orgao': self.config.nome, 'fonte': self.config.sigla,
                'uf': self.config.uf,
                'categoria': 'bolsa' if 'bolsa' in fold(title) else 'pesquisa',
                'link': link, 'resumo': title, 'publico_alvo': '',
                'data_abertura': None, 'data_expiracao': None,
            })
        if not items:
            body = soup.select_one('#content-core') or soup.select_one('main') or soup
            if not any(x in fold(body.get_text(' ', strip=True)) for x in
                       ('nenhum resultado encontrado', 'nenhuma chamada encontrada', 'nenhuma chamada aberta')):
                raise SourceParseError('CNPQ: resultados sem estrutura reconhecivel')
        return items

    def collect(self) -> list[dict[str, Any]]:
        self.diagnostics = []
        pending = [self.config.pagina_editais]
        visited = set()
        items = {}
        while pending:
            if len(visited) >= self.MAX_PAGES:
                raise SourceParseError('CNPQ: limite de paginacao atingido; cobertura incompleta')
            url = pending.pop(0)
            if url in visited:
                continue
            visited.add(url)
            html = self.request('GET', url, allow_insecure=False).text
            page_items = self.parse(html)
            if page_items and all(item['link'] in items for item in page_items):
                self.diagnostics.append(f'Paginacao CNPQ repetiu chamadas: {url}')
            for item in page_items:
                items[item['link']] = item
            for anchor in self.soup(html).select('a[href]'):
                candidate = urljoin(url, anchor['href'])
                parts = urlsplit(candidate)
                if (not parts.fragment and parts.scheme == 'https' and parts.hostname == 'www.gov.br'
                        and parts.path.rstrip('/') == urlsplit(self.config.pagina_editais).path.rstrip('/')
                        and any(v != '0' for k in ('b_start:int', 'b_start') for v in parse_qs(parts.query).get(k, []))
                        and candidate not in visited and candidate not in pending):
                    pending.append(candidate)
        return list(items.values())
