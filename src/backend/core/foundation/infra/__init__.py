"""Technical building blocks without business rules.

Shared state and signals: ``redis``, ``ephemeral`` (short-lived keys), ``change_signal`` (wake
watchers in other processes). Requests: ``logging``, ``responses``, ``exceptions``. The folders
group the rest: ``concurrency``, ``network``, ``text``, ``host_os``, ``local_runtime`` (the
sidecar processes of a desktop install) and ``probes`` (connection tests of external services).
"""
