"""Monitor independente: alerta inclusive se o bot parou antes da coleta."""
from __future__ import annotations

import os
from datetime import datetime, timedelta

from src.config import settings, DATA_DIR
from src.services.source_health import HEALTHY, PRIORITY, summarize
from src.services.storage_service import StorageService
from src.utils.dates import now_in_timezone


def main() -> int:
    storage = StorageService()
    report = storage.read_json(DATA_DIR / 'saude_fontes.json', {})
    configs = storage.read_json(settings.fontes_path, [])
    now = now_in_timezone(settings.timezone)
    active = {c['sigla'] for c in configs if c.get('ativo', True)}
    faults = []
    observations = report.get('fontes', {})
    try:
        ts = datetime.fromisoformat(report['gerado_em'])
        if ts.tzinfo is None or now - ts > timedelta(hours=26) or ts > now + timedelta(minutes=5):
            faults.append('Relatorio de coleta desatualizado ou timestamp invalido')
    except (KeyError, ValueError, TypeError):
        faults.append('Relatorio de coleta ausente ou invalido')
    if report.get('escopo') != 'coleta_completa' or not active.issubset(observations):
        faults.append('Cobertura completa das fontes ainda nao comprovada')
    for sigla, observation in sorted(observations.items()):
        if observation['status'] not in HEALTHY:
            print(f"::warning::{sigla}: {observation['status']}; encontrados={observation['encontrados']}; sem prazo={observation['sem_prazo']}")
            if sigla in PRIORITY and observation['status'] in {'falha_acesso', 'falha_extracao', 'zero_nao_confirmado', 'cobertura_parcial'}:
                faults.append(f'{sigla}: {observation["status"]}')
    lines = summarize(report) + [''] + [f'- ALERTA: {f}' for f in faults]
    print('\n'.join(lines))
    if os.environ.get('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'], 'a', encoding='utf-8') as f:
            f.write('\n'.join(lines) + '\n')
    return 1 if faults else 0


if __name__ == '__main__':
    raise SystemExit(main())
