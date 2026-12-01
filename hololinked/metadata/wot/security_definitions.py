"""Implements security scheme definitions for the TD."""

from __future__ import annotations

from typing import Optional

from pydantic import Field

from hololinked.metadata.wot.base import WoTSchema


class SecurityScheme(WoTSchema):
    """
    Subclass from here to implement Security Scheme metadata.

    https://www.w3.org/TR/wot-thing-description11/#sec-security-vocabulary-definition
    """

    name: str = ""
    scheme: Optional[str] = None
    description: Optional[str] = None
    descriptions: Optional[dict[str, str]] = None
    proxy: Optional[str] = None

    def __init__(self):
        super().__init__()

    def build(self):
        """Populate the security scheme metadata."""
        raise NotImplementedError("Please implement specific security scheme builders")


class NoSecurityScheme(SecurityScheme):
    """No Security Scheme."""

    def build(  # noqa: D102
        self,
        name: str = "nosec",
        description: str = "currently no security scheme supported",
    ):
        self.name = name
        self.scheme = "nosec"
        self.description = description


class BasicSecurityScheme(SecurityScheme):
    """Basic Security Scheme - username and password."""

    in_: str = Field(default="header", alias="in")

    def build(  # ty: ignore[invalid-method-override]
        self,
        name: str = "basic",
        description: str = "HTTP Basic Authentication",
        in_: str = "header",
    ) -> None:
        """
        Populate the security scheme metadata.

        Parameters
        ----------
        name: str
            name of the security scheme, default `basic`
        description: str
            a human readable description of the security scheme
        in_: str
            location of the credentials, default `header`
        """
        self.name = name
        self.scheme = "basic"
        self.description = description
        self.in_ = in_


class APIKeySecurityScheme(SecurityScheme):
    """API Key Security Scheme."""

    in_: str = Field(default="header", alias="in")

    def build(  # ty: ignore[invalid-method-override]
        self,
        name: str = "apikey",
        description: str = "API Key Authentication",
        in_: str = "header",
    ) -> None:
        """
        Populate the security scheme metadata.

        Parameters
        ----------
        name: str
            name of the security scheme, default `apikey`
        description: str
            a human readable description of the security scheme
        in_: str
            location of the API key, default `header`
        """
        self.name = name
        self.description = description
        self.scheme = "apikey"
        self.in_ = in_


class OIDCSecurityScheme(SecurityScheme):
    """OIDC Security Scheme."""

    scheme: str = "oauth2"
    token: str = ""
    scopes: list[str] = Field(default_factory=list)

    def build(  # noqa: D102 # ty: ignore[invalid-method-override]
        self,
        token_url: str,
        name: str = "oidc",
        description: str = "OpenID Connect Authentication",
        scopes: list[str] | None = ["openid"],
    ) -> None:
        """
        Populate the OIDC security scheme metadata.

        Parameters
        ----------
        token_url: str
            the URL to obtain the OIDC token
        name: str
            name of the security scheme, default `oidc`
        description: str
            a human readable description of the security scheme
        scopes: list[str] | None
            list of OAuth2 scopes, default `["openid"]`
        """
        self.scheme = "oauth2"
        self.name = name
        self.description = description
        self.token = token_url
        if scopes is not None:
            self.scopes = scopes
