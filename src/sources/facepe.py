from __future__ import annotations

import re
from typing import Any
from urllib.parse import unquote, urljoin, urlsplit

from bs4 import NavigableString, Tag

from src.sources.base_source import BaseSource
from src.services.deadline_evidence import DATE_TOKEN, fold, parse_date_token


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

    @staticmethod
    def _official_pdf(href: str, base: str) -> str | None:
        url = urljoin(base, href)
        parsed = urlsplit(url)
        if (parsed.scheme != 'https' or parsed.hostname not in
                {'facepe.br', 'www.facepe.br', 'www2.facepe.br'}
                or parsed.username or parsed.password
                or not parsed.path.lower().endswith('.pdf')):
            return None
        return url

    def parse(self, raw_content: str) -> list[dict[str, Any]]:
        soup = self.soup(raw_content)
        items: list[dict[str, Any]] = []
        seen: set[str] = set()
        for heading in soup.select('h4, h5'):
            title = heading.get_text(' ', strip=True)
            number = re.match(r'^\s*(\d{1,3}/\d{4})\b', title)
            if not number or number.group(1) in seen:
                continue
            if any(hint in fold(title) for hint in (
                'resultado', 'enquadramento', 'lista de espera', 'homologad',
                'errata', 'retificac', 'prorrogac', 'adendo', 'anexo',
            )):
                continue
            base_pdf = None
            amendments: list[tuple[str, str]] = []
            uncertain_dates: list[str | None] = []
            # A listagem atual possui cabecalho h4 e botoes Baixar fora dele.
            # O formato historico h5 com ancora no titulo tambem e aceito.
            nodes = [heading]
            for sibling in heading.next_siblings:
                if not isinstance(sibling, Tag):
                    continue
                if sibling.name in ('h4', 'h5', 'hr') or sibling.find(['h4', 'h5']):
                    break
                nodes.append(sibling)
            previous_label = ''
            for node in nodes:
                anchors = node.select('a[href]')
                if node.name == 'a' and node.get('href'):
                    anchors.insert(0, node)
                if not anchors:
                    previous_label = node.get_text(' ', strip=True)
                    continue
                for anchor in anchors:
                    url = self._official_pdf(anchor.get('href', ''), self.config.pagina_editais)
                    if not url:
                        continue
                    # Texto do elemento que contem o botao, ou rotulo anterior.
                    label = node.get_text(' ', strip=True) if len(anchors) == 1 else anchor.get_text(' ', strip=True)
                    if fold(label).strip() in ('baixar', 'download'):
                        label = previous_label
                    filename = fold(unquote(urlsplit(url).path.rsplit('/', 1)[-1]))
                    signal = fold(label + ' ' + filename)
                    if re.search(r'(?:^|[\s_./-])(?:resultado|enquadramento|anexo|declaracao|homologacao)(?:$|[\s_./-])', signal):
                        continue
                    if re.search(r'prorrog|retific|errata|adendo|novo\s+cronograma', signal):
                        # Só substituir o cronograma por uma prorrogação
                        # explicitamente identificada como de submissão/inscrição.
                        dates = {parse_date_token(m.group()) for m in DATE_TOKEN.finditer(fold(label))}
                        dates.discard(None)
                        version = next(iter(dates)) if len(dates) == 1 else None
                        if not version or not re.search(r'prorrog', signal) or not re.search(r'inscri|submiss', signal):
                            uncertain_dates.append(version)
                            continue
                        amendments.append((version, url))
                    elif base_pdf is None:
                        base_pdf = url
                    previous_label = label
            if not base_pdf:
                continue
            # A data do aviso identifica a versao, nunca o prazo de inscricao.
            # Se houver errata sem data de submissao, nao usar prazo antigo:
            # a ultima prorrogacao explicita so vale quando posterior a errata.
            latest = max((d for d, _ in amendments), default=None)
            choices = {u for d, u in amendments if d == latest}
            # Erratas anteriores podem coexistir com a prorrogacao posterior.
            # Sem documento inequívoco, o enriquecimento falha fechado.
            unresolved = any(d is None or latest is None or d >= latest for d in uncertain_dates)
            deadline_pdf = None if unresolved else (
                next(iter(choices)) if len(choices) == 1 else (
                    base_pdf if not amendments else None
                )
            )
            seen.add(number.group(1))
            items.append({
                'titulo': title, 'orgao': self.config.nome, 'fonte': self.config.sigla,
                'uf': self.config.uf, 'categoria': self._infer_categoria(title),
                'link': base_pdf, 'resumo': title,
                'publico_alvo': 'Público-alvo não confirmado no edital oficial',
                'data_abertura': None, 'data_expiracao': None,
                'facepe_documento_prazo': deadline_pdf,
                'bloqueio_recuperacao_prazo': True,
            })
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
