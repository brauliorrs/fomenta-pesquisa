"""Teste isolado FAPDF na rede do operador. Nao executa main nem publica.
Execute da raiz do checkout: python scripts/validar_fapdf_rede.py
As datas de referencia servem somente para conferir as saidas do extrator.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import platform
import ssl
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.models import SourceConfig
from src.sources.fapdf import FAPDFSource
from src.services.scraper_service import ScraperService
from src.services.normalize_service import NormalizeService
from src.services.render_service import RenderService
from src.services.deadline_evidence import fold
from src.services.opportunity_guard import opportunity_gate
from src.services.dedup_service import DedupService

EXPECTED = {
    'participa': '2026-09-18',
    'movimenta': '2026-04-20',
    'chamamento publico de servidores': '2026-12-31',
    'start bsb': '2026-09-03',
    'tecnova iii': '2026-07-10',
    'profix': '2026-11-23',
}


def diagnose_tecnova(source, html, parsed_rows):
    """Show only public page evidence; do not change collection rules."""
    soup = source.soup(html)
    panels = []
    for button in soup.select('button.panel-header'):
        title_node = button.select_one('.panel-title')
        title = source._clean_text((title_node or button).get_text(' ', strip=True))
        collapse = button.find_next_sibling('div')
        body = (collapse.select_one('.panel-body') or collapse) if collapse is not None else None
        if 'tecnova' not in fold(title) and not (
            body is not None and 'tecnova' in fold(body.get_text(' ', strip=True))
        ):
            continue
        panels.append({
            'titulo': title,
            'corresponde_titulo': 'tecnova iii' in fold(title),
            'exclusoes_titulo': [hint for hint in source.EXCLUDE_HINTS if hint in title.lower()],
            'tem_corpo': body is not None,
            'documento_selecionado': source._extract_primary_link(body, title) if body is not None else None,
            'links': [{'rotulo': a.get_text(' ',strip=True)[:250],
                       'href': a.get('href','')[:500]}
                      for a in body.select('a[href]')[:35]] if body is not None else [],
        })
    matching_links = [
        {'rotulo': a.get_text(' ',strip=True)[:250], 'href': a.get('href','')[:500]}
        for a in soup.select('a[href]')
        if 'tecnova' in fold(a.get_text(' ',strip=True) + ' ' + a.get('href',''))
    ][:35]
    return {
        'tecnova_no_texto_html': 'tecnova' in fold(soup.get_text(' ',strip=True)),
        'paineis_encontrados': panels,
        'links_encontrados': matching_links,
        'titulos_extraidos': [row.get('titulo','') for row in parsed_rows],
    }


def main():
    logging.basicConfig(level=logging.INFO)
    catalog = ROOT / 'data/editais.json'
    original = catalog.read_bytes()
    before = hashlib.sha256(original).hexdigest()
    previous = json.loads(original.decode('utf-8-sig'))
    cfg = SourceConfig(**next(x for x in json.loads(
        (ROOT / 'data/fontes.json').read_text(encoding='utf-8-sig'))
        if x['sigla'] == 'FAPDF'))
    source = FAPDFSource(cfg, timeout=20)
    now = datetime.now(ZoneInfo('America/Sao_Paulo'))
    report = {
        'inicio': now.isoformat(),
        'ambiente': platform.system(),
        'python': platform.python_version(),
        'tls': ssl.OPENSSL_VERSION,
        'github_actions': os.environ.get('GITHUB_ACTIONS') == 'true',
        'origem_geografica': 'nao verificada automaticamente; declarar rede utilizada',
        'proxy_configurado': any(os.environ.get(k) for k in
            ('HTTPS_PROXY','HTTP_PROXY','ALL_PROXY','https_proxy','http_proxy','all_proxy')),
        'fonte': cfg.pagina_editais,
        'registros': {key: {'esperado': value, 'ok': False, 'erro': 'nao_testado'}
                      for key, value in EXPECTED.items()},
        'publicacao_executada': False,
    }
    try:
        try:
            report['commit'] = subprocess.check_output(
                ['git','rev-parse','HEAD'],cwd=ROOT,text=True,
                stderr=subprocess.DEVNULL,timeout=5).strip()
        except (OSError, subprocess.SubprocessError):
            report['commit'] = None
        response = source.request('GET', cfg.pagina_editais,
                                  timeout=(10,20), allow_insecure=False)
        report['http_portal'] = response.status_code
        report['url_portal'] = response.url
        report['html_sha256'] = hashlib.sha256(response.content).hexdigest()
        rows = source.parse(response.text)
        report['descobertos'] = len(rows)
        report['diagnostico_tecnova'] = diagnose_tecnova(source, response.text, rows)
        service = ScraperService(logging.getLogger('fapdf-local'),
                                 NormalizeService(), RenderService())
        for key, expected in EXPECTED.items():
            result = report['registros'][key]
            matches = [row for row in rows if key in fold(row['titulo'])]
            result['encontrados'] = len(matches)
            if len(matches) != 1:
                result['erro'] = 'ausente_ou_ambiguo_no_portal'
                continue
            try:
                row = service._enrich_item(matches[0], now.isoformat())
                edital = service._to_edital(row, now.isoformat())
                old = [x for x in previous if x.get('fonte') == 'FAPDF'
                       and key in fold(x.get('titulo',''))]
                dedup = DedupService()
                merged,_ = dedup.merge(dedup.index_existing(old),[edital])
                gate = opportunity_gate(edital.to_dict(), now=now)[0]
                merged_gate = opportunity_gate(merged[0].to_dict(), now=now)[0] if len(merged)==1 else True
                result.update(documento=edital.link, prazo=edital.data_expiracao,
                              documento_lido=bool(row.get('fapdf_documento_lido')),
                              revisao=row.get('fapdf_revisao_documental'),
                              hold=edital.bloqueio_recuperacao_prazo,
                              gate=gate, gate_apos_merge=merged_gate,
                              registros_apos_merge=len(merged),
                              erro=row.get('fapdf_erro_documental'))
                result['ok'] = bool(result['documento_lido']
                    and edital.data_expiracao == expected
                    and result['hold'] and not gate and not merged_gate
                    and len(old)==1 and len(merged)==1
                    and merged[0].bloqueio_recuperacao_prazo
                    and merged[0].data_expiracao==expected
                    and (key!='chamamento publico de servidores'
                         or merged[0].bloqueio_editorial_definitivo))
            except Exception as exc:
                result['erro'] = type(exc).__name__
            print(key, json.dumps(result,ensure_ascii=False),flush=True)
    except Exception as exc:
        report['erro_portal'] = type(exc).__name__
        report['detalhe_portal'] = str(exc)[:500]
    finally:
        report['catalogo_inalterado'] = hashlib.sha256(catalog.read_bytes()).hexdigest()==before
        report['recuperados'] = sum(x['ok'] for x in report['registros'].values())
        report['aprovado'] = report['recuperados']==6 and report['catalogo_inalterado']
        report['fim'] = datetime.now(ZoneInfo('America/Sao_Paulo')).isoformat()
        target = ROOT / 'relatorio_fapdf_rede.json'
        target.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
        print(json.dumps(report,ensure_ascii=False,indent=2),flush=True)
        print('Relatorio:', target, flush=True)
    return 0 if report['aprovado'] else 1

if __name__ == '__main__':
    raise SystemExit(main())
