"""A stand-in user center for the browser fixtures that run a real server with AUTH_MODE=remote."""

import core.foundation.auth.login.account_identity as account_identity


def install_user_center_stub(app, *, anonymous_as: str | None = None) -> None:
    """Vouch for every Bearer token as the user it names.

    ``anonymous_as`` signs in requests that carry no credential, for pages with no login of
    their own.
    """

    async def verify(token: str):
        return {
            "user_center_id": token, "username": token, "email": None, "avatar_url": None,
        }, False

    account_identity.verify_bearer = verify
    if anonymous_as:
        app.add_middleware(_DefaultBearer, token=anonymous_as)


class _DefaultBearer:
    def __init__(self, app, token: str):
        self.app = app
        self.header = (b"authorization", f"Bearer {token}".encode())

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and not any(k == b"authorization" for k, _ in scope["headers"]):
            scope = {**scope, "headers": [*scope["headers"], self.header]}
        await self.app(scope, receive, send)
