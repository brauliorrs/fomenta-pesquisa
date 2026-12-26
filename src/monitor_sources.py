"""Monitor independente: separa degradação, indisponibilidade e falha do relatório."""
from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from src.config import settings, DATA_DIR
from src.services.source_health import HEALTHY, PRIORITY, summarize
from src.services.storage_service import StorageService
from src.utils.dates import now_in_timezone

HARD_FAILURES = {'falha_acesso', 'falha_extracao', 'zero_nao_confirmado'}
SOURCE_STATES = HEALTHY | HARD_FAILURES | {'cobertura_parcial'}


def assess(report, configs, now):
    """Return critical faults and warnings without modifying the source report."""
    faults, warnings = [], []
    try:
        active = {c['sigla'] for c in configs if c.get('ativo', True)}
        if not active:
            raise ValueError('sem fontes ativas')
        observations = report['fontes']
        if not isinstance(observations, dict):
            raise ValueError('fontes inválidas')
        ts = datetime.fromisoformat(report['gerado_em'])
        if ts.tzinfo is None or now - ts > timedelta(hours=26) or ts > now + timedelta(minutes=5):
            faults.append('Relatório de coleta desatualizado ou timestamp inválido')
        if report.get('escopo') != 'coleta_completa' or not active.issubset(observations):
            faults.append('Cobertura completa das fontes ainda não comprovada')
        for sigla in sorted(active & observations.keys()):
            row = observations[sigla]
            state = row['status']
            if state not in SOURCE_STATES:
                faults.append(f'{sigla}: estado desconhecido ({state})')
                continue
            for k in ('encontrados', 'coletados', 'sem_prazo', 'ciclos_degradados_consecutivos'):
                if type(row[k]) is not int or row[k] < 0:
                    raise ValueError(f'{sigla}: {k} inválido')
            if state in HEALTHY:
                continue
            detail = (f"{sigla}: {state}; encontrados={row['encontrados']}; "
                      f"sem prazo={row['sem_prazo']}; ciclos degradados={row['ciclos_degradados_consecutivos']}")
            # Partial coverage with observed items is an editorial warning, not
            # the same condition as a priority source with no confirmed access.
            if sigla in PRIORITY and (state in HARD_FAILURES or row['encontrados'] == 0):
                faults.append(detail)
            else:
                warnings.append(detail)
    except (KeyError, ValueError, TypeError, AttributeError):
        faults.append('Relatório ou configuração de fontes ausente/inválido')
    return faults, warnings


def probe_urls(source, today):
    """Only documented official endpoints; probe reachability, not validity."""
    if source == 'FAPERN':
        return [f'https://www.fapern.rn.gov.br/documentos/Editais/Editais%20{year}/'
                for year in (today.year, today.year - 1)]
    if source == 'FAPESQ':
        return ['https://fapesq.rpp.br/noticias/editais-com-prazo-de-submissao-de-propostas-aberto']
    return []


def probe_access(url):
    """A live GET checks connectivity only; never changes coverage or a HOLD."""
    try:
        request = Request(url, headers={'User-Agent': 'editais-bot/1.0'})
        with urlopen(request, timeout=8) as response:
            if response.geturl().rstrip('/') != url.rstrip('/'):
                return f'redirecionamento: {response.geturl()} (não confirma cobertura)'
            return f'HTTP {response.status} (somente acesso; conteúdo não validado)'
    except HTTPError as exc:
        return f'HTTP {exc.code}'
    except (URLError, OSError, ValueError) as exc:
        return f'{type(exc).__name__}: {str(exc)[:250]}'


def main() -> int:
    storage = StorageService()
    now = now_in_timezone(settings.timezone)
    try:
        report = storage.read_json(DATA_DIR / 'saude_fontes.json', {})
        configs = storage.read_json(settings.fontes_path, [])
    except (OSError, ValueError) as exc:
        print(f'::error::Falha ao ler relatório/configuração: {exc}')
        return 1
    faults, warnings = assess(report, configs, now)

    for message in warnings:
        print(f'::warning::{message}')
    for message in faults:
        print(f'::error::{message}')

    # Independent, bounded network recheck on the same runner. HTTP 200 now
    # cannot override a failed or incomplete earlier extraction.
    jobs = []
    observations = report.get('fontes', {}) if isinstance(report, dict) else {}
    if isinstance(observations, dict):
        for sigla in ('FAPERN', 'FAPESQ'):
            row = observations.get(sigla)
            if isinstance(row, dict) and row.get('status') in {'falha_acesso', 'falha_extracao'}:
                jobs.extend((sigla, url) for url in probe_urls(sigla, now.date()))
    probes = []
    with ThreadPoolExecutor(max_workers=3) as pool:
        results = pool.map(probe_access, [url for _, url in jobs])
        for (sigla, url), result in zip(jobs, results):
            probes.append(f'- {sigla}: {result} — {url}')
    try:
        lines = summarize(report)
    except (KeyError, ValueError, TypeError, AttributeError):
        lines = ['## Relatório de saúde inválido']
    lines += ['', '## Resultado do monitor',
              ('FALHA CRÍTICA DE COBERTURA/RELATÓRIO' if faults else
               'COBERTURA DEGRADADA — auditoria necessária' if warnings else 'OPERACIONAL'),
              *[f'- CRÍTICO: {f}' for f in faults],
              *[f'- AVISO: {w}' for w in warnings]]
    if probes:
        lines += ['', f'## Rechecagem de acesso — {now.isoformat()}',
                  'Não substitui nova coleta e validação documental.', *probes]
    print('\n'.join(lines))
    if os.environ.get('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'], 'a', encoding='utf-8') as f:
            f.write('\n'.join(lines) + '\n')
    return 1 if faults else 0


if __name__ == '__main__':
    raise SystemExit(main())
