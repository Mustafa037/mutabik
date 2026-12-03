"""How often do CORD's own gold labels pass the item rules?

Usage (from ``backend/``)::

    python -m eval.cord.rules_report                       # validation + test
    python -m eval.cord.rules_report --out eval/results/cord_rules_gold.md

If even human labels break a rule, a model that breaks it is not necessarily wrong. This report
shows how strict the rules can be before they flag correct receipts, per violation type and for
the rule variants that led to the CORD setting (:func:`eval.cord.cord_rules`).
"""

import argparse
from collections import Counter
from pathlib import Path
from typing import Sequence

from app.services.item_rules import DEFAULT_TOLERANCE, ViolationKind, check_receipt
from eval.cord import ROUNDING_UNITS, SPLITS, cord_rules
from eval.cord.loader import CordSample, load_split


def _pct(part: int, whole: int) -> str:
    """``12, 40`` -> ``30.0%``."""
    return f"{100 * part / whole:.1f}%" if whole else "-"


def render(samples: Sequence[CordSample], splits: Sequence[str]) -> str:
    """Markdown report for ``samples``."""
    n = len(samples)
    results = {(s.split, s.id): cord_rules(s.receipt) for s in samples}
    passed = sum(1 for violations in results.values() if not violations)
    units = "/".join(f"{unit.normalize():f}" for unit in ROUNDING_UNITS)
    lines = [
        f"# CORD v2 gold labels vs. item rules ({' + '.join(splits)}, {n} receipts)",
        "",
        f"**{_pct(passed, n)} of CORD gold labels pass the rules** ({passed}/{n}; tolerance {DEFAULT_TOLERANCE}, "
        f"tax-included receipts and cash rounding to {units} IDR accepted).",
        "",
        "| Split | Pass |",
        "|---|---|",
    ]
    for split in splits:
        part = [s for s in samples if s.split == split]
        ok = sum(1 for s in part if not results[(s.split, s.id)])
        lines.append(f"| {split} | {_pct(ok, len(part))} ({ok}/{len(part)}) |")

    kinds: Counter[str] = Counter()
    for violations in results.values():
        kinds.update({violation.kind.value for violation in violations})
    lines += ["", "## Receipts per violation type", "", "| Violation | Receipts |", "|---|---|"]
    for kind in ViolationKind:
        lines.append(f"| `{kind.value}` | {kinds.get(kind.value, 0)} |")

    variants = [
        (f"Formula only: sum - discount + service + tax (tolerance {DEFAULT_TOLERANCE})", False, ()),
        ("+ tax-included form accepted", True, ()),
        (f"+ cash rounding to {units} IDR (CORD setting)", True, ROUNDING_UNITS),
    ]
    lines += ["", "## Rule variants", "", "| Variant | Gold labels passing |", "|---|---|"]
    for label, tax_included, rounding in variants:
        ok = sum(
            1
            for s in samples
            if not check_receipt(s.receipt, allow_tax_included=tax_included, rounding_units=rounding)
        )
        lines.append(f"| {label} | {_pct(ok, n)} ({ok}/{n}) |")

    failing = [(s, results[(s.split, s.id)]) for s in samples if results[(s.split, s.id)]]
    if failing:
        lines += ["", "## Failing gold labels", ""]
        for sample, violations in failing:
            text = " ".join(f"[{v.kind.value}] {v.message}" for v in violations)
            lines.append(f"- `{sample.split}/{sample.id}`: {text}")
    return "\n".join(lines) + "\n"


def main() -> None:
    """CLI entry point."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--split", nargs="+", choices=SPLITS, default=list(SPLITS))
    parser.add_argument("--out", type=Path, help="also write the Markdown report here")
    args = parser.parse_args()

    samples = [sample for split in args.split for sample in load_split(split)]
    report = render(samples, args.split)
    print(report)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(report, encoding="utf-8")


if __name__ == "__main__":
    main()
