"""Dry-run of the regional handoff; no catalog writes or publication."""
import hashlib
import json
from pathlib import Path

from src.services.deadline_evidence import fold
from src.services.dedup_service import DedupService
from src.services.opportunity_guard import opportunity_gate
from src.services.regional_collection_service import fetch_batch

EXPECTED = {
    'participa':'2026-09-18', 'movimenta':'2026-04-20',
    'chamamento publico de servidores':'2026-12-31',
    'start bsb':'2026-09-03', 'tecnova iii':'2026-07-10', 'profix':'2026-11-23',
}
def main():
    catalog=Path('data/editais.json')
    initial=catalog.read_bytes()
    before=hashlib.sha256(initial).hexdigest()
    old=json.loads(initial.decode('utf-8-sig'))
    results={}
    try:
        payload,accepted,rejected=fetch_batch()
        print(json.dumps({'region':payload['region'],'discovered':payload['discovered'],
            'accepted':len(accepted),'rejected':rejected,'complete':payload['complete'],
            'source_errors':payload['errors']},ensure_ascii=False))
        service=DedupService()
        for key,expected in EXPECTED.items():
            rows=[r for r in accepted if key in fold(r.titulo)]
            previous=[r for r in old if r.get('fonte')=='FAPDF' and key in fold(r.get('titulo',''))]
            result={'expected':expected,'ok':False}
            results[key]=result
            if len(rows)!=1 or len(previous)!=1:
                result.update(incoming=len(rows),historical=len(previous))
                continue
            row=rows[0]
            merged,_=service.merge(service.index_existing(previous),[row])
            result.update(deadline=row.data_expiracao,document=row.link,merged=len(merged),
                          hold=row.bloqueio_recuperacao_prazo)
            result['ok']=bool(row.data_expiracao==expected and len(merged)==1
                and merged[0].data_expiracao==expected and merged[0].bloqueio_recuperacao_prazo
                and not opportunity_gate(row.to_dict())[0]
                and not opportunity_gate(merged[0].to_dict())[0]
                and (key!='chamamento publico de servidores' or merged[0].bloqueio_editorial_definitivo))
    finally:
        unchanged=hashlib.sha256(catalog.read_bytes()).hexdigest()==before
        print(json.dumps({'results':results,'catalog_unchanged':unchanged,
              'publication_executed':False},ensure_ascii=False,indent=2))
        assert unchanged,'catalog changed'
    assert len(results)==6 and all(r['ok'] for r in results.values()), 'regional handoff not homologated 6/6'

if __name__=='__main__':
    main()
