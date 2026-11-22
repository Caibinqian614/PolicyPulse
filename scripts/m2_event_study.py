"""Recompute V0 M2 offline from the active M1 market snapshot."""

import argparse
import json

from src.services.event_study_run import INDUSTRIES, run_active_study


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--industry", action="append", choices=INDUSTRIES, help="may be supplied more than once")
    args = parser.parse_args()

    try:
        folder, result = run_active_study(args.industry)
    except (OSError, ValueError, KeyError) as error:
        parser.exit(1, f"M2 运行失败：{error}\n")

    print(json.dumps({
        "run_id": result["run_id"],
        "status": result["status"],
        "output_path": str(folder),
        "inputs": result["inputs"],
        "industries": result["industries"],
    }, ensure_ascii=False, indent=2))
    if result["status"] != "complete":
        parser.exit(2, "部分或全部行业未完成事件研究，请查看 summary.json。\n")


if __name__ == "__main__":
    main()
