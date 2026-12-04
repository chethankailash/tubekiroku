"""TubeKiroku: a self-hosted MCP server for YouTube transcripts."""

__version__ = "0.1.0"


def main() -> None:
    from tubekiroku.cli import main as cli_main

    cli_main()
