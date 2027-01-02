"""The services a sandbox can run on, all behind ``sandbox/protocol.py``.

``sandbox/factory.py`` picks one from ``SANDBOX_PROVIDER``: ``script_runner`` (this machine or the
runner container, over HTTP), ``opensandbox`` or ``cube`` (remote containers and MicroVMs). Start
with ``base.py``, which holds what they share; ``edition.py`` names the OpenSandbox class of this
edition. Which provider serves a conversation is ``sandbox/sessions/router.py``'s decision, and
whether a command may run at all is decided in ``sandbox/permissions``.
"""
