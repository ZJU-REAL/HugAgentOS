"""Windows-only implementation details of the low-integrity sandbox.

Deliberately empty: :mod:`ffi` refuses to import off Windows, so re-exporting it here would
make the package unimportable on the hosts that test the pure-Python parts.
"""
