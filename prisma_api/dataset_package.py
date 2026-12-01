"""
Bring your own dataset folder to the PrISMa platform as one zip.

You keep your files exactly as they are and add one file to the folder,
``prisma_manifest.yaml``, saying what each file is and where it goes on the
platform. prisma_api knows the package format but nothing about the
platform's tables: it asks the server which targets (tables) exist and what
fields they take (``prisma-dataset targets``), and the server, which checks
every package in full, is the authority on whether one applies.

    validate(root)               -> path, column and id problems found locally
    pack(root, out=...)          -> zip of the manifest, the files it reads and a
                                    listing of the whole folder
    upload(zip, local_dev=...)   -> the server's report (a dry run unless dry_run=False)

Command line, from your dataset folder::

    prisma-dataset guide                       # the manifest format
    prisma-dataset install-skill .             # a Claude Code skill that builds the manifest and sends the data
    prisma-dataset targets --prod              # what the platform can store, with fields and units
    prisma-dataset tree . --prod --dataset <slug>   # send the folder structure; tick files on the platform
    prisma-dataset ticked . --prod --dataset <slug> # the files ticked on the platform (what the manifest covers)
    prisma-dataset send . --prod --package <id>     # pack the ticked files, dry run, then write on confirm
    prisma-dataset validate . --prod           # check the manifest against the ticked files and the targets
    prisma-dataset pack . --prod --out ../my_dataset.zip   # only the ticked files
    prisma-dataset upload ../my_dataset.zip --prod           # dry run: nothing is written
    prisma-dataset upload ../my_dataset.zip --prod --apply   # write

``--dev`` instead of ``--prod`` uses a local development server. ``send`` does
the pack and upload steps in one go. With the skill installed, Claude Code does
the manifest and the send in one command: ``/prisma-dataset <slug> --tag "<tag>" --prod``
(the dataset page shows it above the folder tree).

Path patterns: ``{name}`` captures part of one path segment (and may be reused
in run keys), ``*`` matches within a segment, ``**/`` any number of folders.
"""
from __future__ import annotations

import argparse
import csv
import fnmatch
import getpass
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import zipfile
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any

import yaml

MANIFEST_SCHEMA = "prisma.dataset.ingest.v1"
MANIFEST_NAME = "prisma_manifest.yaml"
#: Listing of the whole source folder (packed or not), shown with the upload on the platform.
SOURCE_TREE_NAME = "prisma_source_tree.json"
SOURCE_TREE_SCHEMA = "prisma.dataset.source_tree.v1"
#: Format-level target: files deliberately not ingested. Every other target name
#: belongs to the server and comes from its catalogue (GET /datasets/targets/).
SKIP = "skip"
ROW_KINDS = {"rows", "run_rows"}
DOCS = Path(__file__).resolve().parent / "dataset_docs"
FORMATS = {".csv": "csv", ".json": "json", ".yaml": "yaml", ".yml": "yaml"}
#: Platform settings file of a dataset folder; housekeeping, never listed as data.
INCLUDE_FILE = ".prisma_include"
_SKIP_DIR_NAMES = {".git", ".venv", "__pycache__", "__MACOSX", ".ipynb_checkpoints"}
# Folder housekeeping, not data.
_SKIP_FILE_NAMES = {".DS_Store", "Thumbs.db", ".gitignore", INCLUDE_FILE}
#: Folder and file names always left out, whatever .gitignore says (Claude Code
#: settings and skills, virtualenvs, macOS metadata). Mirrors prisma_cloud's dataset_ingest.
ALWAYS_SKIP = ("*.claude", "*.venv", "*.DS_Store")
_TOKEN = re.compile(r"(\{\w+\}|\*\*/|\*\*|\*|\?)")

csv.field_size_limit(min(sys.maxsize, 2 ** 31 - 1))


def compile_pattern(pattern: str) -> re.Pattern:
    """Path pattern -> regex (mirrors prisma_cloud dataset_ingest.compile_pattern)."""
    parts, seen = [], set()
    for tok in _TOKEN.split(pattern.strip().lstrip("/")):
        if not tok:
            continue
        if tok.startswith("{"):
            name = tok[1:-1]
            parts.append(f"(?P={name})" if name in seen else f"(?P<{name}>[^/]+?)")
            seen.add(name)
        elif tok == "**/":
            parts.append("(?:.*/)?")
        elif tok == "**":
            parts.append(".*")
        elif tok == "*":
            parts.append("[^/]*")
        elif tok == "?":
            parts.append("[^/]")
        else:
            parts.append(re.escape(tok))
    return re.compile("^" + "".join(parts) + "$")


_MANIFEST_NAMES = (MANIFEST_NAME, "prisma_manifest.yml", "prisma_manifest.json")


def _always_skipped(name: str) -> bool:
    return any(fnmatch.fnmatchcase(name, pattern) for pattern in ALWAYS_SKIP)


def _clutter(path: str) -> bool:
    parts = PurePosixPath(path).parts
    return any(p in _SKIP_DIR_NAMES for p in parts[:-1]) or parts[-1] in _SKIP_FILE_NAMES \
        or parts[-1].startswith("._") or (len(parts) == 1 and parts[0] in _MANIFEST_NAMES) \
        or any(_always_skipped(p) for p in parts)


def _git_files(root: Path) -> list[str] | None:
    """Files under root that no .gitignore excludes (tracked or untracked); None outside a repo.

    Only .gitignore files count, not .git/info/exclude or a global excludes
    file, so a folder lists the same inside a repository as outside one.
    """
    def git(*args: str) -> list[str] | None:
        try:
            out = subprocess.run(["git", "-C", str(root), *args], capture_output=True, check=True, timeout=300).stdout
        except (OSError, subprocess.SubprocessError):
            return None
        return [p for p in out.decode("utf-8", "surrogateescape").split("\0") if p]
    if git("rev-parse", "--is-inside-work-tree") is None:
        return None
    kept = git("ls-files", "-z", "--cached", "--others", "--exclude-per-directory=.gitignore")
    ignored = git("ls-files", "-z", "--cached", "--ignored", "--exclude-per-directory=.gitignore")   # tracked, but ignored now
    if kept is None:
        return None
    drop = set(ignored or [])
    return [p for p in kept if p not in drop and (root / p).is_file()]


