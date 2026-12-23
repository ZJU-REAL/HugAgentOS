"""Community API providers."""
EE_ROUTERS = ()


def __getattr__(name):
    if name == "router":
        from api.personal_agents import router
        return router
    raise AttributeError(name)


def gateway_service(db):
    return None
