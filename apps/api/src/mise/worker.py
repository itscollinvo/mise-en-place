"""Worker entrypoint stub. The real job loop lands in JYR-10."""

import logging
import sys


def main() -> int:
    logging.basicConfig(level=logging.INFO)
    logging.getLogger("mise.worker").info("worker started")
    return 0


if __name__ == "__main__":
    sys.exit(main())
