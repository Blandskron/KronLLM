"""La orden ``kronllm``. Todavía solo dice su versión: el servidor llega en la etapa E1."""

import argparse
from collections.abc import Sequence
from importlib.metadata import version


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="kronllm", description="KronLLM by BLANDSKRON")
    parser.add_argument("--version", action="version", version=f"kronllm {version('kronllm')}")
    parser.parse_args(argv)
    parser.print_help()
    return 0
