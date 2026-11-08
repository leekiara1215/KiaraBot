"""KiaraBot desktop (native) stack tooling.

This package implements the native macOS/Linux desktop first layer described in
``docs/plans/cross-platform-launcher.md`` sections 5, 6, 8A and 10 (L1):

* an owned, private install tree under ``<repo>/data/desktop`` (override with
  ``--data-dir``) holding every generated config, certificate, password, log and
  state document;
* an idempotent/recoverable install engine that drives the real PostgreSQL 16.4
  private cluster, the four per-service databases, the offline identity bootstrap
  CLI and the service configuration publication;
* a supervisor that starts and stops the five target services (identity, runtime,
  scheduler, model, control) in dependency order with real readiness probes;
* a same-origin HTTPS gateway (``https://localhost:8443``) that serves
  ``panel/dist`` and proxies ``/api/*`` plus the ``/ws/*`` WebSocket upgrade to the
  local Control endpoint;
* a ``kiarabot.py`` CLI (install/start/stop/status/doctor/gateway/smoke).

The package is standard library only (no third-party runtime dependency) and is
deliberately separate from ``scripts/local`` (development reference stack) and
from the Rust launcher (which owns the frozen install-state v1 document schema
that this package reads and writes).
"""

__all__ = ["__version__"]

__version__ = "0.1.0"
