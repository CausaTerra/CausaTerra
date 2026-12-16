"""
Export CausaTerra's development history to docs/DEVELOPMENT_HISTORY.csv.

One row per commit on the current branch (oldest first), built only from `git` and the
GitHub API (via `gh`); nothing is typed by hand and nothing is estimated. It is read-only:
it never changes the repository or its history.

Columns
  sha, parent_shas                 commit lineage (never rewritten on main)
  author_date_utc                  when the change was authored   -> candidate t_event
  commit_date_utc                  when the commit object was made
  ci_first_run_created_utc         when GitHub first started CI for this sha (the push) -> candidate t_capture
  push_event_utc                   GitHub push event time for this sha, when the events feed still has it
  capture_lag_hours                ci_first_run_created_utc - author_date_utc (hours)
  ci_runs, ci_first_conclusion,    CI runs for the sha, the first run's result, and the latest completed
  ci_latest_conclusion,            result with its run id, so "done" claims can be checked against CI
  ci_latest_run_id
  tags, release_published_utc      tags on the sha and, if a GitHub release exists, when it was published
  files_changed, insertions,       from `git show --shortstat`
  deletions
  subject, message                 the commit message as written

Usage (from the repo root; uses `gh` when authenticated, else the public GitHub REST API):
    python scripts/export_dev_history.py [--repo OWNER/NAME]
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import subprocess
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "docs" / "DEVELOPMENT_HISTORY.csv"
SEP, REC = "\x1f", "\x1e"


def run(*cmd: str) -> str:
    return subprocess.run(cmd, cwd=ROOT, check=True, capture_output=True, text=True, encoding="utf-8").stdout


def utc(iso: str | None) -> str:
    """Normalise an ISO-8601 timestamp (any offset, or trailing Z) to UTC `YYYY-MM-DDTHH:MM:SSZ`."""
    if not iso:
        return ""
    dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def repo_slug() -> str:
    url = run("git", "remote", "get-url", "origin").strip()
    m = re.search(r"github\.com[:/](.+?)(?:\.git)?$", url)
    if not m:
        sys.exit(f"cannot derive OWNER/NAME from origin {url!r}; pass --repo")
    return m.group(1)


def _http_api(path: str) -> list:
    """Fetch all pages of a public GitHub REST API endpoint using Link pagination."""
    url: str | None = f"https://api.github.com/{path.lstrip('/')}"
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "causaterra-export-dev-history",
    }
    pages: list = []
    while url:
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=30) as resp:
            pages.append(json.loads(resp.read().decode("utf-8")))
            link = resp.headers.get("Link", "")
        nxt = re.search(r'<([^>]+)>;\s*rel="next"', link)
        url = nxt.group(1) if nxt else None
    return pages


def gh_api(path: str) -> list:
    """All pages of a GitHub API list endpoint; list-valued pages are flattened, object pages kept whole."""
    try:
        pages = json.loads(run("gh", "api", "--paginate", "--slurp", path))
    except (FileNotFoundError, subprocess.CalledProcessError):
        pages = _http_api(path)
    if pages and isinstance(pages[0], list):
        return [item for page in pages for item in page]
    return pages


def commits() -> list[dict]:
    fmt = SEP.join(["%H", "%P", "%aI", "%cI", "%an", "%s", "%B"]) + REC
    rows = []
    for rec in run("git", "log", "--reverse", f"--format={fmt}").split(REC):
        rec = rec.strip("\n")
        if not rec:
            continue
        sha, parents, a, c, author, subject, body = rec.split(SEP, 6)
        rows.append(
            {
                "sha": sha,
                "parent_shas": parents,
                "author_date_utc": utc(a),
                "commit_date_utc": utc(c),
                "author": author,
                "subject": subject,
                "message": body.strip(),
            }
        )
    return rows


def shortstats() -> dict[str, tuple[int, int, int]]:
    stats: dict[str, tuple[int, int, int]] = {}
    sha = None
    for line in run("git", "log", "--format=%x00%H", "--shortstat").splitlines():
        if line.startswith("\x00"):
            sha = line[1:]
            stats[sha] = (0, 0, 0)
        elif sha and "changed" in line:
            f = re.search(r"(\d+) file", line)
            i = re.search(r"(\d+) insertion", line)
            d = re.search(r"(\d+) deletion", line)
            stats[sha] = tuple(int(x.group(1)) if x else 0 for x in (f, i, d))  # type: ignore[assignment]
    return stats


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--repo", default=None, help="OWNER/NAME (default: from the origin remote)")
    args = ap.parse_args()
    repo = args.repo or repo_slug()

    runs = []
    for page in gh_api(f"repos/{repo}/actions/runs?per_page=100"):
        runs.extend(page["workflow_runs"] if isinstance(page, dict) else [page])
    by_sha: dict[str, list[dict]] = {}
    for r in runs:
        by_sha.setdefault(r["head_sha"], []).append(r)

    tags: dict[str, list[str]] = {}
    for line in run("git", "tag", "--list", "--format=%(refname:short) %(*objectname) %(objectname)").splitlines():
        name, peeled, direct = (line.split() + ["", ""])[:3]
        tags.setdefault(peeled or direct, []).append(name)

    releases = {}
    for rel in gh_api(f"repos/{repo}/releases?per_page=100"):
        releases[rel["tag_name"]] = utc(rel.get("published_at"))

    pushes: dict[str, str] = {}
    try:
        for ev in gh_api(f"repos/{repo}/events?per_page=100"):
            if ev.get("type") == "PushEvent":
                pushes.setdefault(ev["payload"].get("head", ""), utc(ev["created_at"]))
    except (subprocess.CalledProcessError, urllib.error.URLError, OSError):
        pass  # the events feed is short-lived and optional

    stats = shortstats()
    rows = []
    for c in commits():
        rs = sorted(by_sha.get(c["sha"], []), key=lambda r: r["created_at"])
        done = [r for r in rs if r.get("conclusion")]
        first, last = (rs[0] if rs else None), (done[-1] if done else None)
        a = datetime.fromisoformat(c["author_date_utc"].replace("Z", "+00:00"))
        lag = ""
        if first:
            cap = datetime.fromisoformat(utc(first["created_at"]).replace("Z", "+00:00"))
            lag = f"{(cap - a).total_seconds() / 3600:.2f}"
        t = sorted(tags.get(c["sha"], []))
        f_, i_, d_ = stats.get(c["sha"], (0, 0, 0))
        rows.append(
            {
                **{k: c[k] for k in ("sha", "parent_shas", "author_date_utc", "commit_date_utc")},
                "ci_first_run_created_utc": utc(first["created_at"]) if first else "",
                "push_event_utc": pushes.get(c["sha"], ""),
                "capture_lag_hours": lag,
                "ci_runs": len(rs),
                "ci_first_conclusion": (first or {}).get("conclusion") or ("in_progress" if first else ""),
                "ci_latest_conclusion": (last or {}).get("conclusion") or "",
                "ci_latest_run_id": (last or {}).get("id", ""),
                "tags": " ".join(t),
                "release_published_utc": " ".join(releases[x] for x in t if x in releases),
                "files_changed": f_,
                "insertions": i_,
                "deletions": d_,
                "subject": c["subject"],
                "message": c["message"],
            }
        )

    OUT.parent.mkdir(parents=True, exist_ok=True)
    with OUT.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]), lineterminator="\n")
        w.writeheader()
        w.writerows(rows)
    red = sum(1 for r in rows if r["ci_latest_conclusion"] == "failure")
    print(f"wrote {len(rows)} commits to {OUT.relative_to(ROOT)} ({red} whose latest CI conclusion is failure)")


if __name__ == "__main__":
    main()
