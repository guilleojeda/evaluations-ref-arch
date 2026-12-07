"""Build the direct-deploy AgentCore ZIP from the locked Python workspace.

The AgentCore Runtime currently supports ARM64 Linux for Python ZIP deployments.
This script deliberately asks uv for aarch64-manylinux2014 wheels instead of
copying the host's macOS virtualenv.  The temporary requirements export is
derived from ``uv.lock`` with ``uv export --locked`` and is never written to the
repository.
"""

from __future__ import annotations

import shutil
import stat
import subprocess
import sys
import tempfile
import zipfile
import json
import os
import hashlib
import argparse
from pathlib import Path


PROJECT = Path(__file__).resolve().parent
ROOT = PROJECT.parent
# The Runtime and evaluation implementation live in the standalone reference
# project.  Keep the talk's physical adapter at its established location: it
# is deployed as a separate Lambda package and is deliberately not part of the
# reference Runtime source tree.
OUTPUT = ROOT / ".artifacts" / "agent" / "runtime.zip"
ADAPTER_OUTPUT = ROOT / ".artifacts" / "agent" / "alarm-adapter.zip"
RUNTIME_MODULES = ("main.py", "investigation.py", "evidence.py", "prompt.py")


def run(*args: str, cwd: Path = ROOT, quiet: bool = False) -> None:
    command = [*args]
    print("+", " ".join(command))
    subprocess.run(
        command,
        cwd=cwd,
        check=True,
        stdout=subprocess.DEVNULL if quiet else None,
    )


def package_revision() -> str:
    value = os.environ.get("AGENT_BUILD_SOURCE_REVISION") or os.environ.get("GITHUB_SHA")
    if not value:
        value = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=ROOT, check=True, capture_output=True, text=True
        ).stdout.strip()
    if len(value) != 40 or any(char not in "0123456789abcdef" for char in value.lower()):
        raise SystemExit("AGENT_BUILD_SOURCE_REVISION/GITHUB_SHA must be a 40-character commit SHA")
    return value.lower()


def write_zip(staging: Path, output: Path) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary_zip = output.with_suffix(output.suffix + ".tmp")
    if temporary_zip.exists():
        temporary_zip.unlink()
    with zipfile.ZipFile(
        temporary_zip,
        "w",
        compression=zipfile.ZIP_DEFLATED,
        compresslevel=9,
    ) as archive:
        for path in sorted(staging.rglob("*")):
            if path.is_file() and not any(part == "__pycache__" for part in path.parts):
                name = path.relative_to(staging).as_posix()
                source_mode = stat.S_IMODE(path.stat().st_mode)
                mode = 0o755 if source_mode & 0o111 else 0o644
                info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
                info.create_system = 3
                info.external_attr = mode << 16
                info.compress_type = zipfile.ZIP_DEFLATED
                archive.writestr(info, path.read_bytes(), compress_type=zipfile.ZIP_DEFLATED)
    temporary_zip.replace(output)


def install_locked_dependencies(staging: Path, requirements: Path, *, adapter: bool) -> None:
    export_args = [
        "uv", "export", "--project", str(PROJECT), "--locked", "--no-dev", "--no-emit-project",
        "--format", "requirements.txt", "--output-file", str(requirements),
    ]
    if adapter:
        export_args.extend(("--only-group", "adapter"))
    run(*export_args, quiet=True)
    run(
        "uv", "pip", "install", "--python-platform", "aarch64-manylinux2014", "--python-version", "3.13",
        "--target", str(staging), "--only-binary", ":all:", "--require-hashes", "--requirements", str(requirements),
    )


def write_otel_launcher(staging: Path) -> None:
    launcher_source = (
        "#!/usr/bin/env python3\n"
        "from opentelemetry.instrumentation.auto_instrumentation import run\n"
        "run()\n"
    )
    for launcher in (staging / "opentelemetry-instrument", staging / "bin" / "opentelemetry-instrument"):
        launcher.parent.mkdir(parents=True, exist_ok=True)
        launcher.write_text(launcher_source, encoding="utf-8")
        launcher.chmod(0o755)


def sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def named_digest(files: dict[str, bytes]) -> str:
    value = {name: sha256(raw) for name, raw in sorted(files.items())}
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8"))


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument(
        "--adapter-source",
        type=Path,
        help="trusted physical alarm_adapter.py to package alongside the Runtime",
    )
    parser.add_argument(
        "--adapter-output",
        type=Path,
        default=ADAPTER_OUTPUT,
        help="adapter ZIP destination (requires --adapter-source)",
    )
    args = parser.parse_args(argv)
    if args.adapter_output != ADAPTER_OUTPUT and args.adapter_source is None:
        parser.error("--adapter-output requires --adapter-source")
    if sys.version_info < (3, 13) or sys.version_info >= (3, 14):
        raise SystemExit(
            f"Python 3.13 is required to run the package command; got {sys.version.split()[0]}"
        )

    with tempfile.TemporaryDirectory(prefix="incident-triage-agent-") as temporary:
        temporary_root = Path(temporary)
        revision = package_revision()
        sys.path.insert(0, str(PROJECT))
        from prompt import PROMPT_SHA256

        runtime_staging = temporary_root / "runtime"
        runtime_requirements = temporary_root / "runtime-requirements.txt"
        runtime_staging.mkdir()
        install_locked_dependencies(runtime_staging, runtime_requirements, adapter=False)
        for module in RUNTIME_MODULES:
            shutil.copy2(PROJECT / module, runtime_staging / module)
        # Keep the exact lock and project metadata beside the installed wheels.
        # The Phase 20 package runner authenticates these bytes and refuses to
        # satisfy a missing dependency from its trusted driver environment.
        shutil.copy2(PROJECT / "pyproject.toml", runtime_staging / "pyproject.toml")
        shutil.copy2(PROJECT / "uv.lock", runtime_staging / "uv.lock")
        write_otel_launcher(runtime_staging)
        runtime_sources = {
            module: (runtime_staging / module).read_bytes()
            for module in RUNTIME_MODULES
        }
        runtime_dependencies = {
            name: (runtime_staging / name).read_bytes()
            for name in ("pyproject.toml", "uv.lock")
        }
        (runtime_staging / "agent-manifest.json").write_text(
            json.dumps(
                {
                    "schemaVersion": 2,
                    "sourceRevision": revision,
                    "promptSha256": PROMPT_SHA256,
                    "runtimeSourceFiles": {
                        name: sha256((runtime_staging / name).read_bytes())
                        for name in RUNTIME_MODULES
                    },
                    "dependencyFiles": {
                        name: sha256(raw) for name, raw in sorted(runtime_dependencies.items())
                    },
                    "runtimeSourceSha256": named_digest({f"agent/{name}": raw for name, raw in runtime_sources.items()}),
                    "dependencySha256": named_digest({f"agent/{name}": raw for name, raw in runtime_dependencies.items()}),
                },
                sort_keys=True,
                separators=(",", ":"),
            ) + "\n",
            encoding="utf-8",
        )
        write_zip(runtime_staging, OUTPUT)

        if args.adapter_source is not None:
            adapter_source = args.adapter_source.resolve()
            if adapter_source.is_symlink() or not adapter_source.is_file():
                raise SystemExit(f"adapter source is unavailable or is a symlink: {adapter_source}")
            adapter_staging = temporary_root / "adapter"
            adapter_requirements = temporary_root / "adapter-requirements.txt"
            adapter_staging.mkdir()
            install_locked_dependencies(adapter_staging, adapter_requirements, adapter=True)
            shutil.copy2(adapter_source, adapter_staging / "alarm_adapter.py")
            write_zip(adapter_staging, args.adapter_output.resolve())

    print(f"Wrote {OUTPUT} ({OUTPUT.stat().st_size} bytes)")
    if args.adapter_source is not None:
        adapter_output = args.adapter_output.resolve()
        print(f"Wrote {adapter_output} ({adapter_output.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
