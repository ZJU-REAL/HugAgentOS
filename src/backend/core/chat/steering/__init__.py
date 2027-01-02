"""An instruction sent while a turn is running.

``queue.py`` stores and orders them, ``hook.py`` delivers one at the next safe point of the
agent loop. What it does to the chat is ``core.chat.worker.reply.steering``.
"""
