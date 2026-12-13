"""Allow running `python -m my_brain`."""

from my_brain.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
