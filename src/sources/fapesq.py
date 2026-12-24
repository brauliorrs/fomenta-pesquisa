from __future__ import annotations

import re
from typing import Any
from urllib.parse import urljoin, urlsplit, urlunsplit
from posixpath import normpath

from bs4 import BeautifulSoup

from src.services.opportunity_guard import is_listing_page
from src.services.deadline_evidence import extract_registration_deadlines
from src.sources.base_source import BaseSource, SourceParseError


class FAPESQSource(BaseSource):
    INCLUDE_HINTS = ('edital', 'chamada', 'submiss', 'inscri', 'propostas', 'aberto')
    EXCLUDE_HINTS = ('resultado', 'retifica', 'retificação', 'errata', 'homologa', 'encerrad', 'lista final')

    def fetch(self) -> str:
        response = self.request('GET', self.config.pagina_editais, allow_insecure=False)
        if urlsplit(response.url).hostname != 'fapesq.rpp.br' or urlsplit(response.url).path != urlsplit(self.config.pagina_editais).path:
            raise SourceParseError('FAPESQ: redirecionamento fora da listagem de inscrições')
        return response.text

    def parse(self, raw_content: str) -> list[dict[str, Any]]:
        soup = self.soup(raw_content)
        items: list[dict[str, Any]] = []
        seen: set[str] = set()

        root = soup.select_one('#content-core [property="rnews:articleBody"]')
        if root is not None:
            unlabeled = 0
            for anchor in root.select('a[href]'):
                parsed = urlsplit(urljoin(self.config.pagina_editais, anchor['href']))
                if parsed.scheme != 'https' or parsed.hostname != 'fapesq.rpp.br' or parsed.username or parsed.password or parsed.port not in (None, 443):
                    continue
                link = urlunsplit((parsed.scheme, parsed.netloc, normpath(parsed.path), parsed.query, ''))
                if not urlsplit(link).path.startswith('/editais/') or link in seen:
                    continue
                seen.add(link)
                title = self._clean_text(anchor.get_text(' ', strip=True))
                if not title:
                    unlabeled += 1
                    continue
                if not any(hint in title.lower() for hint in ('edital', 'chamada')):
                    continue
                # The summary listing includes past and future stages.
                # Only the operative document may authorize publication.
                items.append(dict(titulo=title, orgao=self.config.nome, fonte=self.config.sigla,
                                  uf=self.config.uf, categoria=self._infer_categoria(title, title),
                                  link=link, resumo=title,
                                  publico_alvo='Público-alvo não confirmado no edital oficial',
                                  data_abertura=None, data_expiracao=None, status='pendente_revalidacao',
                                  bloqueio_recuperacao_prazo=True))
            if not items:
                raise SourceParseError('FAPESQ: nenhuma chamada identificada na seção oficial')
            self.diagnostics.append(f'FAPESQ: {len(items)} chamadas com título; {unlabeled} links sem título exigem conferência no diretório; cronogramas exigem revisão documental.')
            return items
        if 'editais-com-prazo-de-submissao-de-propostas-aberto' in self.config.pagina_editais:
            raise SourceParseError('FAPESQ: estrutura oficial de inscrições não reconhecida')
        containers = soup.select('article, .entry-content, main')
        for container in containers:
            for anchor in container.select('a[href]'):
                title = self._clean_text(anchor.get_text(' ', strip=True))
                href = self._clean_text(anchor.get('href'))
                context = self._clean_text(anchor.parent.get_text(' ', strip=True)) if anchor.parent else title
                if not title or not href:
                    continue

                full_href = urljoin(self.config.site_oficial, href)
                if is_listing_page(title, full_href):
                    continue

                combined = f'{title} {context}'.lower()
                if any(hint in combined for hint in self.EXCLUDE_HINTS):
                    continue
                if not any(hint in combined for hint in self.INCLUDE_HINTS):
                    continue

                dedupe_key = f'{title}|{full_href}'
                if dedupe_key in seen:
                    continue

                seen.add(dedupe_key)
                expiration = self._extract_deadline(context)
                items.append(
                    {
                        'titulo': title,
                        'orgao': self.config.nome,
                        'fonte': self.config.sigla,
                        'uf': self.config.uf,
                        'categoria': self._infer_categoria(title, context),
                        'link': full_href,
                        'resumo': context if len(context) >= 40 else title,
                        'publico_alvo': self._infer_publico_alvo(title, context),
                        'data_abertura': None,
                        'data_expiracao': expiration,
                        'status': 'aberto',
                    }
                )

        return items

    def _extract_deadline(self, text: str) -> str | None:
        # A primeira data da página pode ser publicação ou resultado.
        dates = {entry['data'] for entry in extract_registration_deadlines(text)}
        return next(iter(dates)) if len(dates) == 1 else None

    def _infer_categoria(self, title: str, summary: str) -> str:
        combined = f'{title} {summary}'.lower()
        if 'bolsa' in combined:
            return 'bolsa'
        if any(token in combined for token in (
            'inov', 'empresa', 'startup', 'game dev', 'jogos digitais',
            'desenvolvimento de jogos',
        )):
            return 'inovacao'
        # A notícia não identifica, por si só, o tipo de financiamento.
        return 'geral'

    def _infer_publico_alvo(self, title: str, summary: str) -> str:
        # Não deduzir elegibilidade de palavras-chave da notícia.
        # O gate requer revisão do edital integral antes de publicar.
        return 'Público-alvo não confirmado no edital oficial'

    def _clean_text(self, value: Any) -> str:
        if value is None:
            return ''
        return ' '.join(str(value).replace('\xa0', ' ').split())
