"""Use the release installer's data directory and Windows launcher marker."""

from multiprocessing import freeze_support

if __name__ == "__main__":
    freeze_support()
    from amika.__main__ import main
    raise SystemExit(main(prototype=False))
