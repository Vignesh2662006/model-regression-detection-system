"""CLI entry point for the candidate runner."""
import argparse
import sys
from pathlib import Path

from app.candidate_runner.test_runner import run_candidate, save_report, to_markdown


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Build, run and test an external AI app in Docker.")
    p.add_argument("--build-context", required=True, help="Dir containing the external app's Dockerfile")
    p.add_argument("--dataset", required=True, help="Path to golden dataset JSON file")
    p.add_argument("--image-tag", default="customer-app:candidate")
    p.add_argument("--reports-dir", default="reports")
    p.add_argument("--health-timeout", type=float, default=30.0)
    p.add_argument("--min-match-rate", type=float, default=1.0,
                   help="Fail (exit 1) if fewer than this fraction of answers match expected_answer")
    p.add_argument("--summary-file", default=None, help="Write a Markdown summary here (for CI)")
    args = p.parse_args(argv)

    report = run_candidate(args.build_context, args.dataset, args.image_tag,
                           health_timeout=args.health_timeout)
    path = save_report(report, args.reports_dir)
    if args.summary_file:
        Path(args.summary_file).parent.mkdir(parents=True, exist_ok=True)
        Path(args.summary_file).write_text(to_markdown(report, args.min_match_rate), encoding="utf-8")

    if report.status == "infra_error":
        print(f"INFRA ERROR: {report.infra_error}")
        if report.container_logs_tail:
            print("--- container logs ---\n" + report.container_logs_tail)
    else:
        for r in report.results:
            flag = "" if r.matches_expected in (None, True) else "  <-- DIFFERS FROM EXPECTED"
            print(f"[{r.status:>18}] {r.test_id}: {r.answer or r.error}{flag}")
    rate = "n/a" if report.match_rate is None else f"{report.match_rate:.0%}"
    print(f"\n{report.ok}/{report.total} contract-ok, match rate {rate} "
          f"(required {args.min_match_rate:.0%}). Report: {path}")
    return 0 if report.passes_gate(args.min_match_rate) else 1


if __name__ == "__main__":
    sys.exit(main())