def _gitignore_rules(root: Path) -> list[tuple[str, re.Pattern, bool, bool]]:
    """(base dir, regex, negated, dir_only) for every .gitignore line under root, outermost first."""
    rules = []
    for gi in sorted(root.rglob(".gitignore"), key=lambda p: len(p.parts)):
        if any(part in _SKIP_DIR_NAMES for part in gi.relative_to(root).parts[:-1]):
            continue
        base = gi.parent.relative_to(root).as_posix()
        base = "" if base == "." else base
        for line in gi.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.rstrip()
            if not line or line.startswith("#"):
                continue
            negated = line.startswith("!")
            line = line[1:] if negated else line
            dir_only = line.endswith("/")
            line = line.rstrip("/")
            anchored = "/" in line
            line = line.lstrip("/")
            body = compile_pattern(line).pattern[1:-1]
            regex = re.compile(("^" if anchored else "^(?:.*/)?") + body + "$")
            rules.append((base, regex, negated, dir_only))
    return rules


def _ignored_by_rules(path: str, rules) -> bool:
    """Git's rule: the last matching line wins; a match on a parent folder ignores everything in it."""
    parts = PurePosixPath(path).parts
    for depth in range(1, len(parts) + 1):
        candidate, is_dir = "/".join(parts[:depth]), depth < len(parts)
        verdict = None
        for base, regex, negated, dir_only in rules:
            if base and not candidate.startswith(base + "/"):
                continue
            rel = candidate[len(base) + 1:] if base else candidate
            if dir_only and not is_dir:
                continue
            if regex.match(rel):
                verdict = not negated
        if verdict:
            return True
    return False


def list_files(root: Path, gitignore: bool = True) -> list[str]:
    """
    Every file of the dataset folder (POSIX paths relative to root).

    Leaves out VCS, virtualenv (.venv) and cache folders, OS clutter, the
    manifest and .prisma_include themselves, every folder or file whose name
    matches ALWAYS_SKIP (``*.claude``, ``*.venv``, ``*.DS_Store``, even if
    .gitignore lists none of them) and, with ``gitignore`` (default),
    whatever the folder's .gitignore files exclude (nested ones too): through
    git in a repository (tracked files that are now ignored drop out),
    otherwise by reading the .gitignore files directly.  No other ignore file
    counts.
    """
    root = Path(root)
    files = _git_files(root) if gitignore else None
    if files is None:
        files = []
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d not in _SKIP_DIR_NAMES and not _always_skipped(d)]
            rel = Path(dirpath).relative_to(root)
            files += [str(PurePosixPath(*rel.parts, name)) for name in filenames]
        if gitignore:
            rules = _gitignore_rules(root)
            if rules:
                files = [f for f in files if not _ignored_by_rules(f, rules)]
    return sorted(f for f in files if not _clutter(f))


def load_manifest(path: str | Path) -> dict:
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh) if str(path).endswith(".json") else yaml.safe_load(fh)
    if not isinstance(data, dict):
        raise TypeError(f"{path}: the manifest must be a mapping")
    return data


def _manifest_path(root: Path, manifest: str | Path | None) -> Path:
    if manifest:
        return Path(manifest)
    for name in (MANIFEST_NAME, "prisma_manifest.yml", "prisma_manifest.json"):
        if (root / name).is_file():
            return root / name
    raise FileNotFoundError(f"no {MANIFEST_NAME} in {root}; pass --manifest")


def _run_matches(run: dict, where: dict, captures: dict) -> bool:
    for key, expected in where.items():
        expected = str(expected).format(**captures)
        actual = ((run.get("conditions") or {}).get(key.split(".", 1)[1])
                  if key.startswith("conditions.") else run.get(key))
        if str(actual) != expected:
            return False
    return True


def resolve(manifest: dict, files: list[str], excluded=frozenset()) -> tuple[list[dict], list[str]]:
    """
    [{source, files: [{path, captures, runs}], excluded: n}] plus binding errors.

    ``excluded`` files (not ticked in the platform's source tree) are left
    out, as on the server; a source whose files are all excluded is no error.
    """
    errors: list[str] = []
    runs = {r.get("key"): r for r in manifest.get("runs") or [] if isinstance(r, dict)}
    claimed: dict[str, str] = {}
    out = []
    for src in manifest.get("sources") or []:
        sid = src.get("id")
        rx = compile_pattern(str(src.get("path", "")))
        excludes = [compile_pattern(str(p)) for p in src.get("exclude") or []]
        bound = []
        n_excluded = 0
        for path in sorted(set(files) | set(excluded)):
            m = rx.match(path)
            if not m or any(x.match(path) for x in excludes):
                continue
            if path in excluded:
                n_excluded += 1         # matched, but not ticked: not an empty source
                continue
            captures = m.groupdict()
            if src.get("target") != "skip":
                if path in claimed:
                    errors.append(f"source '{sid}': '{path}' is also read by source '{claimed[path]}'")
                claimed[path] = sid
            run_keys: list[str] = []
            try:
                if src.get("run"):
                    run_keys = [str(src["run"]).format(**captures)]
                    if run_keys[0] not in runs:
                        errors.append(f"source '{sid}': '{path}' belongs to run '{run_keys[0]}', which is not declared")
                elif src.get("runs_where"):
                    run_keys = [k for k, r in runs.items() if _run_matches(r, src["runs_where"], captures)]
                    if not run_keys:
                        errors.append(f"source '{sid}': no run matches {src['runs_where']} for '{path}'")
            except (KeyError, IndexError) as exc:
                errors.append(f"source '{sid}': placeholder {exc} is not captured by path '{src.get('path')}'")
            bound.append({"path": path, "captures": captures, "runs": run_keys})
        if not bound and not n_excluded:
            errors.append(f"source '{sid}': no file matches '{src.get('path')}'")
        out.append({"source": src, "files": bound, "excluded": n_excluded})
    return out, errors


def _header_and_ids(path: Path, fmt: str, id_col: str) -> tuple[list[str], list[str]]:
    if fmt == "csv":
        with open(path, newline="", encoding="utf-8-sig") as fh:
            reader = csv.reader(fh)
            header = [h.strip() for h in next(reader, [])]
            idx = header.index(id_col) if id_col in header else None
            ids = [row[idx].strip() for row in reader if idx is not None and len(row) > idx]
        return header, ids
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    records = [data] if isinstance(data, dict) else data
    header = list(dict.fromkeys(str(k).strip() for r in records if isinstance(r, dict) for k in r))
    ids = [str(r.get(id_col, "")).strip() for r in records if isinstance(r, dict)]
    return header, ids


