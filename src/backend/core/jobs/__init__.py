"""Batch jobs: a script the agent submits, run in the sandbox over a ledger of items.

``tool_operations.py`` is the ``run_job`` tool, ``lifecycle.py`` starts, resumes and cancels a
job, ``store.py`` keeps jobs and their items, ``attempts.py`` says which process runs one.
A finished job wakes its chat through ``core.chat.worker.job_wakeup``.
"""
