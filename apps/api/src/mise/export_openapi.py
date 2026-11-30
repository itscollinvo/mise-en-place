"""Print the app's OpenAPI document to stdout: python -m mise.export_openapi."""

import json
import sys

from mise.main import create_app


def main() -> int:
    sys.stdout.write(json.dumps(create_app().openapi(), indent=2, sort_keys=True) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
