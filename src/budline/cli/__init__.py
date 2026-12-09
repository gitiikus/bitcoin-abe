from budline.cli import ops, people, reports, runners, setup  # noqa: F401
from budline.cli.core import app


def main() -> None:
    app()


__all__ = ["app", "main"]
