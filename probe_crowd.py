import sys, json
sys.path.insert(0, ".")
from vesper.evidence_crowd import CrowdSource
from vesper.evidence import build_evidence

src = CrowdSource()
sec, rep = src.fetch(["SPY", "NVDA", "ZZZZ"])
print("report:", rep.name, "ok:", rep.ok, "as_of:", rep.as_of, "stale:", rep.stale, "detail:", (rep.detail or "")[:120])
print("keys:", list(sec.keys()))
for k in ("SPY", "NVDA", "ZZZZ"):
    row = sec["symbols"].get(k, {})
    print(k, "hot:", row.get("hot"), "sent:", {kk: row.get("sentiment", {}).get(kk) for kk in ("n_posts","net_score","confidence")})
print("size:", len(json.dumps(sec)))
