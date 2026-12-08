"""Start Wisc from source or a packaged bundle."""


def _report_early_startup_error(error: BaseException) -> None:
    """Persist and surface startup failures that happen before the Qt UI is ready."""
    from pathlib import Path
    import subprocess
    import sys
    import time
    import traceback

    formatted = "".join(traceback.format_exception(type(error), error, error.__traceback__))
    try:
        from wisc.core.credentials import redact_credentials

        formatted = redact_credentials(formatted)
    except Exception:
        pass
    if sys.stderr is not None:
        try:
            sys.stderr.write(formatted)
            sys.stderr.flush()
        except Exception:
            pass

    log_path: Path | None = None
    try:
        from wisc.core.storage import get_data_dir

        log_dir = get_data_dir()
    except Exception:
        log_dir = Path.home()
    try:
        log_path = log_dir / "launcher-errors.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        timestamp = time.strftime("%Y-%m-%d %H:%M:%S")
        with log_path.open("a", encoding="utf-8") as stream:
            stream.write(f"[{timestamp}]\nEarly startup error:\n{formatted.rstrip()}\n\n")
    except Exception:
        log_path = None

    if sys.platform == "darwin" and "--smoke-test" not in sys.argv:
        detail = f"\n\nDetails logged to:\n{log_path}" if log_path is not None else ""
        message = f"Wisc encountered an unexpected error while starting:\n\n{type(error).__name__}: {error}{detail}"
        escaped = message.replace("\\", "\\\\").replace('"', '\\"')
        try:
            subprocess.run(
                ["osascript", "-e", f'display alert "Wisc — Startup Error" message "{escaped}" as critical'],
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except Exception:
            pass


if __name__ == "__main__":
    from multiprocessing import freeze_support
    from time import perf_counter
    import sys

    freeze_support()
    started = perf_counter()

    try:
        from wisc.services import updates

        updates.startup_guard()

        from wisc.app import run

        run(started)
    except SystemExit:
        raise
    except Exception as error:
        _report_early_startup_error(error)
        sys.exit(1)
