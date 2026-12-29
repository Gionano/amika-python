"""Independent console-subsystem binary launched with CREATE_NO_WINDOW and inherited pipes."""

import sys

from amika.updates.helper import main


if __name__ == '__main__':
    raise SystemExit(main(sys.argv[1:]))
