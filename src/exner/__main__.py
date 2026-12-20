import multiprocessing

if __name__ == "__main__":
    # Exner LM は子プロセスで動かす(lm_worker.py)。配布版(PyInstaller)では子プロセスもこの exe から起きるので、
    # 本体の処理(app.main)より前に、子プロセスなら子プロセスの仕事だけして終わる
    multiprocessing.freeze_support()
    from exner.app import main

    main()