def load_targets(source: str | Path | dict | None = None, api: Any = None) -> dict | None:
    """
    The server's target catalogue (``prisma.dataset.targets.v1``): a dict
    passed through, a JSON file saved with ``prisma-dataset targets --save``,
    or fetched with ``api`` (a client from ``prisma_api.init``). None if neither.
    """
    if isinstance(source, dict):
        return source
    if source:
        return json.loads(Path(source).read_text(encoding="utf-8"))
    if api is not None:
        return getattr(api, "v2", api).get_dataset_targets()
    return None


def _row_shaped(src: dict, targets: dict | None) -> bool:
    """Does this source map records (one per material) rather than a whole file?"""
    if targets:
        return (targets["targets"].get(src.get("target")) or {}).get("kind") in ROW_KINDS
    return src.get("target") != SKIP and not src.get("layout") and any(
        k in src for k in ("id_column", "columns", "match_field_names", "run", "runs_where"))


def validate(root: str | Path, manifest: str | Path | None = None,
             targets: str | Path | dict | None = None, excluded=frozenset()) -> dict:
    """
    Check a dataset folder against its manifest, before sending anything.

    Always checks: the manifest's shape, path patterns matching nothing,
    files read by two sources, undeclared runs and parameter sets, readable
    files with their id column, unmapped columns, repeated ids, and files no
    source mentions. With the server's ``targets`` catalogue (see
    :func:`load_targets`) it also checks target names, allowed keys and that
    mapped columns name real fields. ``ok`` is False when there are errors.
    The server's dry run remains the final word.
    """
    root = Path(root)
    catalogue = load_targets(targets)
    manifest_path = _manifest_path(root, manifest)
    data = load_manifest(manifest_path)
    errors: list[str] = []
    warnings: list[str] = []
    if data.get("_schema") != MANIFEST_SCHEMA:
        errors.append(f"_schema must be '{MANIFEST_SCHEMA}'")
    if not (data.get("dataset") or {}).get("slug"):
        errors.append("dataset.slug is required")
    if catalogue is None:
        warnings.append("no target catalogue: target names and fields were not checked "
                        "(pass --prod/--dev, or --targets <saved catalogue>)")
    elif catalogue.get("manifest_schema") not in (None, MANIFEST_SCHEMA):
        warnings.append(f"the server reads manifests '{catalogue['manifest_schema']}', this prisma_api "
                        f"writes '{MANIFEST_SCHEMA}': upgrade prisma_api")
    sets = {s.get("key") for s in data.get("parameter_sets") or []}
    known = (catalogue or {}).get("targets") or {}
    ids_seen = Counter()
    for src in data.get("sources") or []:
        sid, target = src.get("id"), src.get("target")
        ids_seen[sid] += 1
        if target == SKIP and not src.get("reason"):
            errors.append(f"source '{sid}': say why the files are skipped ('reason')")
        if src.get("parameter_set") and src["parameter_set"] not in sets:
            errors.append(f"source '{sid}': parameter_set '{src['parameter_set']}' is not declared")
        if catalogue is None or target == SKIP:
            continue
        spec = known.get(target)
        if spec is None:
            errors.append(f"source '{sid}': the server has no target '{target}' "
                          f"(it has: {', '.join(sorted(known))}; see prisma-dataset targets)")
            continue
        for key in sorted(set(src) - set(spec.get("keys") or src)):
            errors.append(f"source '{sid}': key '{key}' is not used by target '{target}'")
        if spec.get("fields") is not None:
            for col, dest in (src.get("columns") or {}).items():
                if dest not in spec["fields"]:
                    errors.append(f"source '{sid}': column '{col}' maps to '{dest}', which target "
                                  f"'{target}' does not have")
    errors += [f"duplicate source id '{k}'" for k, n in ids_seen.items() if n > 1]

    files = list_files(root)
    resolved, bind_errors = resolve(data, files, excluded)
    errors += bind_errors

    strip = [str(s) for s in (data.get("material_id") or {}).get("strip_suffixes") or []]
    refs = {str(a).strip() for r in data.get("reference_systems") or []
            for a in [r.get("name"), *(r.get("aliases") or [])]}
    default_id = ((catalogue or {}).get("defaults") or {}).get("id_column")

    def norm(i: str) -> str:
        for s in strip:
            if s and i.endswith(s):
                return i[: -len(s)]
        return i

    ids_by_kind: dict[str, set[str]] = {"rows": set(), "run_rows": set()}
    summary = []
    mentioned: set[str] = set()
    for item in resolved:
        src = item["source"]
        mentioned.update(f["path"] for f in item["files"])
        records = 0
        if _row_shaped(src, catalogue):
            id_col = str(src.get("id_column") or default_id or "").strip()
            if not id_col:
                # The server's default id column is in its catalogue; without it the
                # id and column checks would only produce false alarms.
                warnings.append(f"source '{src['id']}': no id_column given, so its columns were not checked "
                                "(the server's default applies; pass the target catalogue to check them)")
                summary.append({"id": src.get("id"), "target": src.get("target"),
                                "files": len(item["files"]), "records": None})
                continue
            spec = known.get(src.get("target")) or {}
            fields = spec.get("fields")
            mapped = {str(c).strip() for c in (src.get("columns") or {})} \
                | {str(c).strip() for c in src.get("ignore_columns") or []} \
                | {str(c).strip() for c in (src.get("properties_columns") or {})} | {id_col} \
                | _columns_named_by_keys(src, spec)
            for f in item["files"]:
                fmt = src.get("format") or FORMATS.get(PurePosixPath(f["path"]).suffix.lower())
                try:
                    header, ids = _header_and_ids(root / f["path"], fmt, id_col or "\0")
                except (OSError, ValueError, UnicodeDecodeError) as exc:
                    errors.append(f"source '{src['id']}': cannot read '{f['path']}': {exc}")
                    continue
                if id_col and id_col not in header:
                    errors.append(f"source '{src['id']}': '{f['path']}' has no id column '{id_col}'")
                    continue
                for col in header:
                    if col in mapped:
                        continue
                    if src.get("match_field_names") and (fields is None or col in fields):
                        continue          # unknown without the catalogue: the server dry run decides
                    errors.append(f"source '{src['id']}': column '{col}' in '{f['path']}' is not mapped; "
                                  "add it to 'columns' or 'ignore_columns'")
                ids = [norm(i) for i in ids if i]
                dupes = [i for i, n in Counter(ids).items() if n > 1]
                if dupes:
                    warnings.append(f"source '{src['id']}': {len(dupes)} id(s) repeat in '{f['path']}', "
                                    f"e.g. {dupes[:3]} (the server rejects differing repeats)")
                records += len(ids)
                if spec.get("kind") in ids_by_kind:
                    ids_by_kind[spec["kind"]].update(i for i in ids if i not in refs)
        summary.append({"id": src.get("id"), "target": src.get("target"),
                        "files": len(item["files"]), "records": records})
    if ids_by_kind["rows"]:
        orphans = sorted(ids_by_kind["run_rows"] - ids_by_kind["rows"])
        if orphans:
            warnings.append(f"{len(orphans)} id(s) have run rows but no per-material row, e.g. {orphans[:5]} "
                            f"(material_id.on_missing: {(data.get('material_id') or {}).get('on_missing', 'create')})")
    unmentioned = [f for f in files if f not in mentioned and f not in excluded]
    if unmentioned:
        warnings.append(f"{len(unmentioned)} file(s) are not mentioned by any source (not ingested; when "
                        f"ticked in a folder tree they are sent as raw files), e.g. {unmentioned[:5]}")
    return {
        "ok": not errors, "manifest": str(manifest_path), "root": str(root),
        "files_total": len(files), "sources": summary, "targets_checked": catalogue is not None,
        "unmentioned_files": unmentioned, "errors": errors, "warnings": warnings,
    }


