from __future__ import annotations

from typing import Any
from urllib.parse import urljoin, urlsplit, urlunsplit

from src.services.deadline_evidence import fold
from src.sources.base_source import BaseSource, SourceParseError


class CAPESSource(BaseSource):
    """Diretorio oficial: somente links da secao Editais Abertos."""

    def fetch(self) -> str:
        return self.request('GET', self.config.pagina_editais, allow_insecure=False).text

    def parse(self, raw_content: str) -> list[dict[str, Any]]:
        soup = self.soup(raw_content)
        heading = next((tag for tag in soup.find_all(['h1', 'h2', 'h3', 'h4'])
                        if fold(tag.get_text(' ', strip=True)) == 'editais abertos'), None)
        if heading is None:
            raise SourceParseError('CAPES: secao Editais Abertos ausente')
        items = []
        seen = set()
        for node in heading.next_siblings:
            if getattr(node, 'name', None) in {'h1', 'h2', 'h3', 'h4'}:
                break
            if not getattr(node, 'select', None):
                continue
            for anchor in node.select('a[href]'):
                title = anchor.get_text(' ', strip=True)
                link = urlsplit(urljoin(self.config.pagina_editais, anchor['href']))
                if (not title or link.scheme != 'https' or link.hostname != 'www.gov.br'
                        or not link.path.startswith('/capes/pt-br/')):
                    continue
                # Retificacoes avulsas nao sao novas oportunidades; seguir a
                # pagina do programa e verificar o cronograma/documento vigente.
                if any(token in fold(title) for token in (' - alteracao', 'retificacao', 'errata')):
                    continue
                # O diretorio pode publicar por engano o endereco de edicao
                # Plone; /edit e /@@edit nao sao paginas publicas de edital.
                path = link.path.rstrip('/')
                if path.endswith(('/edit', '/@@edit')):
                    path = path.rsplit('/', 1)[0]
                url = urlunsplit((link.scheme, link.netloc, path, '', ''))
                if url in seen:
                    continue
                seen.add(url)
                items.append({
                    'titulo': title, 'orgao': self.config.nome, 'fonte': self.config.sigla,
                    'uf': self.config.uf, 'categoria': 'bolsa' if any(
                        x in fold(title) for x in ('bolsa', 'catedra', 'doutorado', 'professor visitante')
                    ) else 'pesquisa',
                    'link': url, 'resumo': title, 'publico_alvo': '',
                    'data_abertura': None, 'data_expiracao': None,
                })
        if not items:
            # Ausencia somente quando o proprio diretorio a declara.
            next_text = ' '.join(n.get_text(' ', strip=True) for n in heading.next_siblings
                                 if getattr(n, 'name', None) in {'p', 'ul'})
            if 'nenhum edital aberto' not in fold(next_text):
                raise SourceParseError('CAPES: secao sem links reconheciveis')
        return items
