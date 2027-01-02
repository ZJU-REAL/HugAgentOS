"""Number the sources in tool results so the model can cite them.

``hook`` runs after every tool call and hands the text to ``anchor``; ``extraction`` finds the
citable items, guided by the per-tool specs in ``tool_specs``; ``allocator`` hands out the ids and
remembers which call they belong to, and continues the numbering across a chat's turns.
"""
