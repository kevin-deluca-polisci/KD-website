#!/usr/bin/env python3
"""Build the collaborator version of the U.S. Election Forecast Archive from LOCAL copies.

Version 1.0: the whole 2026 cycle through Election Day (2026-11-03). Unlike
update_collaborator_copy.sh, which downloads from GitHub, this reads the local
clone of the private archive and the KD-website repo, so it can be run before
either is pushed. Anything dated after the cutoff is dropped, as a safeguard,
even if it is still in the source folders.

Run from the KD-website repo, in steps (each step is safe to repeat):

    python3 forecast/collab/build_collaborator_copy_local.py tables
    python3 forecast/collab/build_collaborator_copy_local.py raw            # all sources
    python3 forecast/collab/build_collaborator_copy_local.py raw kalshi     # or some
    python3 forecast/collab/build_collaborator_copy_local.py rawlist
    python3 forecast/collab/build_collaborator_copy_local.py check

Paths can be changed with --private (the plsc2219-raw clone) and --dest (the
shared ForecastDataArchive folder).

  tables   writes the processed tables, README.md, DATA_USE.md, version.txt and
           files.csv to <dest>/current/ (replacing the top-level files only) and
           a dated zip of them to <dest>/snapshots/.
  raw      copies raw/<source>/<date>/ for every shareable source, dates up to
           the cutoff, with rsync (only what changed). Sources whose terms do not
           allow sharing are never copied. Nothing in the copy is deleted; the
           `check` step reports anything that should not be there.
  rawlist  writes raw_files.csv (path, bytes, SHA-256 of every raw file). Hashes
           from the previous raw_files.csv are reused when path and size match,
           so only new files are read.
  check    confirms nothing in the copy is dated after the cutoff.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

VERSION = "1.0"
CUTOFF = "2026-11-03"          # Election Day; the last capture was 22:18 UTC, before polls closed
CYCLE = "2026"
EXCLUDE = ["cook_pvi", "cook_state_pvi", "dra", "grant_williams"]  # terms do not allow sharing

REPO = Path(__file__).resolve().parents[2]
HOME = Path.home()
DEFAULT_PRIVATE = HOME / "Documents/Claude/nondropbox data/plsc2219-raw"
DEFAULT_DEST = HOME / "Library/CloudStorage/Dropbox/Yale/ElectionData/ForecastDataArchive"


def dated_ok(name: str) -> bool:
    """False for a folder or file name that starts with a date after the cutoff."""
    head = name[:10]
    return not (len(head) == 10 and head[:4].isdigit() and head[4] == "-" and head > CUTOFF)


def copy_table(src: Path, dst: Path, date_col: int = 0) -> tuple[int, int]:
    """Copy a CSV, dropping rows whose first column is a date after the cutoff."""
    kept = dropped = 0
    with src.open(encoding="utf-8", newline="") as fi, dst.open("w", encoding="utf-8", newline="") as fo:
        r, w = csv.reader(fi), csv.writer(fo, lineterminator="\n")
        w.writerow(next(r))
        for row in r:
            if row and len(row[date_col]) >= 10 and row[date_col][:10] > CUTOFF:
                dropped += 1
                continue
            w.writerow(row)
            kept += 1
    return kept, dropped


def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def put(src: Path, dst: Path, tries: int = 6) -> None:
    """Copy into a synced folder: write a temporary file beside the target, then rename it
    over the target. Retries when Dropbox holds a lock on the file (errno 35)."""
    import time
    tmp = dst.with_name(dst.name + ".partial")
    for i in range(tries):
        try:
            shutil.copyfile(src, tmp)
            os.replace(tmp, dst)
            return
        except OSError as e:
            if i == tries - 1:
                raise
            print(f"  {dst.name}: {e.strerror}, retrying")
            time.sleep(5 * (i + 1))


def step_tables(priv: Path, dest: Path) -> None:
    pending = priv / CYCLE / "model_private" / "pending"
    public = REPO / "forecast" / "archive" / CYCLE
    docs = REPO / "forecast" / "collab"
    sources = {
        "forecasts_by_source.csv": pending / "forecasts_by_source_all.csv",
        "category_averages.csv": pending / "category_averages_full.csv",
        "ratings.csv": pending / "ratings.csv",
        "timeline.csv": public / "timeline.csv",
        "approval.csv": public / "approval.csv",
    }
    missing = [str(p) for p in sources.values() if not p.exists()]
    if missing:
        sys.exit("Missing, nothing changed:\n  " + "\n  ".join(missing))
    cur, snaps = dest / "current", dest / "snapshots"
    stage = Path(tempfile.mkdtemp(prefix="forecast-archive-"))   # outside the shared folder
    latest = ""
    for name, src in sources.items():
        kept, dropped = copy_table(src, stage / name)
        print(f"  {name:26s} {kept:>8,} rows" + (f"  ({dropped:,} after {CUTOFF} dropped)" if dropped else ""))
        if name == "timeline.csv":
            with (stage / name).open() as fh:
                next(fh)
                latest = max(line[:10] for line in fh)
    shutil.copy2(docs / "README_COLLABORATORS.md", stage / "README.md")
    shutil.copy2(docs / "DATA_USE.md", stage / "DATA_USE.md")
    day = dt.date.today().isoformat()
    (stage / "version.txt").write_text(
        "U.S. Election Forecast Archive: 2026 Midterm Elections\n"
        f"Version {VERSION} (for collaborators only)\n"
        f"Built: {day}\n"
        f"Coverage: through Election Day, {CUTOFF} (nothing dated after it is included)\n"
        f"Latest data date: {latest}\n"
        f"Built from local copies of the public (KD-website) and private (plsc2219-raw) archives\n"
        f"Sources not included in raw/: {' '.join(EXCLUDE)}\n")
    with (stage / "files.csv").open("w", newline="") as fo:
        w = csv.writer(fo, lineterminator="\n")
        w.writerow(["file", "rows", "bytes", "sha256"])
        for p in sorted(stage.glob("*.csv")):
            if p.name == "files.csv":
                continue
            with p.open("rb") as fh:
                rows = sum(1 for _ in fh) - 1
            w.writerow([p.name, rows, p.stat().st_size, sha256(p)])
    cur.mkdir(parents=True, exist_ok=True)
    snaps.mkdir(parents=True, exist_ok=True)
    # Overwrite the top-level files by name; raw/ and anything else in current/ are left alone.
    for p in stage.iterdir():
        put(p, cur / p.name)
    z = snaps / f"forecast-archive-v{VERSION}-{day}.zip"
    with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED) as zf:
        for p in sorted(stage.iterdir()):
            zf.write(p, p.name)
    shutil.rmtree(stage)
    print(f"  tables written to {cur}\n  snapshot {z.name}\n  latest data date {latest}")


def step_raw(priv: Path, dest: Path, only: list[str]) -> None:
    src_root, dst_root = priv / CYCLE / "raw", dest / "current" / "raw"
    dst_root.mkdir(parents=True, exist_ok=True)
    for ex in EXCLUDE:                            # never shared
        if (dst_root / ex).exists():
            print(f"  WARNING: excluded source {ex} is in the copy; remove raw/{ex} by hand")
    sources = sorted(p.name for p in src_root.iterdir() if p.is_dir() and p.name not in EXCLUDE)
    for s in (only or sources):
        if s in EXCLUDE or s not in sources:
            print(f"  skip {s}")
            continue
        # dates up to the cutoff only, even if later ones are still in the source folder
        late = [d.name for d in (src_root / s).iterdir() if not dated_ok(d.name)]
        # no --delete: the raw archive only grows, and this copy never deletes files
        args = ["rsync", "-a", "--exclude", ".DS_Store"] + [a for d in late for a in ("--exclude", f"/{d}")]
        subprocess.run(args + [f"{src_root / s}/", f"{dst_root / s}/"], check=True)
        n = len(list((dst_root / s).iterdir()))
        print(f"  {s:18s} {n:4d} dated folders" + (f"  ({len(late)} after {CUTOFF} skipped)" if late else ""))
    for p in dst_root.iterdir():
        if p.is_dir() and p.name not in sources:
            print(f"  note: raw/{p.name} is in the copy but not in the archive")


def step_rawlist(dest: Path) -> None:
    root, out = dest / "current" / "raw", dest / "current" / "raw_files.csv"
    old = {}
    if out.exists():
        with out.open() as fh:
            for r in csv.DictReader(fh):
                old[(r["path"], r["bytes"])] = r["sha256"]
    new = reused = 0
    tmp = out.with_suffix(".tmp")
    with tmp.open("w", newline="") as fo:
        w = csv.writer(fo, lineterminator="\n")
        w.writerow(["path", "bytes", "sha256"])
        for d, _dirs, files in sorted(os.walk(root)):
            _dirs.sort()
            for name in sorted(files):
                if name.startswith("."):
                    continue
                p = Path(d) / name
                rel, size = str(p.relative_to(root)), str(p.stat().st_size)
                h = old.get((rel, size))
                if h:
                    reused += 1
                else:
                    h = sha256(p)
                    new += 1
                w.writerow([rel, size, h])
    tmp.replace(out)
    print(f"  raw_files.csv: {reused + new:,} files ({new:,} hashed, {reused:,} reused)")


def step_check(dest: Path) -> None:
    cur, bad = dest / "current", []
    for s in (cur / "raw").iterdir() if (cur / "raw").exists() else []:
        if s.is_dir():
            bad += [f"raw/{s.name}/{d.name}" for d in s.iterdir() if not dated_ok(d.name)]
        if s.name in EXCLUDE:
            bad.append(f"raw/{s.name} (excluded source)")
    for t in ["forecasts_by_source.csv", "category_averages.csv", "ratings.csv", "timeline.csv", "approval.csv"]:
        with (cur / t).open() as fh:
            next(fh)
            late = sum(1 for line in fh if line[:10] > CUTOFF and line[:4].isdigit())
        if late:
            bad.append(f"{t}: {late} rows after {CUTOFF}")
    print("  OK: nothing after the cutoff, no excluded sources" if not bad else "  PROBLEMS:\n    " + "\n    ".join(bad[:50]))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("step", choices=["tables", "raw", "rawlist", "check"])
    ap.add_argument("sources", nargs="*", help="for `raw`: only these sources")
    ap.add_argument("--private", type=Path, default=DEFAULT_PRIVATE)
    ap.add_argument("--dest", type=Path, default=DEFAULT_DEST)
    a = ap.parse_args()
    {"tables": lambda: step_tables(a.private, a.dest),
     "raw": lambda: step_raw(a.private, a.dest, a.sources),
     "rawlist": lambda: step_rawlist(a.dest),
     "check": lambda: step_check(a.dest)}[a.step]()


if __name__ == "__main__":
    main()
