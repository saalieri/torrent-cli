from __future__ import annotations

import signal
import traceback

from torrent_cli.daemon.app import DaemonRuntime
from torrent_cli.engine.alerts import redact_sensitive


def main() -> int:
    runtime = DaemonRuntime()
    try:
        runtime.initialize()
        signal.signal(signal.SIGINT, lambda *_: runtime.request_shutdown())
        if hasattr(signal, "SIGTERM"):
            signal.signal(signal.SIGTERM, lambda *_: runtime.request_shutdown())
        runtime.run()
        return 0
    except Exception as exc:
        runtime.logger.error(
            "daemon terminated during startup/runtime: %s\n%s",
            redact_sensitive(str(exc)),
            redact_sensitive(traceback.format_exc()),
        )
        # An unexpected main-loop failure should leave an explicit failed job
        # when persistence is still available. ``close`` will then only clean
        # up the handle; graceful signals continue to use INTERRUPTED.
        try:
            runtime.fail_active_jobs(exc)
        except Exception as failure_exc:
            runtime.logger.error(
                "unable to fail active job after daemon error: %s\n%s",
                redact_sensitive(str(failure_exc)),
                redact_sensitive(traceback.format_exc()),
            )
        return 1
    finally:
        runtime.close()


if __name__ == "__main__":
    raise SystemExit(main())
