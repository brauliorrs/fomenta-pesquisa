"""Reprocessamento sem Instagram; inclui somente prazos confirmados e HOLD.

Por padrao, apenas imprime. --write atualiza catalogo e relatorio de diagnostico.
A consulta nao altera fila/historico/publicacoes nem elimina registros existentes.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import logging
from datetime import datetime

from src.config import DATA_DIR, settings
from src.models import Edital, SourceConfig
from src.services.normalize_service import NormalizeService
from src.services.opportunity_guard import _parse
from src.services.render_service import RenderService
from src.services.scraper_service import ScraperService
from src.services.capes_review import apply_decisions
from src.services.source_health import update_health
from src.services.storage_service import StorageService
from src.utils.dates import now_in_timezone
from zoneinfo import ZoneInfo


def prepare_backfill(catalog: list[dict], records: list[dict], now: datetime,
                     documented: dict[str, dict] | None = None) -> tuple[list[dict], dict]:
    # A revisao desse lote e obrigatoria mesmo com prazo conhecido.
    by_link = {(r.get('fonte'), str(r.get('link') or '').rstrip('/')) for r in catalog}
    by_id = {r['id'] for r in catalog}
    updated = list(catalog)
    added = []
    pending = []
    zone = ZoneInfo(settings.timezone)
    for raw in records:
        item = dict(raw)
        deadline = _parse(item.get('data_expiracao'), zone)
        if not deadline:
            pending.append({'titulo':item['titulo'], 'fonte':item['fonte'], 'link':item['link'],
                            'motivo':'Prazo de inscricao ainda nao confirmado'})
            continue
        expired = deadline[0] <= now if deadline[1] else deadline[0].date() < now.date()
        if expired:
            continue
        key = (item['fonte'], item['link'].rstrip('/'))
        if key in by_link or item['id'] in by_id:
            continue
        # Evidencia manual pontual: somente quando URL e prazo extraido concordam.
        evidence = (documented or {}).get(item['link'])
        if evidence and evidence.get('data_expiracao') == item['data_expiracao']:
            item.update({k: evidence[k] for k in ('resumo', 'publico_alvo') if k in evidence})
        item['bloqueio_recuperacao_prazo'] = True
        item['prazo_fonte_documental'] = item['link']
        item['pronto_para_postagem'] = False
        item['revisao_humana_obrigatoria'] = True
        item['motivo_bloqueio_postagem'] = 'Recuperacao federal: validar fase, publico e retificacoes antes de publicar.'
        item['pendencias_editoriais'] = [item['motivo_bloqueio_postagem']]
        item['hash_conteudo'] = NormalizeService().content_hash(item)
        rendered = Edital(**item)
        renderer = RenderService()
        item['instagram_caption'] = renderer.build_caption(rendered)
        item.update(renderer.build_card_fields(rendered))
        updated.append(item)
        by_link.add(key)
        by_id.add(item['id'])
        added.append({'titulo': item['titulo'], 'fonte': item['fonte'], 'link':item['link'],
                      'data_expiracao':item['data_expiracao']})
    return updated, {'adicionados': added, 'pendentes': pending}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--write', action='store_true')
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    storage = StorageService()
    now = now_in_timezone(settings.timezone)
    configs = [SourceConfig(**r) for r in storage.read_json(settings.fontes_path, [])
               if r['sigla'] in {'CAPES','CNPQ'} and r.get('ativo', True)]
    def collect(config):
        service = ScraperService(logging.getLogger(config.sigla), NormalizeService(), RenderService())
        rows, errors = service.collect([config], now.isoformat())
        return [r.to_dict() for r in rows], service.source_health, errors
    records, observations, errors = [], {}, []
    with ThreadPoolExecutor(max_workers=2) as pool:
        for rows, health, failures in pool.map(collect, configs):
            records.extend(rows)
            observations.update(health)
            errors.extend(failures)
    catalog = storage.read_json(settings.editais_path, [])
    documented = storage.read_json(DATA_DIR / 'evidencias_federais.json', {})
    # Nao atualizar catalogo com dado por deducao ou hipotese.
    result, review = prepare_backfill(catalog, records, now, documented)
    decisions = observations.get('CAPES', {}).get('classificacoes_documentais', [])
    review['capes_reconciliados'] = apply_decisions(result, decisions, now.isoformat())
    review['classificacoes_capes'] = decisions
    decided_links = {d['link'].rstrip('/') for d in decisions}
    renderer = RenderService()
    for item in result:
        if item.get('fonte') == 'CAPES' and item['link'].rstrip('/') in decided_links:
            rendered = Edital(**item)
            item['instagram_caption'] = renderer.build_caption(rendered)
            item.update(renderer.build_card_fields(rendered))
    health_path = DATA_DIR / 'saude_fontes.json'
    previous_health = storage.read_json(health_path, {})
    health = update_health(previous_health, observations, now.isoformat(),
                           scope='reprocessamento_federal')
    health['fontes'] = {**previous_health.get('fontes', {}), **health['fontes']}
    report = {'gerado_em': now.isoformat(), 'escopo': 'CAPES/CNPQ sem publicacao',
              'saude': health, 'erros': errors, **review}
    if args.write:
        storage.write_json(settings.editais_path, result)
        storage.write_json(DATA_DIR / 'recuperacao_federais.json', report)
        storage.write_json(health_path, health)
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
