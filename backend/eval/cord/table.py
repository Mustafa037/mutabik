"""Markdown results table built from ``eval/results/cord_<split>_<method>.json`` (never edited by hand).

Usage (from ``backend/``)::

    python -m eval.cord.table --split test
    python -m eval.cord.table --split test --out eval/results/CORD_test.md --readme ../docs/CORD_KIYASI.md

``--readme`` replaces the text between ``<!-- cord-table:start -->`` and ``<!-- cord-table:end -->``.
Only full runs are used (files from ``--limit`` runs end in ``_first<N>`` and are ignored).
"""

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Final, Optional

from eval.cord import SPLITS

RESULTS_DIR: Final[Path] = Path(__file__).resolve().parents[1] / "results"
METHOD_ORDER: Final[tuple[str, ...]] = ("A", "B", "C", "D", "B-open", "B-groq")
DESCRIPTIONS: Final[dict[str, str]] = {
    "A": "PaddleOCR + ayrıştırıcı, LLM yok",
    "B": "OCR metni → LLM",
    "C": "görsel → LLM",
    "D": "görsel + OCR metni → LLM",
    "B-open": "OCR metni → açık ağırlıklı LLM",
    "B-groq": "OCR metni → Groq üzerinde LLM",
}
START: Final[str] = "<!-- cord-table:start -->"
END: Final[str] = "<!-- cord-table:end -->"


def load_results(split: str, results_dir: Path = RESULTS_DIR) -> list[dict[str, Any]]:
    """Full-run result files of ``split`` in method order."""
    found = {}
    for path in results_dir.glob(f"cord_{split}_*.json"):
        if re.search(r"_first\d+$", path.stem):
            continue
        payload = json.loads(path.read_text(encoding="utf-8"))
        found[payload["method"]] = payload
    return [found[m] for m in METHOD_ORDER if m in found] + [p for m, p in found.items() if m not in METHOD_ORDER]


def _pct(value: Optional[float]) -> str:
    return "—" if value is None else f"{100 * value:.1f}%"


def _num(value: Optional[float], digits: int = 1) -> str:
    return "—" if value is None else f"{value:,.{digits}f}"


def render(results: list[dict[str, Any]], split: str) -> str:
    """Markdown table (plus notes) for ``results``."""
    if not results:
        return f"_Henüz tam CORD {split} sonucu yok: `python -m eval.cord --split {split}` çalıştırın._\n"
    lines = [
        "| Yöntem | Model | Toplam F1 | Kalem F1 | Doğru fiş | Şüpheli kesinlik / duyarlılık | Sessiz hata "
        "| sn / fiş | Token / fiş | $ / 1000 fiş* |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for payload in results:
        m = payload["metrics"]
        flag = m["suspicious"]
        tokens = (m["prompt_tokens_per_receipt"] or 0) + (m["output_tokens_per_receipt"] or 0)
        cost = m["cost_per_receipt_usd"]
        name = f"**{payload['method']}** {DESCRIPTIONS.get(payload['method'], '')}"
        if not payload["complete"]:
            name += f" (kısmi: {m['n']}/{payload['n_total']})"
        lines.append(
            "| "
            + " | ".join(
                [
                    name,
                    ", ".join(payload.get("models") or []) or "—",
                    _pct(m["totals"]["micro"]["f1"]),
                    _pct(m["items"]["f1"]) if m["items"] else "—",
                    _pct(m["accuracy"]),
                    f"{_pct(flag['precision'])} / {_pct(flag['recall'])}",
                    str(len(flag["silent_errors"])),
                    _num(m["seconds_per_receipt"]),
                    _num(tokens, 0) if tokens else "—",
                    _num(cost * 1000, 2) if cost is not None else "—",
                ]
            )
            + " |"
        )
    n = results[0]["n_total"]
    judged = results[0]["metrics"]["suspicious"]["judged"]
    lines += [
        "",
        f"CORD v2 `{split}` bölümü, {n} fiş. Her cevap aynı kurallarla denetlenir (aşağıdaki Kurallar bölümüne bakın); "
        "kuralı bozan cevap ihlallerle birlikte bir kez daha sorulur, yine bozuksa şüpheli işaretlenir.",
        "",
        f"- *Doğru fiş* ile *şüpheli kesinlik / duyarlılık*, etiketi kuralları kendisi geçen {judged} fişle hesaplanır. "
        "Toplam, vergi, servis, indirim ya da satır tutarları etiketten farklıysa fiş yanlış sayılır "
        "(kalem adları yalnızca Kalem F1'de puanlanır).",
        "- *Sessiz hata*: şüpheli işaretlenmeyen yanlış cevaplar.",
        "- *sn / fiş*: dizüstü CPU'da OCR süresi ile cevabı veren LLM çağrılarının gecikmesi "
        "(hız sınırı ve yeniden deneme beklemeleri hariç); ücretsiz katmanda gecikme yüke göre değişir.",
        "- \\* Token sayılarından hesaplanan ücretli katman karşılığı (`eval/cord/prices.json`); koşular ücretsiz "
        "katmanda yapıldı. A kalem çıkarmaz.",
    ]
    return "\n".join(lines) + "\n"


def update_readme(readme: Path, table: str) -> None:
    """Replace the marked block of ``readme`` with ``table``.

    Raises:
        ValueError: When the markers are missing.
    """
    text = readme.read_text(encoding="utf-8")
    if START not in text or END not in text:
        raise ValueError(f"{readme} has no {START} ... {END} block")
    head, rest = text.split(START, 1)
    _, tail = rest.split(END, 1)
    readme.write_text(f"{head}{START}\n{table}{END}{tail}", encoding="utf-8")


def main() -> None:
    """CLI entry point."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--split", choices=SPLITS, default="test")
    parser.add_argument("--results-dir", type=Path, default=RESULTS_DIR)
    parser.add_argument("--out", type=Path, help="also write the table to this file")
    parser.add_argument("--readme", type=Path, help="replace the cord-table block of this README")
    args = parser.parse_args()

    table = render(load_results(args.split, args.results_dir), args.split)
    if hasattr(sys.stdout, "reconfigure"):  # a cp1252 Windows console cannot print "→"
        sys.stdout.reconfigure(errors="replace")
    print(table)
    if args.out:
        args.out.write_text(table, encoding="utf-8")
    if args.readme:
        update_readme(args.readme, table)


if __name__ == "__main__":
    main()
