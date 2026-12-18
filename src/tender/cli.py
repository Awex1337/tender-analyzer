"""Command line interface entry point (temporary stub).

Real argument parsing with :mod:`argparse` is implemented in a separate task;
for now the module only provides the console script target.
"""

from __future__ import annotations


def main(argv: list[str] | None = None) -> int:
    """Run the CLI.

    Args:
        argv: Command line arguments (reserved for future argparse support).

    Returns:
        Process exit code; always ``0`` for the current stub implementation.
    """
    print("CLI ещё не реализован")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