def _git(root: Path, *args: str) -> str:
    try:
        return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True,
                              check=True, timeout=60).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def manifest_or_none(root: Path, manifest: str | Path | None = None) -> tuple[Path | None, dict | None]:
    """The folder's manifest, or (None, None) when it has none yet."""
    try:
        path = _manifest_path(Path(root), manifest)
    except FileNotFoundError:
        return None, None
    return path, load_manifest(path)


def folder_tree(root: str | Path) -> dict:
    """The folder's structure: the path and size of every file list_files keeps, nothing else."""
    root = Path(root)
    entries = [{"path": path, "size": (root / path).stat().st_size} for path in list_files(root)]
    return {"_schema": SOURCE_TREE_SCHEMA, "root": root.resolve().name, "files": entries,
            "total_files": len(entries), "total_bytes": sum(e["size"] for e in entries)}


def send_tree(root: str | Path, api: Any, dataset: str | None = None, tags: list[str] | str | None = None,
              package: int | None = None, manifest: str | Path | None = None) -> dict:
    """
    Step 1: send the folder's structure to the platform: file paths and sizes only.

    No file contents, zip or manifest are sent. The listing follows the
    folder's .gitignore files and leaves out .venv (see list_files). The
    platform shows it on the dataset page, where you tick the files to
    include. ``dataset`` is the slug (else the local manifest's, if there is
    one; it is only read for that). ``package`` refreshes an earlier tree,
    keeping its ticks.
    """
    root = Path(root)
    slug = dataset or ((manifest_or_none(root, manifest)[1] or {}).get("dataset") or {}).get("slug")
    if not slug:
        raise ValueError("give the dataset slug: --dataset my-dataset (the dataset page's "
                         "'Add un-managed dataset' button gives the whole command)")
    result = getattr(api, "v2", api).register_dataset_tree(folder_tree(root), slug, tags=_tag_list(tags),
                                                           package=package)
    result.setdefault("ok", "errors" not in result)
    return result


def fetch_selection(api: Any, dataset: str | None = None, package: int | None = None) -> dict | None:
    """The ticks of a registered tree: ``package``, or the dataset's latest one. None if none exists."""
    v2 = getattr(api, "v2", api)
    if package is None:
        trees = v2.list_dataset_trees(dataset=dataset) if dataset else []
        if not trees:
            return None
        package = trees[0]["package"]
    return v2.get_dataset_tree(package)


def ticked_files(root: str | Path, api: Any, dataset: str | None = None, package: int | None = None) -> dict:
    """
    The files ticked "in dataset" in the platform's folder tree: what the manifest must cover.

    ``dataset`` is the slug (else the local manifest's); ``package`` picks a
    tree (default: the dataset's latest). Returns the tree's id, dataset,
    title and lineage, ``ticked`` (ticked files present in the folder),
    ``by_others`` (those of them marked as data by others), ``missing``
    (ticked but no longer in the folder), ``not_in_tree`` (in the folder but
    newer than the tree) and ``files`` (the tree's file count). Raises
    ValueError when there is no tree yet.
    """
    root = Path(root)
    slug = dataset or ((manifest_or_none(root)[1] or {}).get("dataset") or {}).get("slug")
    if not slug and package is None:
        raise ValueError("give the dataset slug: --dataset my-dataset")
    selection = fetch_selection(api, slug, package)
    if selection is None:
        raise ValueError(f"no folder tree for dataset '{slug}' on the platform yet: send one first with "
                         f"'prisma-dataset tree . --dataset {slug} --tag \"<tag>\"' (the dataset page's "
                         f"'Add un-managed dataset' button gives it), then tick the files to send")
    ix = {c: i for i, c in enumerate(selection["columns"])}
    rows = selection["files"]
    local = set(list_files(root))
    ticked = sorted(r[ix["path"]] for r in rows if r[ix["integrated"]])
    zenodo = {r[ix["path"]] for r in rows if r[ix["exclude_from_zenodo"]]}
    in_tree = {r[ix["path"]] for r in rows}
    return {
        "package": selection["package"], "dataset": selection.get("dataset"), "title": selection.get("title"),
        "note": nothing_ticked(selection) if not ticked else None,
        "tags": selection.get("tags") or [], "lineage": selection.get("lineage") or [], "files": len(rows),
        "ticked": [p for p in ticked if p in local],
        "by_others": [p for p in ticked if p in local and p in zenodo],
        "missing": [p for p in ticked if p not in local],
        "not_in_tree": sorted(local - in_tree),
    }


def nothing_ticked(selection: dict) -> str:
    """What to do when no file of a folder tree is ticked."""
    return (f"no files are ticked in tree #{selection['package']} (dataset '{selection.get('dataset')}'), so there "
            f"is nothing to describe or send. Tick the files to send on the dataset's page, in View folder tree, "
            f"then run this again.")


