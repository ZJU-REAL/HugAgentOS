"""The chat model of an agent run.

``factory`` turns a configured endpoint and a chat mode into a model (``options`` is what that
takes). The other modules are what our models do beyond AgentScope's: ``responses`` the Responses
protocol, ``reasoning_replay`` handing thinking back, ``tool_schemas`` the tools as sent,
``tool_result_media`` pictures from tools, ``tool_call_identity`` missing call ids, ``admission``
the last check before a request leaves.
"""
