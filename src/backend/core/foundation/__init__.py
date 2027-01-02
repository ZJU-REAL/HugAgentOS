"""What every other package of core stands on, and nothing about agents, chats or files.

Lowest first: ``config`` (settings and system configuration), ``infra`` (logging, Redis, processes,
concurrency), ``db`` (engine, models, repositories, upgrades), ``harness`` (hooks, events and the
registry through which higher packages supply lower ones), ``auth`` (accounts, sign-in, API keys,
permissions) and ``observability`` (what a run leaves in the database).
"""
