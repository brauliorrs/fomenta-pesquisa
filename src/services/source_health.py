"""Historico operacional por fonte; nunca autoriza publicacao."""
from __future__ import annotations

from typing import Any

HEALTHY = {'operacional', 'sem_oportunidades'}
PRIORITY = {'CAPES', 'CNPQ', 'FACEPE', 'FAPERN', 'FAPESQ'}


def update_health(previous: dict, observations: dict[str, dict], now: str,
                  scope: str = 'coleta_completa') -> dict[str, Any]:
    old = previous.get('fontes', {})
    sources = {}
    for name, observation in observations.items():
        prev = old.get(name, {})
        ok = observation['status'] in HEALTHY
        sources[name] = {
            **observation,
            'ultima_coleta_confirmada': now if ok else prev.get('ultima_coleta_confirmada'),
            'ultima_coleta_com_itens': now if observation['encontrados'] and observation['status'] not in
                {'falha_acesso', 'falha_extracao'} else prev.get('ultima_coleta_com_itens'),
            'ciclos_degradados_consecutivos': 0 if ok else prev.get('ciclos_degradados_consecutivos', 0) + 1,
        }
    return {'versao': 1, 'gerado_em': now, 'escopo': scope, 'fontes': sources}


def summarize(report: dict) -> list[str]:
    sources = report.get('fontes', {})
    lines = ['## Saude de fontes — ' + str(report.get('gerado_em', 'sem dados')),
             '| Fonte | Estado | Encontrados | Coletados | Sem prazo | Encerrados documentados | Agendados / abertura não confirmada | Ciclos degradados |',
             '|---|---|---:|---:|---:|---:|---:|---:|']
    for name, row in sorted(sources.items()):
        lines.append(f"| {name} | {row['status']} | {row['encontrados']} | {row['coletados']} | "
                     f"{row['sem_prazo']} | {row.get('encerrados_documentados', 0)} | "
                     f"{row.get('agendados_documentados', 0)} | {row['ciclos_degradados_consecutivos']} |")
    return lines
