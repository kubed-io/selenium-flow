"""Allow ``python -m kubed.selenium_flow``."""

from .main import cli

if __name__ == "__main__":
    raise SystemExit(cli())
