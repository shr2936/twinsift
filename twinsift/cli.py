"""Command line: scan, clean (dry run unless --apply), undo, batches, serve."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import engine, quarantine, safety
from .report import as_dict, human_size, to_html


def _progress(stage: str, done: int, total: int) -> None:
    print(f"\r{stage}: {done}{f'/{total}' if total else ''}      ", end="", file=sys.stderr, flush=True)


def _analyse(args) -> "engine.Analysis":
    analysis = engine.run(args.folders, args.prefer, progress=_progress)
    print(file=sys.stderr)
    return analysis


def _print_summary(data: dict, verbose: bool) -> None:
    print(f"{data['scanned']} files scanned, {len(data['groups'])} duplicate groups, "
          f"{human_size(data['reclaimable'])} safely reclaimable.")
    for group in data["groups"] if verbose else []:
        print(f"\n[{group['category']} {group['kind']}] {group['reason']}")
        for member in group["members"]:
            mark = ("KEEP  " if member["id"] == group["keeper"]
                    else "REMOVE" if member["suggested"] else "review")
            flags = f"  <{', '.join(member['flags'])}>" if member["flags"] else ""
            print(f"  {mark} {member['path']}  ({member['relation']}){flags}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="twinsift", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("scan", "clean"):
        sub = commands.add_parser(name)
        sub.add_argument("folders", nargs="+", help="folders to scan (there is no default)")
        sub.add_argument("--prefer", action="append", default=[], help="prefer to keep files here")
        sub.add_argument("--json", type=Path, help="write a JSON report")
        sub.add_argument("--html", type=Path, help="write an HTML report")
        if name == "clean":
            sub.add_argument("--apply", action="store_true",
                             help="move the suggested exact copies to quarantine")
    commands.add_parser("batches", help="list quarantine batches")
    commands.add_parser("undo", help="restore a batch").add_argument("batch")
    serve = commands.add_parser("serve", help="start the web UI")
    serve.add_argument("--port", type=int, default=8180)
    serve.add_argument("--no-browser", action="store_true")
    args = parser.parse_args(argv)

    try:
        if args.command == "serve":
            from .server import serve as run_server

            run_server(args.port, not args.no_browser)
        elif args.command == "batches":
            for batch in quarantine.list_batches():
                moved = sum(e["status"] == "moved" for e in batch["entries"])
                print(f"{batch['id']}  {batch['created']}  {moved} file(s) in quarantine")
        elif args.command == "undo":
            report = quarantine.undo(args.batch)
            print(f"Restored {len(report['restored'])}, restored under a new name "
                  f"{len(report['renamed'])}.")
            for problem in report["problems"]:
                print(f"  ! {problem['path']}: {problem['reason']}")
            return 1 if report["problems"] else 0
        else:
            analysis = _analyse(args)
            data = as_dict(analysis)
            _print_summary(data, verbose=True)
            if args.json:
                args.json.write_text(json.dumps(data, indent=1), encoding="utf-8")
            if args.html:
                args.html.write_text(to_html(data), encoding="utf-8")
            if args.command == "clean":
                ids = {m["id"] for g in data["groups"] for m in g["members"] if m["suggested"]}
                if not args.apply:
                    print(f"\nDry run: {len(ids)} file(s) would be moved to quarantine. "
                          "Add --apply to do it. Nothing was changed.")
                elif ids:
                    journal = quarantine.quarantine(analysis, ids)
                    moved = sum(e["status"] == "moved" for e in journal["entries"])
                    print(f"\nMoved {moved} file(s). Undo with: twinsift undo {journal['id']}")
                    for item in journal["skipped"]:
                        print(f"  skipped {item['original']}: {item['reason']}")
    except (safety.UnsafePath, quarantine.Refused, FileNotFoundError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
