"""Manual read-only transport/fingerprint smoke check. No catalog writes or publication."""
import os

from src.services.editorial_release import fingerprint, read_releases
from src.services.regional_editorial import EvidenceError, read_manifest, relay


def main():
    try:
        entries = read_manifest()
        rules = read_releases()
        approvals = {}
        for rule in rules.values():
            if rule.get("decisao") == "APROVADO":
                for e in rule.get("evidencias", []):
                    approvals.setdefault((rule["fonte"], e["url"]), set()).add((e["sha256"], e.get("ancora")))
        for e in entries.values():
            if len(approvals.get((e["source"], e["url"]), ())) != 1:
                raise EvidenceError("Evidência não vinculada a aprovação inequívoca")
        responses = relay(entries, list(entries), os.environ.get("REGIONAL_PROBE_BYPASS_SECRET", ""))
        ok = 0
        for identity, response in responses.items():
            expected, anchor = next(iter(approvals[identity]))
            ok += fingerprint(identity[0], response, anchor) == expected
        print(f"Revalidação documental somente leitura: {ok}/{len(entries)} fingerprints coincidentes.")
        return int(ok != len(entries))
    except (EvidenceError, ValueError, OSError, KeyError, TypeError):
        print("::error::Revalidação documental regional indisponível; sem alterações no catálogo.")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