def selection_paths(selection: dict | None) -> tuple[set[str] | None, set[str]]:
    """(ticked paths, all paths in the tree) of a selection, or (None, empty) without one."""
    if not selection:
        return None, set()
    ix = {c: i for i, c in enumerate(selection["columns"])}
    rows = selection["files"]
    return ({r[ix["path"]] for r in rows if r[ix["integrated"]]}, {r[ix["path"]] for r in rows})


def _tag_list(tag: Any) -> list[str]:
    names = [tag] if isinstance(tag, str) else list(tag or [])
    return [str(n).strip() for n in names if str(n).strip()]


def pack(root: str | Path, manifest: str | Path | None = None, out: str | Path = "package.zip",
         allow_errors: bool = False, targets: str | Path | dict | None = None,
         tags: list[str] | str | None = None, selection: dict | None = None) -> dict:
    """
    Validate, then zip the manifest and every file a non-skip source reads
    (plus skip sources with ``pack: true``) under their package paths.

    The packed manifest gains ``package.git_commit`` / ``git_dirty`` /
    ``packed_at`` / ``packed_by`` from the folder's git state and a ``files``
    map of sha256 checksums, which the server verifies. Returns the
    validation report plus ``zip``, ``zip_bytes`` and ``files_packed``.

    ``tags`` adds tag names to the manifest's ``dataset.tag``; the platform
    tags everything the package writes with all of them.

    ``selection`` (from :func:`fetch_selection`) makes the zip hold exactly
    the files ticked in the platform's source tree: unticked files are left
    out, and ticked files no source reads are packed too, as raw files the
    platform keeps (and can publish on Zenodo) but does not ingest. They
    are listed in ``files`` like the rest and marked in the zip's source tree
    (``packed: true`` with a status other than ``read``). The selection is
    recorded in the zip so the upload attaches to that tree.
    """
    root = Path(root)
    all_files = list_files(root)
    ticked, in_tree = selection_paths(selection)
    if ticked is not None and not ticked:
        raise ValueError(nothing_ticked(selection))
    excluded = (set(all_files) - ticked) if ticked is not None else set()
    report = validate(root, manifest, targets, excluded)
    if Path(out).resolve().parent == root.resolve() or root.resolve() in Path(out).resolve().parents:
        report["warnings"].append("the zip is written inside the dataset folder; it will show up in the "
                                  "next pack's file listing (write it next to the folder instead)")
    if not report["ok"] and not allow_errors:
        raise ValueError("package does not validate:\n  " + "\n  ".join(report["errors"][:20]))
    data = load_manifest(report["manifest"])
    resolved, _ = resolve(data, all_files, excluded)
    paths = sorted({f["path"] for item in resolved
                    if item["source"].get("target") != "skip" or item["source"].get("pack")
                    for f in item["files"]})
    unread: list[str] = []
    if ticked is not None:
        pid = selection["package"]
        new = sorted(set(all_files) - in_tree)
        unread = sorted((ticked & set(all_files)) - set(paths))
        gone = sorted(ticked - set(all_files))
        # Every ticked file is sent: those no source reads go as raw files (kept, not ingested).
        paths = sorted(set(paths) | set(unread))
        report["warnings"].append(f"tree #{pid}: {len(paths)} ticked file(s) packed, {len(excluded)} left out")
        if new:
            report["warnings"].append(f"{len(new)} file(s) are newer than tree #{pid} and were left out, e.g. "
                                      f"{new[:3]}; resend it with: prisma-dataset tree . --package {pid}")
        if unread:
            report["warnings"].append(f"{len(unread)} ticked file(s) are not read by any manifest source; they "
                                      f"are sent as raw files (kept, not ingested), e.g. {unread[:3]}")
        if gone:
            report["warnings"].append(f"{len(gone)} ticked file(s) are no longer in the folder, e.g. {gone[:3]}")
    package = dict(data.get("package") or {})
    commit = _git(root, "rev-parse", "HEAD")
    if commit:
        package["git_commit"] = commit
        package["git_dirty"] = bool(_git(root, "status", "--porcelain", "--untracked-files=no"))
        package.setdefault("git_repo", _git(root, "config", "--get", "remote.origin.url"))
    package["packed_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    package["packed_by"] = getpass.getuser()
    if selection:
        package["tree_package"] = selection["package"]
    data["package"] = package
    all_tags = list(dict.fromkeys(_tag_list((data.get("dataset") or {}).get("tag")) + _tag_list(tags)))
    if all_tags:
        data.setdefault("dataset", {})["tag"] = all_tags[0] if len(all_tags) == 1 else all_tags
    data["files"] = {p: _sha256(root / p) for p in paths}

    out = Path(out)
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        zf.writestr(MANIFEST_NAME, yaml.safe_dump(data, sort_keys=False, allow_unicode=True))
        zf.writestr(SOURCE_TREE_NAME, json.dumps(source_tree(root, all_files, resolved, data["files"])))
        for p in paths:
            zf.write(root / p, arcname=p)
    report.update(zip=str(out), zip_bytes=out.stat().st_size, files_packed=len(paths), package=package,
                  tags=all_tags, files_raw_only=unread)
    return report


def source_tree(root: Path, files: list[str], resolved: list[dict], checksums: dict[str, str]) -> dict:
    """
    Every file of the source folder with its size and what the manifest does
    with it: ``read`` (by a source), ``skipped`` (a skip source, with its
    reason) or ``unmentioned``, and ``packed``: whether the file is in the
    zip (the packed files are those with a checksum). A packed file whose
    status is not ``read`` is a raw file: kept by the platform, not ingested.
    The platform shows this tree on the uploads page, where staff choose per
    file whether it is in the dataset and whether its data is by others
    (kept out of Zenodo). The server re-derives the status from the
    manifest; this copy is informational.
    """
    status: dict[str, dict] = {}
    for item in resolved:
        src = item["source"]
        for f in item["files"]:
            if src.get("target") == "skip":
                status.setdefault(f["path"], {"status": "skipped", "source": src.get("id"),
                                              "reason": src.get("reason", "")})
            else:
                status[f["path"]] = {"status": "read", "source": src.get("id"), "target": src.get("target")}
    entries = []
    for path in files:
        entry = {"path": path, "size": (root / path).stat().st_size,
                 **status.get(path, {"status": "unmentioned"}), "packed": path in checksums}
        if path in checksums:
            entry["sha256"] = checksums[path]
        entries.append(entry)
    return {"_schema": SOURCE_TREE_SCHEMA, "root": root.resolve().name, "files": entries,
            "total_files": len(entries), "total_bytes": sum(e["size"] for e in entries)}


def upload(zip_path: str | Path, dry_run: bool = True, api: Any = None, timeout: int = 1800,
           local_dev: bool | None = None, tags: list[str] | str | None = None,
           allow_unverified: bool = False) -> dict:
    """
    Send a packed zip; returns the server report (``ok: false`` with errors when rejected).

    Pass a client as ``api``, or ``local_dev=True`` (dev server on
    ``localhost:<dev_host_port>`` with ``dev_api_key``) / ``local_dev=False``
    (production). With neither, it refuses rather than guess the target.
    ``tags`` adds tag names to those in the packed manifest.
    ``allow_unverified`` applies a zip whose manifest has no ``files``
    checksums (made by hand or by an old pack); the server refuses otherwise.
    """
    if api is None:
        if local_dev is None:
            raise ValueError("say where to upload: pass api=..., or local_dev=True (dev) / False (production)")
        from . import init
        api = init(local_dev=local_dev)
    v2 = getattr(api, "v2", api)
    return v2.ingest_dataset(str(zip_path), dry_run=dry_run, timeout=timeout, tags=_tag_list(tags),
                             package=packed_tree(zip_path), allow_unverified=allow_unverified)


def packed_tree(zip_path: str | Path) -> int | None:
    """The registered tree a zip was packed from (its ``package.tree_package``), if any."""
    try:
        with zipfile.ZipFile(zip_path) as zf:
            data = yaml.safe_load(zf.read(MANIFEST_NAME))
    except (OSError, KeyError, zipfile.BadZipFile, yaml.YAMLError):
        return None
    return ((data or {}).get("package") or {}).get("tree_package")


def skill_command(dataset: str, tags: list[str] | str | None, flag: str) -> str:
    """The Claude Code command that builds the manifest and sends the ticked files."""
    return " ".join([f"/prisma-dataset {dataset}", *(f'--tag "{t}"' for t in _tag_list(tags)), flag])


def manifest_help(dataset: str | None = None, tags: list[str] | str | None = None, flag: str = "--prod") -> str:
    """What to do when the folder has no manifest yet."""
    command = skill_command(dataset, tags, flag) if dataset else f'/prisma-dataset <slug> --tag "<tag>" {flag}'
    return (f"This folder has no {MANIFEST_NAME} yet. The manifest says what each file holds and where it goes "
            "on the platform; no data can be sent without it.\n"
            "  Build it and send the data with Claude Code:  prisma-dataset install-skill .   (once), then run "
            f"'claude' in this folder and type\n      {command}\n"
            "  Or write it yourself:  prisma-dataset guide   (the format)")


def send(root: str | Path, api: Any, manifest: str | Path | None = None, package: int | None = None,
         out: str | Path | None = None, apply: bool = False, confirm=None) -> dict:
    """
    Step 2: pack the files ticked in the platform's tree and upload them, in one go.

    Validates and packs into ``out`` (default: a temporary zip, removed
    afterwards), uploads it as a dry run and, when the dry run is clean,
    writes it if ``apply`` is true or ``confirm(report)`` returns true.
    ``package`` is the tree to use (default: the dataset's latest). Returns
    the last server report, with ``applied`` and ``tree``. Raises ValueError
    saying what to do when there is no manifest or tree yet, or the package
    does not validate.
    """
    root = Path(root)
    path, data = manifest_or_none(root, manifest)
    if data is None:
        raise ValueError(manifest_help())
    slug = (data.get("dataset") or {}).get("slug")
    selection = fetch_selection(api, slug, package)
    if selection is None:
        raise ValueError(f"no folder tree for dataset '{slug}' on the platform yet: send one first with "
                         f"'prisma-dataset tree .' (the dataset page's 'Add un-managed dataset' button gives it)")
    if selection.get("dataset") not in (None, slug) and slug not in (selection.get("lineage") or []):
        raise ValueError(f"tree #{selection['package']} is for dataset '{selection['dataset']}', but "
                         f"{path.name} says '{slug}'. Use that dataset's slug in the manifest, or send a tree "
                         f"for '{slug}' from its own page on the platform.")
    if not selection_paths(selection)[0]:
        raise ValueError(nothing_ticked(selection))
    tmp = tempfile.TemporaryDirectory() if out is None else None
    try:
        zip_path = Path(tmp.name) / f"{slug}.zip" if tmp else Path(out)
        packed = pack(root, path, zip_path, targets=load_targets(api=api), selection=selection)
        report = upload(zip_path, dry_run=True, api=api)
        report.update(applied=False, tree=selection["package"], files_packed=packed["files_packed"],
                      warnings=packed["warnings"] + list(report.get("warnings") or []))
        if report.get("ok") and (apply or (confirm is not None and confirm(report))):
            report = {**upload(zip_path, dry_run=False, api=api), "applied": True, "tree": selection["package"]}
    finally:
        if tmp:
            tmp.cleanup()
    return report


def _print_report(report: dict) -> None:
    for key in ("package", "tree", "zip", "zip_bytes", "files_packed", "files_read", "dry_run", "applied", "tags",
                "sync_run"):
        if key in report:
            print(f"{key}: {report[key]}")
    for src in report.get("sources") or []:
        print(f"  {src['id']:<28} {src['target']:<11} files {src['files']:>6}  records {src.get('records', 0)}")
    for model, counts in (report.get("counts") or {}).items():
        print(f"  {model:<18} " + "  ".join(f"{k} {v}" for k, v in counts.items()))
    version = report.get("version")
    if isinstance(version, dict):
        verb = "would make" if version.get("dry_run") else "made"
        if version.get("bumped"):
            print(f"version: {verb} {version.get('dataset')} v{version.get('version')} ({version.get('kind')}): "
                  f"{version.get('summary')}")
        else:
            print(f"version: no data changed, so {version.get('dataset')} stays v{version.get('version')}")
    for w in report.get("warnings") or []:
        print(f"  warning: {w}")
    for e in report.get("errors") or []:
        print(f"  ERROR: {e}")
    print("OK" if report.get("ok") else "REJECTED")


def guide() -> str:
    """The manifest format guide shipped with prisma_api."""
    return (DOCS / "manifest_guide.md").read_text(encoding="utf-8")


def install_skill(folder: str | Path = ".", force: bool = False) -> Path:
    """
    Copy the Claude Code skill that builds the manifest and sends the data into ``<folder>/.claude/skills/prisma-dataset/``.

    Run Claude Code in the dataset folder afterwards and type the command the
    dataset page shows above its folder tree, ``/prisma-dataset <slug> --tag
    "<tag>" --prod``. The manifest guide is copied next to the skill.
    """
    dest = Path(folder) / ".claude" / "skills" / "prisma-dataset"
    if (dest / "SKILL.md").exists() and not force:
        raise FileExistsError(f"{dest / 'SKILL.md'} exists; pass force=True (--force) to replace it")
    dest.mkdir(parents=True, exist_ok=True)
    for name in ("SKILL.md", "manifest_guide.md"):
        (dest / name).write_text((DOCS / name).read_text(encoding="utf-8"), encoding="utf-8")
    return dest


def _client(dev: bool, prod: bool):
    if not (dev or prod):
        return None
    from . import init
    return init(local_dev=dev)


def _columns_named_by_keys(src: dict, spec: dict) -> set[str]:
    """Columns a source reads through keys other than `columns` (the catalogue's ``column_keys``).

    E.g. an isotherm source names its pressure columns in ``pressure_columns`` (keys), and
    its ``basis_column`` and ``quality_column`` (values).
    """
    named: set[str] = set()
    for key, how in (spec.get("column_keys") or {}).items():
        value = src.get(key)
        if how == "keys" and isinstance(value, dict):
            named.update(str(c).strip() for c in value)
        elif how == "value" and isinstance(value, str):
            named.add(value.strip())
    return named


def _print_targets(catalogue: dict) -> None:
    print(f"manifest schema: {catalogue.get('manifest_schema')}")
    for name, spec in sorted(catalogue["targets"].items()):
        print(f"\n{name}  [{spec.get('kind')}]  {spec.get('description', '')}")
        fields = spec.get("fields")
        if fields is None:
            if spec.get("column_keys"):
                print(f"  columns: named by {', '.join(spec['column_keys'])} (see the manifest guide)")
            elif spec.get("kind") in ROW_KINDS:
                print("  fields: any names you choose (give their units in 'units')")
            continue
        for field, info in fields.items():
            print(f"  {field:<36} {info.get('type', ''):<6} {info.get('help', '')}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="prisma-dataset", description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)

    def server_flags(p, required: bool):
        g = p.add_mutually_exclusive_group(required=required)
        g.add_argument("--dev", action="store_true",
                       help="Local dev server: localhost:<dev_host_port> with dev_api_key from config.yaml")
        g.add_argument("--prod", action="store_true", help="Production (prisma-platform.org)")
        return g

    for name in ("validate", "pack"):
        p = sub.add_parser(name, help=f"{name.capitalize()} a dataset folder")
        p.add_argument("root", help="The dataset folder")
        p.add_argument("--manifest", help=f"Manifest file (default: <root>/{MANIFEST_NAME})")
        server_flags(p, required=False).add_argument(
            "--targets", help="A target catalogue saved with 'prisma-dataset targets --save' (works offline)")
        p.add_argument("--json", action="store_true", help="Print the report as JSON")
        p.add_argument("--package", type=int, metavar="ID",
                       help="Use the files ticked in this registered tree (default: the dataset's latest tree)")
        p.add_argument("--all-files", action="store_true",
                       help="Ignore the platform's tree: every file the manifest reads")
        if name == "pack":
            p.add_argument("--out", default="package.zip", help="Zip to write (put it next to the folder, not in it)")
            p.add_argument("--tag", action="append", default=[], metavar="NAME",
                           help="Tag the dataset's records with NAME (adds to dataset.tag; repeatable)")
    p = sub.add_parser("tree", help="Step 1: send the folder's structure (paths and sizes; no data) to the platform")
    p.add_argument("root", help="The dataset folder")
    p.add_argument("--dataset", metavar="SLUG", help="The dataset slug (from the dataset page's command)")
    p.add_argument("--tag", action="append", default=[], metavar="NAME",
                   help="Tag the dataset's records with NAME (repeatable)")
    p.add_argument("--package", type=int, metavar="ID", help="Refresh this registered tree, keeping its ticks")
    server_flags(p, required=True)
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("ticked", help="The files ticked in the platform's folder tree: what the manifest must cover")
    p.add_argument("root", help="The dataset folder")
    p.add_argument("--dataset", metavar="SLUG", help="The dataset slug (default: the manifest's)")
    p.add_argument("--package", type=int, metavar="ID", help="This folder tree (default: the dataset's latest)")
    server_flags(p, required=True)
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("send", help="Step 2: pack the ticked files and upload them (dry run, then write on confirm)")
    p.add_argument("root", help="The dataset folder")
    p.add_argument("--manifest", help=f"Manifest file (default: <root>/{MANIFEST_NAME})")
    p.add_argument("--package", type=int, metavar="ID", help="The registered tree to use (default: the dataset's latest)")
    p.add_argument("--out", help="Keep the zip here (default: a temporary file)")
    p.add_argument("--apply", action="store_true", help="Write without asking once the dry run is clean")
    server_flags(p, required=True)
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("upload", help="Send a packed zip (a dry run unless --apply)")
    p.add_argument("zip")
    p.add_argument("--apply", action="store_true", help="Write (default: dry run)")
    p.add_argument("--tag", action="append", default=[], metavar="NAME",
                   help="Also tag the records with NAME (adds to the packed manifest's tags; repeatable)")
    server_flags(p, required=True)
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("versions", help="A dataset's versions on the platform and what each upload changed")
    p.add_argument("dataset", help="The dataset slug")
    server_flags(p, required=True)
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("targets", help="What the platform can store: targets, fields and units")
    server_flags(p, required=True)
    p.add_argument("--save", help="Also save the catalogue to this JSON file (for offline validate)")
    p.add_argument("--json", action="store_true")
    sub.add_parser("guide", help="Print the manifest format guide")
    p = sub.add_parser("install-skill", help="Add a Claude Code skill that builds the manifest and sends the data")
    p.add_argument("folder", nargs="?", default=".", help="The dataset folder (default: here)")
    p.add_argument("--force", action="store_true", help="Replace an existing copy")
    args = parser.parse_args(argv)

    if args.command == "guide":
        print(guide())
        return 0
    if args.command == "install-skill":
        try:
            dest = install_skill(args.folder, args.force)
        except FileExistsError as exc:
            print(exc, file=sys.stderr)
            return 1
        print(f"installed: {dest}\nIn that folder, run 'claude' and type the command shown above the folder tree "
              f"on the dataset page, e.g.\n  /prisma-dataset my-dataset --tag \"My tag\" --prod")
        return 0
    if args.command == "versions":
        api = _client(args.dev, args.prod)
        listing = getattr(api, "v2", api).list_dataset_versions(args.dataset)
        if args.json:
            print(json.dumps(listing, indent=2, default=str))
            return 0
        if listing.get("latest") and listing["latest"] != args.dataset:
            print(f"newest version: {listing['latest']}")
        for v in listing.get("results") or []:
            print(f"v{v['version']:<6} {v['dataset']:<30} {v['kind']:<8} {str(v.get('created_at', ''))[:16]}  "
                  f"{v.get('summary', '')}")
        return 0
    if args.command == "targets":
        catalogue = load_targets(api=_client(args.dev, args.prod))
        if args.save:
            Path(args.save).write_text(json.dumps(catalogue, indent=2), encoding="utf-8")
        if args.json:
            print(json.dumps(catalogue, indent=2))
        else:
            _print_targets(catalogue)
        return 0

    flag = "--dev" if getattr(args, "dev", False) else "--prod"
    if args.command == "tree":
        try:
            report = send_tree(args.root, _client(args.dev, args.prod), args.dataset, args.tag, args.package)
        except ValueError as exc:
            print(exc, file=sys.stderr)
            return 1
        if report.get("ok") and not args.json:
            bumped = report.get("bumped")
            if bumped:
                print(f"The folder's file list changed since the last upload ({bumped.get('files_added', 0)} added, "
                      f"{bumped.get('files_removed', 0)} removed), so this is a new major version: dataset "
                      f"'{bumped['to']['dataset']}' v{bumped['to']['version']} (after '{bumped['from']['dataset']}' "
                      f"v{bumped['from']['version']}), tagged {', '.join(bumped.get('tags') or [])}. "
                      f"Your ticks were carried over.\n")
            print(f"tree #{report['package']} for dataset '{report['dataset']}': {report['files']} files, "
                  f"{report['selected']} ticked.\n"
                  f"Tick the files to send at {report.get('url', 'the platform')} (View folder tree). Then, in this "
                  f"folder, build the manifest and send them with Claude Code:\n"
                  f"  prisma-dataset install-skill {args.root}     (once)\n"
                  f"  claude     then type:  {skill_command(report['dataset'], report.get('tags') or args.tag, flag)}")
            return 0
    elif args.command == "ticked":
        try:
            report = ticked_files(args.root, _client(args.dev, args.prod), args.dataset, args.package)
        except ValueError as exc:
            print(exc, file=sys.stderr)
            return 1
        if args.json:
            print(json.dumps(report, indent=2))
            return 0
        print(f"tree #{report['package']} for dataset '{report['dataset']}'"
              + (f" ({report['title']})" if report.get("title") else "")
              + (f", tag{'s' if len(report['tags']) > 1 else ''} {', '.join(report['tags'])}" if report["tags"] else "")
              + f": {len(report['ticked'])} of {report['files']} files ticked")
        if report["note"]:
            print(report["note"])
        for path in report["ticked"]:
            print(f"  {path}" + ("    [by others]" if path in report["by_others"] else ""))
        if report["missing"]:
            print(f"ticked but no longer in the folder ({len(report['missing'])}):")
            for path in report["missing"]:
                print(f"  {path}")
        if report["not_in_tree"]:
            print(f"in the folder but newer than the tree, so not sent ({len(report['not_in_tree'])}); "
                  f"resend the tree to tick them: prisma-dataset tree {args.root} {flag}")
            for path in report["not_in_tree"][:50]:
                print(f"  {path}")
        return 0 if report["ticked"] else 1
    elif args.command == "send":
        shown = []

        def confirm(dry_run: dict) -> bool:
            _print_report(dry_run)
            shown.append(True)
            if not sys.stdin.isatty():
                print("Dry run only: nothing was written. Add --apply to write.")
                return False
            target = "the dev server" if args.dev else "PRODUCTION"
            return input(f"Write this to {target}? [y/N] ").strip().lower() in ("y", "yes")
        try:
            report = send(args.root, _client(args.dev, args.prod), args.manifest, args.package, args.out,
                          apply=args.apply, confirm=None if args.json else confirm)
        except ValueError as exc:
            print(exc, file=sys.stderr)
            return 1
        if shown and not report.get("applied"):
            return 0 if report.get("ok") else 1
    elif args.command == "upload":
        package = packed_tree(args.zip)
        report = upload(args.zip, dry_run=not args.apply, local_dev=args.dev, tags=args.tag)
        print(f"target: {'dev server' if args.dev else 'PRODUCTION'}"
              + (f" · files ticked in tree #{package}" if package else ""))
    else:
        api = _client(args.dev, args.prod)
        targets = load_targets(args.targets, api=api)
        selection = None
        if args.package and api is None:
            print("--package needs --dev or --prod", file=sys.stderr)
            return 1
        if api is not None and not args.all_files:
            _, data = manifest_or_none(Path(args.root), args.manifest)
            selection = fetch_selection(api, ((data or {}).get("dataset") or {}).get("slug"), args.package)
            print(f"files: those ticked in tree #{selection['package']}" if selection else
                  "files: every file the manifest reads (no tree registered; run 'prisma-dataset tree' to choose)")
        if args.command == "validate":
            ticked, _ = selection_paths(selection)
            excluded = set(list_files(Path(args.root))) - ticked if ticked is not None else set()
            report = validate(args.root, args.manifest, targets, excluded)
        else:
            try:
                report = pack(args.root, args.manifest, args.out, targets=targets, tags=args.tag,
                              selection=selection)
            except ValueError as exc:
                print(exc, file=sys.stderr)
                return 1
    if getattr(args, "json", False):
        print(json.dumps({k: v for k, v in report.items() if k != "unmentioned_files"}, indent=2, default=str))
    else:
        _print_report(report)
    return 0 if report.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
