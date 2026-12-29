"""``kronllm`` en otro proceso, con su propia carpeta de datos: lo que hace quien instala."""

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).parent.parent
PROGRAM = [sys.executable, "-c", "import sys; from config.cli import main; sys.exit(main())"]


def kronllm(data: Path, *arguments: str | Path) -> tuple[int, str, str]:
    """Sin nada de la suite: ni sus variables ``KRONLLM_`` ni su base."""
    environment = {name: value for name, value in os.environ.items() if name[:7] != "KRONLLM"}
    environment.pop("DJANGO_SETTINGS_MODULE", None)
    environment |= {"KRONLLM_DATA_DIR": str(data), "PYTHONUTF8": "1"}
    done = subprocess.run(
        [*PROGRAM, *map(str, arguments)],
        capture_output=True,
        encoding="utf-8",
        env=environment,
        cwd=ROOT,
        check=False,
    )
    return done.returncode, done.stdout, done.stderr
