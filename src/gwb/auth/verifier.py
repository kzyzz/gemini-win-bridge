"""Bearer verification for the protected ``/mcp`` endpoint (Task 26).

The bridge issues opaque tokens, not JWTs, so "verifying" a bearer is
asking the issuer whether the token still lives — exactly what the
provider's own registry answers.  :class:`BridgeTokenVerifier` is that
one-line adapter between the SDK's ``TokenVerifier`` protocol and
:class:`~gwb.auth.provider.BridgeProvider.load_access_token` (the
SDK's ``ProviderTokenVerifier`` does the same; one of the two is
enough).
"""

from __future__ import annotations

from mcp.server.auth.provider import AccessToken

from gwb.auth.provider import BridgeProvider


class BridgeTokenVerifier:
    """``verify_token`` = ask the provider's registry."""

    def __init__(self, provider: BridgeProvider) -> None:
        self._provider = provider

    async def verify_token(self, token: str) -> AccessToken | None:
        return await self._provider.load_access_token(token)
