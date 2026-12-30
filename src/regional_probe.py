"""Read-only observation from the protected, allowlisted regional pilot.

Never imports the catalog, publication queue, or health-state mutation code.
"""
from __future__ import annotations

import argparse
import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

import requests

ENDPOINT = "https://fomenta-fontes-probe-iivi3vhy3-brauliorrs-projects.vercel.app/api/probe"
LIMIT = 512 * 1024
SOURCES = {
    "FAPERN": ("www.fapern.rn.gov.br", "/documentos/Editais/"),
    "FAPESQ": ("fapesq.rpp.br", "/editais/"),
}
DIGEST = re.compile(r"^[0-9a-f]{64}$")


class ProbeError(ValueError):
    pass


def official_url(source, value):
    if not isinstance(value, str):
        return False
    parts = urlsplit(value)
    host, prefix = SOURCES[source]
    try:
        return (parts.scheme == "https" and parts.hostname == host and
                parts.port in (None, 443) and not parts.username and
                not parts.password and not parts.query and not parts.fragment and
                parts.path.startswith(prefix) and parts.path != prefix and
                ".." not in parts.path.split("/"))
    except ValueError:
        return False


def validate(payload, now):
    """Validate fresh, internally consistent observations, fail closed."""
    if not isinstance(payload, dict) or payload.get("region") != "gru1":
        raise ProbeError("Região não confirmada")
    if payload.get("editorial_validation") is not False:
        raise ProbeError("Resposta não é exclusivamente diagnóstica")
    if payload.get("mode") != "read_only_connectivity_and_candidate_inventory":
        raise ProbeError("Modo de execução inesperado")
    try:
        captured = datetime.fromisoformat(payload["captured_at"].replace("Z", "+00:00"))
        if captured.tzinfo is None or not now - timedelta(minutes=10) <= captured <= now + timedelta(minutes=1):
            raise ProbeError("Observação fora da janela de frescor")
    except (KeyError, TypeError, AttributeError):
        raise ProbeError("Timestamp ausente ou inválido") from None
    rows = payload.get("results")
    if not isinstance(rows, list) or len(rows) != 2 or any(not isinstance(r, dict) for r in rows):
        raise ProbeError("Escopo regional incompleto")
    names = [r.get("source") for r in rows]
    if set(names) != set(SOURCES):
        raise ProbeError("Fontes regionais inesperadas ou duplicadas")
    observations = []
    for row in rows:
        source = row["source"]
        robots, page, evidence = (row.get(key) or {} for key in ("robots", "page", "evidence"))
        if any(not isinstance(x, dict) for x in (robots, page, evidence)):
            raise ProbeError("Estrutura de observação inválida")
        result = {"fonte": source, "robots_http": robots.get("http"),
                  "pagina_http": page.get("http"), "latencia_ms": page.get("milliseconds"),
                  "status": "falha_regional", "candidatos": []}
        if (row.get("outcome") != "public_structure_observed" or
                robots.get("http") not in (200, 404, 410) or page.get("http") != 200 or
                robots.get("error") or page.get("error") or evidence.get("structure_ok") is not True):
            observations.append(result)
            continue
        if (not DIGEST.fullmatch(str(page.get("sha256", ""))) or
                type(page.get("milliseconds")) is not int or page["milliseconds"] < 0):
            raise ProbeError("Evidência de página inválida")
        items = evidence.get("candidates")
        count_key = "candidate_folder_links" if source == "FAPERN" else "candidate_document_links"
        if (not isinstance(items, list) or not items or len(items) > 300 or
                type(evidence.get(count_key)) is not int or evidence[count_key] != len(items)):
            raise ProbeError("Inventário regional inconsistente")
        seen = set()
        for item in items:
            if (not isinstance(item, dict) or not official_url(source, item.get("link")) or
                    not isinstance(item.get("titulo"), str) or len(item["titulo"]) > 350 or
                    item.get("estado") != "pendente_revalidacao" or
                    "data_expiracao" not in item or item["data_expiracao"] is not None or
                    item["link"] in seen):
                raise ProbeError("Candidato inválido, duplicado ou liberado indevidamente")
            seen.add(item["link"])
            result["candidatos"].append({"titulo": item["titulo"], "link": item["link"],
                                         "estado": "pendente_revalidacao", "data_expiracao": None})
        result.update(status="estrutura_observada", sha256=page["sha256"])
        observations.append(result)
    return {"capturado_em": captured.isoformat(), "regiao": "gru1",
            "escopo": "inventario_regional_somente_leitura",
            "homologacao_editorial": False, "fontes": observations}


def fetch(secret):
    """Fixed endpoint, no redirects, no query string, no credentials in logs."""
    if not secret:
        raise ProbeError("Secret regional não configurado")
    try:
        with requests.get(ENDPOINT, headers={
            "x-vercel-protection-bypass": secret, "Accept": "application/json",
            "Cache-Control": "no-cache",
        }, allow_redirects=False, stream=True, timeout=(5, 40)) as response:
            if response.status_code != 200:
                raise ProbeError(f"Endpoint regional HTTP {response.status_code}")
            if "application/json" not in response.headers.get("Content-Type", "").lower():
                raise ProbeError("Endpoint regional não retornou JSON")
            data = bytearray()
            for chunk in response.iter_content(8192):
                data.extend(chunk)
                if len(data) > LIMIT:
                    raise ProbeError("Resposta regional excede limite")
            return json.loads(data)
    except (requests.RequestException, UnicodeError, json.JSONDecodeError):
        raise ProbeError("Falha na comunicação ou leitura do endpoint regional") from None


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    try:
        result = validate(fetch(os.environ.get("REGIONAL_PROBE_BYPASS_SECRET", "")),
                          datetime.now(timezone.utc))
    except (ProbeError, ValueError, TypeError):
        print("::error::Falha de acesso ou validação regional. Nenhuma alteração no catálogo.")
        return 1
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    for row in result["fontes"]:
        print(f'{row["fonte"]}: {row["status"]}, {len(row["candidatos"])} candidatos em HOLD')
    return int(any(row["status"] != "estrutura_observada" for row in result["fontes"]))


if __name__ == "__main__":
    raise SystemExit(main())
