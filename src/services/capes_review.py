"""Revisões documentais da CAPES, vinculadas a versões oficiais verificáveis.

Mudança de conteúdo ou ausência de documento nunca confirma um prazo antigo.
Os registros não auditados continuam no extrator federal normal.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime
from urllib.parse import urljoin, urlsplit, urldefrag
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup

from src.config import DATA_DIR
from src.services.opportunity_guard import _parse
from src.services.normalize_service import NormalizeService

ZONE = ZoneInfo("America/Sao_Paulo")


def official(url: str) -> bool:
    p = urlsplit(url)
    return p.scheme == "https" and p.netloc == "www.gov.br" and p.path.startswith("/capes/pt-br/")


def fingerprint(response) -> str | None:
    if response is None or response.status_code != 200 or not official(response.url):
        return None
    if response.content.startswith(b"%PDF"):
        return hashlib.sha256(response.content).hexdigest()
    soup = BeautifulSoup(response.content, "html.parser")
    root = soup.select_one("#page-document") or soup.select_one("#content-core")
    if root is None:
        return None
    # Conteúdo editorial, não scripts/menu/rodapé do portal.
    body = " ".join(root.stripped_strings)
    links = [urldefrag(urljoin(response.url, a["href"]))[0]
             for a in root.select("a[href]")
             if official(urljoin(response.url, a["href"]))]
    return hashlib.sha256(json.dumps([body, links], ensure_ascii=False).encode()).hexdigest()


def read_reviews() -> dict:
    path = DATA_DIR / "auditoria_capes.json"
    return json.loads(path.read_text(encoding="utf-8"))["registros"] if path.exists() else {}


def _ended(value: str, now: datetime) -> bool:
    date, exact = _parse(value, ZONE)
    return date <= now if exact else date.date() < now.date()


def pending(link: str, reason: str) -> dict:
    return {"link": link, "estado": "pendente_revalidacao", "motivo": reason,
            "inicio": None, "prazo": None, "fase": "", "documento": ""}


def review(link: str, response, request, now: datetime, rules: dict) -> dict | None:
    now = now.replace(tzinfo=ZONE) if now.tzinfo is None else now.astimezone(ZONE)
    rule = rules.get(link.rstrip("/"))
    if rule is None:
        return None
    if not official(link) or fingerprint(response) != rule["sha256"]:
        return pending(link, "Página oficial indisponível ou alterada; conferir novo cronograma.")
    for evidence in rule.get("documentos", []):
        url = evidence["url"]
        if not official(url) or fingerprint(request(url)) != evidence["sha256"]:
            return pending(link, "Documento oficial indisponível ou alterado: " + url)
    result = {k: rule[k] for k in ("motivo", "resumo", "publico_alvo", "documento") if k in rule}
    result.update(link=link, estado="encerrado", inicio=None, prazo=rule.get("prazo_encerrado"),
                  fase=rule.get("fase", ""), janelas=rule.get("janelas", []))
    windows = sorted(rule.get("janelas", []), key=lambda w: _parse(w["prazo"], ZONE)[0])
    remaining = [window for window in windows if not _ended(window["prazo"], now)]
    if remaining:
        window = remaining[0]
        opening = window.get("inicio")
        result.update(inicio=opening, prazo=window["prazo"], fase=window["fase"])
        if opening is None:
            result["estado"] = "abertura_nao_confirmada"
        elif _parse(opening, ZONE)[0].date() > now.date():
            result["estado"] = "agendado"
        else:
            result["estado"] = "prazo_confirmado"
    elif windows:
        result.update(inicio=windows[-1].get("inicio"), prazo=windows[-1]["prazo"],
                      fase=windows[-1]["fase"], motivo="Prazo da última janela auditada encerrado.")
    return result


def apply_decisions(catalog: list[dict], decisions: list[dict], collected_at: str | None = None) -> int:
    by_link = {d["link"].rstrip("/"): d for d in decisions}
    count = 0
    for item in catalog:
        if item.get("fonte") != "CAPES":
            continue
        decision = by_link.get(str(item.get("link", "")).rstrip("/"))
        if decision is None:
            continue
        state = decision["estado"]
        old_status = item.get("status")
        if state == "prazo_confirmado":
            status = old_status if old_status in {"novo", "atualizado", "ativo"} else "atualizado"
        else:
            status = state
        reason = decision["motivo"] + " Revisão editorial obrigatória; publicação bloqueada."
        item.update(status=status, data_abertura=decision.get("inicio"),
                    data_expiracao=decision.get("prazo"), pronto_para_postagem=False,
                    revisao_humana_obrigatoria=True, bloqueio_recuperacao_prazo=True,
                    prazo_fase_recuperada=decision.get("fase", ""),
                    prazo_fonte_documental=decision.get("documento", ""),
                    motivo_bloqueio_postagem=reason,
                    pendencias_editoriais=[reason])
        if collected_at:
            item["data_ultima_coleta"] = collected_at
        for key in ("resumo", "publico_alvo"):
            if decision.get(key):
                item[key] = decision[key]
        item["hash_conteudo"] = NormalizeService().content_hash(item)
        count += 1
    return count
