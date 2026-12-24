from __future__ import annotations

import re
from typing import Any
from urllib.parse import unquote, urljoin, urlsplit

from bs4 import NavigableString, Tag

from src.services.state_review import card_digest
from src.sources.base_source import BaseSource, SourceParseError


class FACEPESource(BaseSource):
    EXCLUDE_HINTS = (
        'errata',
        'resultado',
        'retificação',
        'retificacao',
        'prorrogação',
        'prorrogacao',
        'enquadramento',
        'lista de espera',
        'homologadas',
        'fluxo contínuo',
        'fluxo continuo',
        'rodada 1',
    )

    def fetch(self) -> str:
        return self.request('GET', self.config.pagina_editais, allow_insecure=False).text

    def parse(self, raw_content: str) -> list[dict[str, Any]]:
        soup = self.soup(raw_content)
        items: list[dict[str, Any]] = []
        seen: set[str] = set()

        cards = soup.select('.card-edital-grupo')
        if cards:
            for card in cards:
                heading = card.select_one('h4.titulo-pai')
                anchor = card.select_one('a.btn-download-principal[href]')
                if not heading or not anchor:
                    self.diagnostics.append('Card FACEPE incompleto; verificar estrutura.')
                    continue
                link = urljoin(self.config.pagina_editais, anchor['href'])
                if urlsplit(link).hostname not in {'www.facepe.br', 'www2.facepe.br', 'facepe.br'} or link in seen:
                    continue
                title = heading.get_text(' ', strip=True)
                number = re.search(r'(\d{1,3}/\d{4})', title)
                rest = re.sub(r'^.*?Edital\s+Facepe\s*n[º°o]?\s*\d{1,3}/\d{4}\s*[-–—:]?\s*', '', title, flags=re.I)
                if number and rest != title:
                    title = f'Edital nº {number.group(1)} — {rest}'
                seen.add(link)
                items.append(dict(titulo=title, orgao=self.config.nome, fonte=self.config.sigla,
                                  uf=self.config.uf, categoria=self._infer_categoria(title), link=link,
                                  resumo=title, publico_alvo='Público-alvo não confirmado no edital oficial',
                                  data_abertura=None, data_expiracao=None, status="pendente_revalidacao", bloqueio_recuperacao_prazo=True,
                                  _state_listing_sha=card_digest(card, self.config.pagina_editais)))
            if not items:
                raise SourceParseError('FACEPE: nenhum card oficial reconhecido')
            self.diagnostics.append('Diretório: inscrições e retificações exigem validação documental por edital.')
            return items
        if not soup.select('h5 a[href]'):
            raise SourceParseError('FACEPE: estrutura do diretório não reconhecida')

        for heading in soup.select('h5 a[href]'):
            title = heading.get_text(' ', strip=True)
            # O link pode conter apenas o numero; o restante esta no h5.
            if re.fullmatch(r'\d{1,3}/\d{4}\s*[-–—]?\s*', title):
                title = heading.parent.get_text(' ', strip=True)
            href = (heading.get('href') or '').strip()
            if not title or not href:
                continue

            lower_title = title.lower()
            if any(hint in lower_title for hint in self.EXCLUDE_HINTS):
                continue

            full_href = urljoin(self.config.site_oficial, href)
            # Arquivos explicitamente identificados como resultado ou
            # declaracao-modelo nao sao novas chamadas, mesmo com titulo curto.
            filename = unquote(urlsplit(full_href).path.rsplit('/', 1)[-1]).lower()
            if (re.search(r'(?:^|[_\-\s])(?:resultado|enquadramento)(?:$|[._\-\s])', filename)
                    or re.match(r'anexo[_\-\s]+(?:ii|iii)[._\-\s]+declaracao', filename)):
                continue
            if full_href in seen:
                continue

            block_lines = self._collect_block_lines(heading.parent)
            publication = self._extract_publication_date(block_lines)

            seen.add(full_href)
            items.append(
                {
                    'titulo': title,
                    'orgao': self.config.nome,
                    'fonte': self.config.sigla,
                    'uf': self.config.uf,
                    'categoria': self._infer_categoria(title),
                    'link': full_href,
                    'resumo': title,
                    'publico_alvo': 'Público-alvo não confirmado no edital oficial',
                    'bloqueio_recuperacao_prazo': True,
                    'status': 'pendente_revalidacao',
                    'data_abertura': publication,
                    'data_expiracao': None,
                }
            )

        return items

    def _collect_block_lines(self, start_node: Tag) -> list[str]:
        lines: list[str] = []
        for sibling in start_node.next_siblings:
            if isinstance(sibling, NavigableString):
                text = str(sibling).strip()
                if text:
                    lines.append(text)
                continue

            if not isinstance(sibling, Tag):
                continue
            if sibling.name == 'h5':
                break

            text = sibling.get_text(' ', strip=True)
            if text:
                lines.append(text)
            if sibling.name == 'hr':
                break

        return lines

    def _extract_publication_date(self, block_lines: list[str]) -> str | None:
        joined = ' '.join(block_lines)
        match = re.search(r'Publica[cç][aã]o:\s*(\d{1,2} de [A-Za-zçãéíóúâêôà]+ de \d{4})', joined, flags=re.I)
        if match:
            return match.group(1)
        return None

    def _infer_categoria(self, title: str) -> str:
        lower_title = title.lower()
        if 'bolsa' in lower_title:
            return 'bolsa'
        if 'inova' in lower_title or 'startup' in lower_title or 'compet' in lower_title:
            return 'inovacao'
        if 'prêmio' in lower_title or 'premio' in lower_title:
            return 'premio'
        return 'pesquisa'

    def _infer_publico_alvo(self, title: str) -> str:
        lower_title = title.lower()
        if 'startup' in lower_title or 'inovam' in lower_title:
            return 'Startups, empreendedoras e inovadores'
        if 'bolsa' in lower_title or 'iniciação científica' in lower_title or 'iniciacao cientifica' in lower_title:
            return 'Estudantes, bolsistas e pesquisadores'
        return 'Pesquisadores, grupos de pesquisa e instituicoes de Pernambuco'
