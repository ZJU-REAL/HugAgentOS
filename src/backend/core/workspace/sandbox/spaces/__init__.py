"""How an account's files and skills reach a sandbox: mounted, or copied and kept in step.

Start with ``transport.py``, which picks the way from the deployment's configuration:
``host_directory.py``, ``object_fs.py``, ``kubernetes.py`` (mounts) or ``sync`` (copies).
``mounts.py`` turns the account's grants into volumes and a revision; ``grant_check.py`` compares
that revision before every use, so a changed permission retires the sandbox.

Who is granted which space is decided in ``core/workspace/files/spaces``.
"""
