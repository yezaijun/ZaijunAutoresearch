#!/usr/bin/env python3
"""Submit once, optionally reusing a Git-versioned code directory across runs."""

import argparse
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import uuid


def timestamp():
    return datetime.now(timezone.utc).isoformat()


def git(repository, *arguments):
    return subprocess.run(["git", "-C", str(repository), *arguments], check=True,
                          capture_output=True, text=True).stdout.strip()


def common_directory(repository):
    path = Path(git(repository, "rev-parse", "--git-common-dir"))
    return (repository / path).resolve()


def prepare_code(repository, revision, cache):
    repository = Path(git(repository, "rev-parse", "--show-toplevel"))
    commit = git(repository, "rev-parse", "--verify", revision + "^{commit}")
    code = cache / commit
    locks = cache / ".locks"
    locks.mkdir(parents=True, exist_ok=True)
    # A shared commit can be requested by several experiment submissions at once.
    with (locks / (commit + ".lock")).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not code.exists():
            git(repository, "worktree", "add", "--detach", str(code), commit)
        if (common_directory(code) != common_directory(repository)
                or git(code, "rev-parse", "HEAD") != commit):
            raise ValueError("Code cache belongs to a different repository or commit")
        git(code, "diff-index", "--quiet", "HEAD", "--")
        if git(code, "ls-files", "--others", "-z"):
            raise ValueError("Code cache has untracked files (including ignored files); keep configs/data/outputs outside it")
    return repository, commit, code


