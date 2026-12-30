"""Optional regional *transport* for existing editorial evidence; never an approval.

Only explicit DNS/new-connection failures select the protected relay. A denied,
redirected, TLS-failed, malformed, or changed document must remain on HOLD.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import logging
import os
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

import requests
from urllib3.exceptions import NewConnectionError

ENDPOINT = "https://fomenta-fontes-probe-lh5dsl9r8-brauliorrs-projects.vercel.app/api/evidence"
MANIFEST = Path(__file__).resolve().parents[2] / "regional-probe/evidence_manifest.json"
MAX_ITEM = 2 * 1024 * 1024
MAX_TOTAL = 3 * 1024 * 1024
MAX_JSON = 4 * 1024 * 1024 + 65536
UA = "editais-bot/1.0"
LOG = logging.getLogger(__name__)


class EvidenceError(ValueError):
    pass


def read_manifest():
    payload = json.loads(MANIFEST.read_text(encoding="utf-8"))
    if payload.get("version") != 1 or not isinstance(payload.get("evidence"), dict):
        raise EvidenceError("Manifesto regional inválido")
    entries = payload["evidence"]
    if not entries or len(entries) > 3:
        raise EvidenceError("Escopo regional não homologado")
    seen = set()
    for key, entry in entries.items():
        if not isinstance(entry, dict) or not isinstance(key, str):
            raise EvidenceError("Entrada regional inválida")
        source, url, kind = (entry.get(k) for k in ("source", "url", "kind"))
        parsed = urlsplit(url or "")
        hosts = {"FAPERN": "www.fapern.rn.gov.br", "FAPESQ": "fapesq.rpp.br"}
        if (source not in hosts or parsed.scheme != "https" or parsed.netloc != hosts[source] or
                parsed.fragment or kind not in {"html", "pdf"} or (source, url) in seen):
            raise EvidenceError("Identidade regional inválida")
        seen.add((source, url))
    return entries


def _format_ok(kind, content_type, body):
    media = content_type.split(";", 1)[0].strip().lower()
    return (media == "application/pdf" and body.startswith(b"%PDF-") if kind == "pdf"
            else media == "text/html" and not body.startswith(b"%PDF-"))


def _bounded(response, limit):
    data = bytearray()
    for chunk in response.iter_content(8192):
        data.extend(chunk)
        if len(data) > limit:
            raise EvidenceError("Limite de tamanho ultrapassado")
    if not data:
        raise EvidenceError("Resposta vazia")
    return bytes(data)


def _connection_failure(exc):
    """Only pre-response connection establishment, not generic request failures."""
    if isinstance(exc, (requests.exceptions.SSLError, requests.exceptions.ProxyError,
                        requests.exceptions.ReadTimeout)):
        return False
    if isinstance(exc, requests.exceptions.ConnectTimeout):
        return True
    if not isinstance(exc, requests.exceptions.ConnectionError):
        return False
    # Requests wraps urllib3 MaxRetryError; NewConnectionError includes DNS.
    return any(isinstance(getattr(arg, "reason", None), NewConnectionError)
               for arg in exc.args)


def direct(entry):
    """Classify direct access without redirects/retries. No regional retry on HTTP errors."""
    url, kind = entry["url"], entry["kind"]
    try:
        response = requests.get(url, headers={"User-Agent": UA, "Accept": "application/pdf" if kind == "pdf" else "text/html"},
                                allow_redirects=False, stream=True, timeout=(8, 20))
    except requests.RequestException as exc:
        return ("connect_failure" if _connection_failure(exc) else "access_unconfirmed"), None
    try:
        with response:
            if response.status_code != 200 or response.url != url:
                return "http_or_redirect", None
            body = _bounded(response, MAX_ITEM)
            if not _format_ok(kind, response.headers.get("Content-Type", ""), body):
                return "content_unconfirmed", None
            return "ok", SimpleNamespace(url=url, status_code=200, content=body)
    except (requests.RequestException, EvidenceError):
        return "access_unconfirmed", None


def validate(payload, entries, keys, now):
    """Reconstruct original response bytes only; hashes are integrity checks, not approval."""
    if (not keys or len(keys) > 3 or len(set(keys)) != len(keys) or any(key not in entries for key in keys)):
        raise EvidenceError("Seletores regionais inválidos")
    if (not isinstance(payload, dict) or payload.get("schema_version") != 1 or
            payload.get("region") != "gru1" or payload.get("mode") != "official_evidence_bytes" or
            payload.get("editorial_validation") is not False):
        raise EvidenceError("Contrato regional inválido")
    try:
        timestamp = datetime.fromisoformat(payload["captured_at"].replace("Z", "+00:00"))
        if timestamp.tzinfo is None or not now - timedelta(minutes=3) <= timestamp <= now + timedelta(seconds=30):
            raise EvidenceError("Evidência regional fora da janela de frescor")
    except (KeyError, TypeError, AttributeError, ValueError):
        raise EvidenceError("Timestamp regional inválido") from None
    rows = payload.get("results")
    if (not isinstance(rows, list) or len(rows) != len(keys) or
            any(not isinstance(row, dict) or not isinstance(row.get("key"), str) for row in rows) or
            {row["key"] for row in rows} != set(keys)):
        raise EvidenceError("Evidência regional incompleta ou duplicada")
    responses = {}
    total = 0
    for row in rows:
        entry = entries[row["key"]]
        if any(row.get(field) != entry[field] for field in ("source", "url", "kind")):
            raise EvidenceError("Identidade regional divergente")
        if (row.get("outcome") != "content_observed" or row.get("robots_http") not in (200, 404, 410)
                or row.get("http") != 200 or row.get("error")):
            raise EvidenceError("Acesso ou política regional não confirmados")
        data = row.get("content_base64")
        if not isinstance(data, str) or len(data) > ((MAX_ITEM+2)//3)*4:
            raise EvidenceError("Conteúdo regional ausente ou excessivo")
        try:
            body = base64.b64decode(data, validate=True)
        except (ValueError, binascii.Error):
            raise EvidenceError("Codificação de evidência inválida") from None
        total += len(body)
        if (not 0 < len(body) <= MAX_ITEM or total > MAX_TOTAL or
                type(row.get("bytes")) is not int or row["bytes"] != len(body) or
                hashlib.sha256(body).hexdigest() != row.get("sha256") or
                not isinstance(row.get("content_type"), str) or
                not _format_ok(entry["kind"], row["content_type"], body)):
            raise EvidenceError("Integridade ou formato de evidência não confirmado")
        responses[(entry["source"], entry["url"])] = SimpleNamespace(
            url=entry["url"], status_code=200, content=body)
    return responses


OIDC_AUDIENCES = {"fomenta-regional-test", "fomenta-regional-production"}


def credential():
    """Get a short-lived GitHub OIDC token on demand; never log or persist it."""
    if os.environ.get("REGIONAL_AUTH_MODE") != "oidc":
        return os.environ.get("REGIONAL_PROBE_BYPASS_SECRET", "")
    audience = os.environ.get("REGIONAL_OIDC_AUDIENCE", "")
    url = os.environ.get("ACTIONS_ID_TOKEN_REQUEST_URL", "")
    request_token = os.environ.get("ACTIONS_ID_TOKEN_REQUEST_TOKEN", "")
    try:
        parsed = urlsplit(url)
        host = parsed.hostname or ""
        if (audience not in OIDC_AUDIENCES or not request_token or
                parsed.scheme != "https" or not host.endswith(".actions.githubusercontent.com") or
                parsed.username or parsed.password or parsed.port not in (None, 443) or parsed.fragment):
            raise EvidenceError("Identidade OIDC regional não configurada")
        with requests.get(url, params={"audience": audience}, headers={
            "Authorization": "Bearer " + request_token, "Accept": "application/json",
        }, allow_redirects=False, stream=True, timeout=(5, 10)) as response:
            if response.status_code != 200:
                raise EvidenceError("Emissor OIDC não confirmou identidade")
            payload = json.loads(_bounded(response, 65536))
        value = payload.get("value") if isinstance(payload, dict) else None
        if (not isinstance(value, str) or len(value) > 16384 or
                not all(value.split(".")) or len(value.split(".")) != 3):
            raise EvidenceError("Token OIDC inválido")
        return value
    except (requests.RequestException, ValueError, TypeError, OSError):
        raise EvidenceError("Autenticação OIDC regional indisponível") from None


def auth_header(secret):
    if os.environ.get("REGIONAL_AUTH_MODE") == "oidc":
        return {"x-vercel-trusted-oidc-idp-token": secret}
    return {"x-vercel-protection-bypass": secret}


def relay(entries, keys, secret):
    if not secret or not keys or len(keys) > 3:
        raise EvidenceError("Credencial ou escopo regional inválido")
    try:
        with requests.get(ENDPOINT, params={"keys": ",".join(keys)}, headers={
            **auth_header(secret), "Accept": "application/json", "Cache-Control": "no-cache",
        }, stream=True, allow_redirects=False, timeout=(5, 65)) as r:
            if r.status_code != 200 or "application/json" not in r.headers.get("Content-Type", "").lower():
                raise EvidenceError("Endpoint protegido não confirmou acesso")
            payload = json.loads(_bounded(r, MAX_JSON))
        return validate(payload, entries, keys, datetime.now(timezone.utc))
    except (requests.RequestException, UnicodeError, ValueError, TypeError):
        # Never include connector response, URL query, or credentials in logs.
        raise EvidenceError("Evidência regional indisponível ou inválida") from None


def collect_evidence(jobs, legacy_fetch, *, direct_fetch=direct, regional_fetch=relay,
                     pause=time.sleep):
    """Default unchanged; opt-in only permits fallback for registered evidence."""
    results = {}
    enabled = os.environ.get("REGIONAL_EDITORIAL_ENABLED") == "true"
    if enabled:
        try:
            entries = read_manifest()
        except (OSError, ValueError, TypeError):
            LOG.warning("Manifesto de revalidação regional inválido; transporte regional desativado")
            entries = {}
    else:
        entries = {}
    by_job = {(e["source"], e["url"]): key for key, e in entries.items()}
    scoped = [job for job in jobs if job in by_job]
    ordinary = [job for job in jobs if job not in by_job]
    with ThreadPoolExecutor(max_workers=6) as pool:
        results.update(zip(ordinary, pool.map(lambda job: legacy_fetch(*job), ordinary)))
    failures = {}
    stopped = set()
    for job in scoped:
        source, _ = job
        if source in stopped:
            results[job] = None
            continue
        state, response = direct_fetch(entries[by_job[job]])
        results[job] = response if state == "ok" else None
        if state == "connect_failure":
            failures.setdefault(source, []).append(by_job[job])
        elif state != "ok":
            stopped.add(source)
            LOG.warning("Revalidação regional %s: acesso direto não elegível; sem rota alternativa", source)
        pause(1)
    secret = ""
    if any(source not in stopped for source in failures):
        try:
            secret = credential()
        except EvidenceError:
            LOG.warning("Autenticação regional não confirmada; preservando HOLD")
    if failures and not secret:
        LOG.warning("Revalidação regional não configurada; preservando HOLD por falha de conexão")
    for source, keys in failures.items():
        if source in stopped or not secret:
            continue
        try:
            received = regional_fetch(entries, keys, secret)
            # Strict response contract is checked by relay; don't accept extra identities.
            expected = {(entries[key]["source"], entries[key]["url"]) for key in keys}
            if set(received) != expected:
                raise EvidenceError("Escopo regional divergente")
            results.update(received)
            LOG.info("Revalidação regional %s: %d evidências transportadas; fingerprint local pendente", source, len(received))
        except (EvidenceError, OSError, ValueError, TypeError):
            LOG.warning("Revalidação regional %s indisponível; preservando HOLD", source)
    return results
