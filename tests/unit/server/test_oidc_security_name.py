from unittest.mock import MagicMock, patch

from hololinked.server.security import OIDCSecurity


def test_oidc_security_gets_a_unique_default_name():
    with patch.object(OIDCSecurity, "_get_jwk_client", staticmethod(lambda **kwargs: MagicMock())):
        first = OIDCSecurity(issuer="https://issuer.test", audience="test")
        second = OIDCSecurity(issuer="https://issuer.test", audience="test")
        named = OIDCSecurity(issuer="https://issuer.test", audience="test", name="custom")

    assert first.name.startswith("oidc-")
    assert first.name != second.name
    assert named.name == "custom"
