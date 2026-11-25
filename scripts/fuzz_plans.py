"""Full mutation-fuzz run of validate(): uv run python scripts/fuzz_plans.py [N] [SEED]"""
import json
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tests"))
from test_fuzz_plans import minimize, run  # noqa: E402

n, seed = int(sys.argv[1]) if len(sys.argv) > 1 else 6000, int(sys.argv[2]) if len(sys.argv) > 2 else 20240601
r = run(seed, n)
print(f"total={r['total']} oracle_safe={r['oracle_safe']} validator_accepted={r['accepted']} "
      f"FALSE_ACCEPTS={len(r['false_accepts'])} false_rejects={r['false_rejects']}")
groups = defaultdict(list)
for ops, p, why in r["false_accepts"]:
    m = minimize(ops)
    groups[" + ".join(sorted(o["t"] for o in m))].append((m, why))
for k, v in sorted(groups.items(), key=lambda kv: -len(kv[1])):
    print(f"\n## {k}: {len(v)}  oracle reasons: {sorted({w for _, ws in v for w in ws})}")
    for m, why in sorted(v, key=lambda x: len(json.dumps(x[0])))[:3]:
        print("  ", json.dumps(m), why)
