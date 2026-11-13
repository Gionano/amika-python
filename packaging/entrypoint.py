from multiprocessing import freeze_support

if __name__ == "__main__":
    # PyInstaller must dispatch spawned workers before parsing GUI options.
    freeze_support()
    from amika.__main__ import main
    raise SystemExit(main())
