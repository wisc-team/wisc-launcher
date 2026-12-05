"""Start Wisc from source or a Windows package."""

if __name__ == "__main__":
    from multiprocessing import freeze_support
    from time import perf_counter

    freeze_support()
    started = perf_counter()

    from wisc.services import updates

    updates.startup_guard()

    from wisc.app import run

    run(started)
