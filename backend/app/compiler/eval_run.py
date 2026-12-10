"""Run the 50-mandate eval against the real Gemini API: `make eval-compiler`.

    uv run python -m app.compiler.eval_run [--delay 6] [--only m01,m02]

Needs GEMINI_API_KEY in .env. The free tier allows only a few requests a minute, so calls are
spaced out (--delay seconds) and a rate-limited call is retried after a pause. Results go to
evals/results/<model>.json (every answer, for checking by hand) and a Markdown table is
printed for the README.
"""

import argparse
import asyncio
import json
import sys
from dataclasses import asdict
from pathlib import Path

import httpx

from app.compiler.llm import GeminiLLM, LLMUnavailable
from app.compiler.prompt import MerchantInfo
from app.compiler.scoring import ItemResult, Report, score
from app.compiler.service import CompileRejected, compile_mandate
from app.config import Settings

EVALS = Path(__file__).resolve().parents[2] / "evals"


def load() -> tuple[list[dict], list[MerchantInfo]]:
    mandates = [
        json.loads(line)
        for line in (EVALS / "mandates.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    merchants = [
        MerchantInfo(m["id"], m["name"], m["category"])
        for m in json.loads((EVALS / "merchants.json").read_text(encoding="utf-8"))
    ]
    return mandates, merchants


async def run_one(llm, case: dict, merchants: list[MerchantInfo]) -> ItemResult:
    item = ItemResult(
        id=case["id"],
        expected=case["expected"],
        got=None,
        assumed_expected=set(case.get("assumed", [])),
        not_enforced_min=case.get("not_enforced_min", 0),
    )
    for wait in (0, 30, 60):  # free-tier rate limits: back off and try again
        await asyncio.sleep(wait)
        try:
            result = await compile_mandate(llm, case["text"], merchants)
        except LLMUnavailable as exc:
            item.error = f"llm: {exc}"
            continue
        except CompileRejected as exc:
            item.error = f"rejected: {exc}"
            item.not_enforced_got = len(exc.not_enforced)
            return item
        item.error = None
        item.got = result.policy.to_json()
        item.first_try_valid = result.first_try_valid
        item.assumed_got = result.assumed
        item.not_enforced_got = len(result.not_enforced)
        return item
    return item


def pct(x: float | None) -> str:
    return "n/a" if x is None else f"{x:.0%}"


def table(report: Report, model: str) -> str:
    r = report
    return "\n".join(
        [
            f"| Policy Compiler eval ({r.n} mandates, `{model}`) | Result |",
            "|---|---|",
            f"| Exact match (whole policy, or correctly rejected) | {pct(r.exact)} |",
            f"| Field-level precision / recall / F1 | {r.precision:.2f} / {r.recall:.2f} / "
            f"{r.f1:.2f} |",
            f"| Valid on first try (no retry needed) | {pct(r.first_try_valid)} |",
            f"| Must-reject mandates rejected | {pct(r.correct_reject)} |",
            f"| Valid mandates wrongly rejected | {r.false_reject} |",
            f"| Assumed values flagged | {pct(r.assumed_recall)} |",
            f"| Unsupported clauses reported | {pct(r.not_enforced_ok)} |",
            f"| LLM errors (not counted as correct) | {r.llm_errors} |",
        ]
    )


async def main(delay: float, only: set[str] | None) -> int:
    settings = Settings()
    if not settings.gemini_api_key:
        print("GEMINI_API_KEY is not set (put it in .env).", file=sys.stderr)
        return 1
    mandates, merchants = load()
    if only:
        mandates = [m for m in mandates if m["id"] in only]
    items: list[ItemResult] = []
    async with httpx.AsyncClient(timeout=settings.gemini_timeout_s) as http:
        llm = GeminiLLM(
            http, settings.gemini_api_key, settings.gemini_model, settings.gemini_base_url
        )
        for i, case in enumerate(mandates):
            if i:
                await asyncio.sleep(delay)
            item = await run_one(llm, case, merchants)
            mark = "ok " if item.exact else "XX "
            print(f"{mark}{item.id} {item.error or ''}", flush=True)
            items.append(item)
    report = score(items)
    out = EVALS / "results" / f"{settings.gemini_model}.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(
        json.dumps(
            {
                "model": settings.gemini_model,
                "report": report.as_dict(),
                "items": [
                    asdict(it)
                    | {
                        "exact": it.exact,
                        "assumed_expected": sorted(it.assumed_expected),
                        "assumed_got": sorted(it.assumed_got),
                    }
                    for it in items
                ],
            },
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    print(table(report, settings.gemini_model))
    print(f"\nEvery answer: {out}")
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--delay", type=float, default=6.0)
    parser.add_argument("--only", default="")
    args = parser.parse_args()
    only = {x.strip() for x in args.only.split(",") if x.strip()} or None
    sys.exit(asyncio.run(main(args.delay, only)))
