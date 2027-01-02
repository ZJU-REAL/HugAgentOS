"""Projects: a folder with instructions, an environment and chats of its own.

- ``edition``  — the service and scope of this edition; ``base`` and ``personal_scope`` are the shared ones
- ``scope``    — what a chat of a project carries into its turn; read on every turn
- ``instructions`` — the project's AGENTS.md
- ``source``, ``files``, ``capacity`` — reading and writing the folder within its limit
- ``environment/`` — which agents, plugins, skills and MCP servers the project may use
- ``local_workspace``, ``local_resolve`` — projects bound to a folder on the user's machine
- ``access`` and ``api`` — who may name a project, in the web client and with an API key
"""
