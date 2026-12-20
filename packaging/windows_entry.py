"""PyInstaller entry point for the standalone Windows executable."""

from ramusb.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
