from multiprocessing import freeze_support

if __name__ == "__main__":
    from amika.desktop.windowed import ensure_streams
    ensure_streams()
    # PyInstaller must dispatch spawned workers before parsing GUI options.
    freeze_support()
    from amika.__main__ import main
    raise SystemExit(main())
