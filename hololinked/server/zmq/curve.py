"""CurveZMQ keys for encrypting ZMQ transport over TCP and IPC."""

from __future__ import annotations

import os

from typing import Self

import zmq
import zmq.auth

from pydantic import BaseModel, ConfigDict, SecretStr, field_validator
from zmq.utils import z85


def _validate_z85_key(value: str | bytes) -> str:
    if isinstance(value, bytes):
        value = value.decode("ascii")
    try:
        decoded = z85.decode(value)
    except Exception as ex:  # noqa: BLE001 - z85 raises assorted errors for malformed input
        raise ValueError("CURVE key is not valid Z85") from ex
    if len(value) != 40 or len(decoded) != 32:
        raise ValueError("CURVE key must be a 40 character Z85 encoded 32 byte key")
    return value


def _load_certificate(path: str | os.PathLike) -> tuple[str, str]:
    public_key, secret_key = zmq.auth.load_certificate(os.fspath(path))
    if secret_key is None:
        raise ValueError(f"certificate {path} has no secret key, pass the '.key_secret' file")
    return public_key.decode("ascii"), secret_key.decode("ascii")


class CurveServerKeys(BaseModel):
    """Long-term keypair of a ZMQ server, whose public key is shared with clients."""

    model_config = ConfigDict(frozen=True)

    public_key: str
    secret_key: SecretStr

    @field_validator("public_key", mode="before")
    @classmethod
    def validate_public_key(cls, value: str | bytes) -> str:  # noqa: D102
        return _validate_z85_key(value)

    @field_validator("secret_key", mode="before")
    @classmethod
    def validate_secret_key(cls, value: str | bytes | SecretStr) -> SecretStr:  # noqa: D102
        if isinstance(value, SecretStr):
            value = value.get_secret_value()
        return SecretStr(_validate_z85_key(value))

    @classmethod
    def from_certificate(cls, path: str | os.PathLike) -> Self:
        """Load from a secret certificate file created by `generate_certificates()`."""
        public_key, secret_key = _load_certificate(path)
        return cls(public_key=public_key, secret_key=secret_key)

    @classmethod
    def generate(cls) -> Self:
        """Create a new in-memory keypair."""
        public_key, secret_key = zmq.curve_keypair()
        return cls(public_key=public_key, secret_key=secret_key)


class CurveClientKeys(BaseModel):
    """Keypair of a ZMQ client and the public key of the server it trusts."""

    model_config = ConfigDict(frozen=True)

    server_public_key: str
    public_key: str
    secret_key: SecretStr

    @field_validator("server_public_key", "public_key", mode="before")
    @classmethod
    def validate_public_keys(cls, value: str | bytes) -> str:  # noqa: D102
        return _validate_z85_key(value)

    @field_validator("secret_key", mode="before")
    @classmethod
    def validate_secret_key(cls, value: str | bytes | SecretStr) -> SecretStr:  # noqa: D102
        if isinstance(value, SecretStr):
            value = value.get_secret_value()
        return SecretStr(_validate_z85_key(value))

    @classmethod
    def from_certificate(cls, path: str | os.PathLike, server_public_key: str | bytes) -> Self:
        """Load the client keypair from a secret certificate file created by `generate_certificates()`."""
        public_key, secret_key = _load_certificate(path)
        return cls(server_public_key=server_public_key, public_key=public_key, secret_key=secret_key)

    @classmethod
    def generate(cls, server_public_key: str | bytes) -> Self:
        """Create an ephemeral client keypair, sufficient when the server does not restrict client keys."""
        public_key, secret_key = zmq.curve_keypair()
        return cls(server_public_key=server_public_key, public_key=public_key, secret_key=secret_key)


def generate_certificates(directory: str | os.PathLike, name: str) -> tuple[str, str]:
    """
    Write a new keypair as `<name>.key` (public) and `<name>.key_secret` (secret) into `directory`.

    Returns
    -------
    tuple[str, str]
        paths of the public and the secret certificate files
    """
    os.makedirs(directory, exist_ok=True)
    return zmq.auth.create_certificates(os.fspath(directory), name)


def apply_curve(socket: zmq.Socket, curve: CurveServerKeys | CurveClientKeys, bind: bool) -> None:
    """
    Set CURVE options on a socket, must be called before it binds or connects.

    Raises
    ------
    RuntimeError
        if libzmq was built without CURVE support
    TypeError
        if server keys are given to a connecting socket or client keys to a binding one
    """
    if not zmq.has("curve"):
        raise RuntimeError("libzmq was built without CURVE support, encryption is unavailable")
    if bind:
        if not isinstance(curve, CurveServerKeys):
            raise TypeError(f"a binding socket needs CurveServerKeys, got {type(curve).__name__}")
        socket.curve_server = True
        socket.curve_publickey = curve.public_key.encode("ascii")
        socket.curve_secretkey = curve.secret_key.get_secret_value().encode("ascii")
    else:
        if not isinstance(curve, CurveClientKeys):
            raise TypeError(f"a connecting socket needs CurveClientKeys, got {type(curve).__name__}")
        socket.curve_serverkey = curve.server_public_key.encode("ascii")
        socket.curve_publickey = curve.public_key.encode("ascii")
        socket.curve_secretkey = curve.secret_key.get_secret_value().encode("ascii")


__all__ = [
    CurveServerKeys.__name__,
    CurveClientKeys.__name__,
    generate_certificates.__name__,
    apply_curve.__name__,
]
