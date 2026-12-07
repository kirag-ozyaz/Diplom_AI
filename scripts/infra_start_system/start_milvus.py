"""Запуск Milvus standalone: docker compose up -d в infra/milvus.

Диагностика после сбоя: scripts/infra_start_system/start_milvus_logs.py (см. infra/milvus/Storage.md).
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

_INFRA = Path(__file__).resolve().parent
_SCRIPTS = _INFRA.parent
for _p in (_SCRIPTS / "lib", _INFRA):
    sys.path.insert(0, str(_p))
from notebook_bootstrap import find_project_root  # noqa: E402

SCRIPTS_DIR = _INFRA


def start_milvus(*, root: Path | None = None, skip_compute_bootstrap: bool = False) -> int:
    """Start milvus."""
    project_root = find_project_root(root)

    if not skip_compute_bootstrap:
        sys.path.insert(0, str(SCRIPTS_DIR))
        from compute_detect import ensure_runtime_config  # noqa: E402

        ensure_runtime_config(apply=True, print_report=True)
        print()

    milvus_dir = project_root / "infra" / "milvus"
    compose_file = milvus_dir / "docker-compose.yml"
    if not compose_file.is_file():
        print(f"Не найден файл: {compose_file}", file=sys.stderr)
        return 1

    print(f"Каталог compose: {milvus_dir}")
    up = subprocess.run(
        ["docker", "compose", "up", "-d"],
        cwd=milvus_dir,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if up.returncode != 0:
        print(
            "Ошибка docker compose. Проверьте, что Docker Desktop запущен.",
            file=sys.stderr,
        )
        return up.returncode

    subprocess.run(
        ["docker", "compose", "ps"],
        cwd=milvus_dir,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    return 0


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Запуск Milvus (docker compose up -d).")
    parser.add_argument(
        "--skip-compute-bootstrap",
        action="store_true",
        help="Не вызывать compute_detect (если конфиг уже синхронизирован, напр. из start_report_docker)",
    )
    args = parser.parse_args()
    raise SystemExit(start_milvus(skip_compute_bootstrap=args.skip_compute_bootstrap))
