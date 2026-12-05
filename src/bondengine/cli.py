"""Command-line interface (placeholder until P4)."""

from __future__ import annotations

import typer

from bondengine import __version__

app = typer.Typer(add_completion=False, help="Deterministic bond pricing engine.")


@app.command()
def version() -> None:
    """Print the engine version."""
    typer.echo(__version__)


@app.command()
def demo(out: str = "data/samples") -> None:
    """End-to-end demo (implemented in P4/P6)."""
    typer.echo(f"bondengine {__version__}: demo placeholder, output dir {out}")


if __name__ == "__main__":
    app()
