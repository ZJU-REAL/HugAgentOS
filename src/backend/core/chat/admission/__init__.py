"""From a request to an accepted run: who asks, which agent and capabilities answer, may it start.

Read ``start.py`` first. ``sequencer.py`` holds the transaction that gives a chat its one
writer; every entry that starts a turn (reruns, channels, schedules, wake-ups) goes through it.
``session_context.py`` prepares the chat and its history, ``request_context.py`` the context
the agent gets.
"""
