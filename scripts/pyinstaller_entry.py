"""PyInstaller entrypoint using absolute package import (avoids relative-import errors)."""

import sys

from gemini_mcp_gateway.cli import main

if __name__ == "__main__":
    sys.exit(main())
