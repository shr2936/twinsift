"""Plain-data view of an analysis (used by the UI and JSON report) and the HTML report."""
from __future__ import annotations

import html

from .group import Analysis


def as_dict(analysis: Analysis) -> dict:
    result = analysis.result
    groups = [{
        "id": g.id, "kind": g.kind, "category": g.category, "keeper": g.keeper, "reason": g.reason,
        "reclaimable": g.reclaimable,
        "members": [{
            "id": m.file.id, "path": m.file.path, "rel": m.file.rel, "size": m.file.size,
            "modified": m.file.mtime_ns // 1_000_000_000, "relation": m.relation,
            "flags": m.flags, "suggested": m.suggested, "twin_of": m.twin_of, "sha": m.file.sha,
            "width": m.file.image.width if m.file.image else None,
            "height": m.file.image.height if m.file.image else None,
        } for m in g.members],
    } for g in analysis.groups]
    return {
        "roots": result.roots,
        "scanned": len(result.files),
        "skipped": result.skipped,
        "cache_hits": result.cache_hits,
        "reclaimable": sum(g["reclaimable"] for g in groups),
        "ignored": analysis.ignored,
        "groups": groups,
        "name_clashes": [[r.path for r in group] for group in analysis.name_clashes],
        "folder_twins": analysis.folder_twins,
    }


def human_size(count: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if count < 1024 or unit == "GB":
            return f"{count:.0f} {unit}" if unit == "B" else f"{count:.1f} {unit}"
        count /= 1024


def to_html(data: dict) -> str:
    """A self-contained report: no scripts, no external resources."""
    esc = html.escape
    sections = []
    for group in data["groups"]:
        rows = "".join(
            f"<tr><td>{'keep' if m['id'] == group['keeper'] else 'suggest remove' if m['suggested'] else 'review'}</td>"
            f"<td>{esc(m['path'])}</td><td>{esc(m['relation'])}</td><td>{esc(', '.join(m['flags']))}</td>"
            f"<td>{human_size(m['size'])}</td></tr>" for m in group["members"])
        sections.append(f"<h2>{esc(group['kind'])} &middot; {esc(group['category'])}</h2>"
                        f"<p>{esc(group['reason'])}</p><table><tr><th>Action</th><th>File</th>"
                        f"<th>Relation</th><th>Flags</th><th>Size</th></tr>{rows}</table>")
    return (
        "<!doctype html><meta charset='utf-8'><title>Twinsift report</title>"
        "<meta http-equiv='Content-Security-Policy' content=\"default-src 'none'; style-src 'unsafe-inline'\">"
        "<style>body{font:14px system-ui;max-width:1100px;margin:2em auto;padding:0 1em}"
        "table{border-collapse:collapse;width:100%}td,th{border-bottom:1px solid #ccc;padding:4px 8px;"
        "text-align:left;word-break:break-all}</style>"
        f"<h1>Twinsift report</h1><p>{data['scanned']} files scanned in {esc('; '.join(data['roots']))}. "
        f"{len(data['groups'])} groups, {human_size(data['reclaimable'])} safely reclaimable. "
        "Nothing has been moved by this report.</p>" + "".join(sections))