def save_receipt(path, record):
    # The exclusive initial receipt is the guard; later updates replace it atomically.
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                     prefix=".submission-", delete=False) as handle:
        temp_path = Path(handle.name)
        json.dump(record, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    try:
        os.replace(temp_path, path)
    finally:
        temp_path.unlink(missing_ok=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, help="Git repository for versioned submission")
    parser.add_argument("--commit", default="HEAD", help="Code revision, resolved once to a full commit ID")
    parser.add_argument("--cache-dir", type=Path, help="Persistent code cache dedicated to this repository")
    parser.add_argument("--config", type=Path, help="Run config copied into this experiment (versioned mode)")
    parser.add_argument("--config-root", type=Path, help="Small self-contained config directory copied with relative paths preserved")
    dependencies = parser.add_mutually_exclusive_group()
    dependencies.add_argument("--after-ok", type=Path, help="Start after this receipt's job succeeds")
    dependencies.add_argument("--after-any", type=Path, help="Start after this receipt's job terminates")
    parser.add_argument("directory", type=Path, help="Existing experiment or job submission directory")
    parser.add_argument("script", type=Path, help="In versioned mode, path relative to the Git repository root")
    parser.add_argument("script_args", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    directory = args.directory.resolve()
    if not directory.is_dir():
        parser.error("Submission directory must already exist")
    if args.repo and not args.cache_dir:
        parser.error("Versioned mode requires --cache-dir (one cache per repository)")
    if not args.repo and (args.cache_dir or args.config or args.config_root or args.commit != "HEAD"):
        parser.error("--cache-dir, --config, --config-root and --commit require --repo")
    if args.config_root and not args.config:
        parser.error("--config-root requires --config")
    if args.repo and (args.script.is_absolute() or ".." in args.script.parts):
        parser.error("Versioned batch script must be a repository-relative path without '..'")
    if not args.repo and not args.script.is_file():
        parser.error("Batch script must already exist")
    sbatch = shutil.which("sbatch")
    if not sbatch:
        parser.error("sbatch is unavailable on this host")

    receipt = directory / "submission.json"
    job_name = "za-" + uuid.uuid4().hex
    record = {
        "status": "preparing" if args.repo else "submitting",
        "created_at": timestamp(), "job_name": job_name,
        "cwd": str(Path.cwd()),
        "job_id": None, "cluster": None,
    }
    if args.repo:
        record["requested"] = {
            "repository": str(args.repo.resolve()), "revision": args.commit,
            "cache_dir": str(args.cache_dir.resolve()), "script": str(args.script),
            "config": str(args.config.resolve()) if args.config else None,
            "config_root": str(args.config_root.resolve()) if args.config_root else None,
        }
    try:
        with receipt.open("x", encoding="utf-8") as handle:
            json.dump(record, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
    except FileExistsError:
        print(f"Submission record exists: {receipt}. Reconcile it; no command was run.", file=sys.stderr)
        return 2

    environment = None
    options = []
    try:
        if args.repo:
            repository, commit, code = prepare_code(args.repo.resolve(), args.commit,
                                                     args.cache_dir.resolve())
            script = code / args.script
            if not script.is_file() or not script.resolve().is_relative_to(code):
                raise ValueError("Batch script is missing from the selected code version or escapes it")
            config = None
            if args.config:
                if not args.config.is_file():
                    raise ValueError("Config must be an existing file")
                config_dir = directory / "run-config"
                if args.config_root:
                    config_root = args.config_root.resolve()
                    relative_config = args.config.resolve().relative_to(config_root)
                    # Do not turn a misplaced bundle root into a recursive copy.
                    if config_dir.is_relative_to(config_root):
                        raise ValueError("Config root must not contain this experiment's run-config directory")
                    shutil.copytree(config_root, config_dir)
                    config = config_dir / relative_config
                else:
                    config_dir.mkdir(exist_ok=True)
                    config = config_dir / args.config.name
                    with args.config.open("rb") as source, config.open("xb") as target:
                        shutil.copyfileobj(source, target)
                        target.flush()
                        os.fsync(target.fileno())
            output = directory / "outputs"
            output.mkdir(exist_ok=True)
            environment = dict(os.environ, AUTORESEARCH_CODE_DIR=str(code),
                               AUTORESEARCH_OUTPUT_DIR=str(output),
                               AUTORESEARCH_CONFIG=str(config) if config else "",
                               PYTHONDONTWRITEBYTECODE="1")
            options = ["--chdir=" + str(code), "--export=ALL",
                       "--output=" + str(directory / "slurm-%j.out"),
                       "--error=" + str(directory / "slurm-%j.err")]
            record.update(repository=str(repository), commit=commit, code_dir=str(code),
                          config=str(config) if config else None, output_dir=str(output))
        else:
            script = args.script.resolve()
        dependency = args.after_ok or args.after_any
        if dependency:
            previous = json.loads(dependency.read_text())
            previous_id = str(previous.get("job_id") or "")
            if not re.fullmatch(r"[0-9]+", previous_id):
                raise ValueError("Dependency job ID is unresolved; reconcile it before submission")
            condition = "afterok" if args.after_ok else "afterany"
            options.append("--dependency=" + condition + ":" + previous_id)
            if previous.get("cluster"):
                options.append("--clusters=" + previous["cluster"])
            record["dependency"] = {"receipt": str(dependency.resolve()),
                                    "condition": condition, "job_id": previous_id,
                                    "cluster": previous.get("cluster")}
        command = [sbatch, "--parsable", "--job-name=" + job_name,
                   *options, str(script), *args.script_args]
        record.update(status="submitting", command=command, updated_at=timestamp())
        save_receipt(receipt, record)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        detail = (error.stderr or str(error)) if isinstance(error, subprocess.CalledProcessError) else str(error)
        record.update(status="preparation_failed", error=detail, updated_at=timestamp())
        save_receipt(receipt, record)
        print(json.dumps(record, ensure_ascii=False))
        return 1

    # Any interruption after the intent may leave an accepted job without its ID.
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=30, env=environment)
        record.update(returncode=result.returncode, stdout=result.stdout, stderr=result.stderr)
        match = re.fullmatch(r"([0-9]+)(?:;([^\s;]+))?", result.stdout.strip())
        if result.returncode == 0 and match:
            record.update(status="submitted", job_id=match[1], cluster=match[2])
        else:
            record.update(status="unknown", error="Submission outcome requires reconciliation")
    except (subprocess.TimeoutExpired, OSError, KeyboardInterrupt) as error:
        record.update(status="unknown", error=f"{type(error).__name__}: {error}")
    record["updated_at"] = timestamp()
    save_receipt(receipt, record)
    print(json.dumps(record, ensure_ascii=False))
    return 0 if record["status"] == "submitted" else 1


if __name__ == "__main__":
    sys.exit(main())
