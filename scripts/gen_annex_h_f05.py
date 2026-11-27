"""Write (or --check) the IEEE 80 Annex H Grid 2 and 3 HIFREQ studies the earthing app ships.

    python scripts/gen_annex_h_f05.py          # write apps/extension/engineering/earthing/benchmarks/
    python scripts/gen_annex_h_f05.py --check  # exit 1 if a shipped file differs from the writer's

They come from apps/extension/engineering/earthing/site_conformance.py::annex_h_f05,
through the same HIFREQ writer every built study uses (plan earthing-cdegs-compliance C7).
"""
import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
OUT = ROOT / "apps" / "extension" / "engineering" / "earthing" / "benchmarks"
FILES = {"HI_RS_AnnexH_G2.F05": False, "HI_RS_AnnexH_G3.F05": True}


def main() -> int:
    from apps.extension.engineering.earthing.site_conformance import annex_h_f05

    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args()
    stale = []
    for name, two_layer in FILES.items():
        raw = annex_h_f05(two_layer).encode("ascii")
        path = OUT / name
        if args.check:
            if not path.exists() or path.read_bytes() != raw:
                stale.append(name)
        else:
            OUT.mkdir(parents=True, exist_ok=True)
            path.write_bytes(raw)
            print(f"wrote {path.relative_to(ROOT)} ({len(raw)} bytes)")
    if stale:
        print("stale: " + ", ".join(stale) + " — run python scripts/gen_annex_h_f05.py")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
