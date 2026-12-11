"""Configuration management for UniFi MCP server using pydantic-settings."""

from __future__ import annotations

import concurrent.futures
import enum
import functools
import ipaddress
import logging
import re
import socket
import threading
import time

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings

logger = logging.getLogger(__name__)

# Cap DNS resolution so a bad host can't hang startup. Two seconds is enough
# for LAN lookups and short enough that a misconfigured host fails fast.
_DNS_LOOKUP_TIMEOUT_S = 2.0
# A stuck system resolver may outlive its caller, but must not accumulate workers.
_DNS_WORKER_SLOT = threading.BoundedSemaphore(1)

# Canonical fingerprint form: 64 lowercase hex chars, no separators. The
# accepted input form additionally allows colon separators and any case.
_FINGERPRINT_RE = re.compile(r"^[0-9a-f]{64}$")

# Site identifiers are interpolated into the Network ``_path_prefix`` at
# client construction. Restricting them at load time keeps a hostile env
# var (e.g. ``UNIFI_NETWORK_SITE=bad/site``) from rewriting the prefix
# itself, ahead of the per-request ``_segment`` defense. See #145.
_SITE_RE = re.compile(r"^[A-Za-z0-9_-]+$")

# The Network Integration API identifies sites by UUID, a distinct identifier
# space from the legacy slug site (``_SITE_RE``). The configured UUID is
# interpolated into per-site Integration paths, so it is constrained at load
# time ahead of the per-request ``_segment`` defense. See #408.
_UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


def _normalize_fingerprint(raw: str) -> str:
    """Return canonical sha256 fingerprint (64 lowercase hex chars, no colons).

    Accepts the openssl output form (``aa:bb:...``) and the colon-stripped
    form, in any case. Raises ``ValueError`` for anything that doesn't
    contain exactly 64 hex digits.
    """
    stripped = raw.replace(":", "").strip().lower()
    if not _FINGERPRINT_RE.match(stripped):
        raise ValueError(
            f"expected sha256 fingerprint as 64 hex chars (colons optional, case-insensitive); got {raw!r}"
        )
    return stripped


class UniFiMode(enum.StrEnum):
    """Server operation mode."""

    READONLY = "readonly"
    READWRITE = "readwrite"


class ToolProfile(enum.StrEnum):
    """API family whose tools are exposed to MCP clients."""

    ALL = "all"
    NETWORK = "network"
    NETWORK_INTEGRATION = "network_integration"
    PROTECT = "protect"
    SITE_MANAGER = "site_manager"


class UniFiConfig(BaseSettings):
    """Configuration loaded from environment variables and .env file."""

    model_config = {"env_file": ".env", "env_file_encoding": "utf-8", "extra": "ignore"}

    # Mode
    unifi_mode: UniFiMode = UniFiMode.READONLY
    unifi_tools: ToolProfile = ToolProfile.ALL

    # Network API
    unifi_network_host: str = "192.168.1.1"
    unifi_network_port: int = Field(default=443, ge=1, le=65535)
    unifi_network_api: SecretStr | None = None
    unifi_network_site: str = "default"
    unifi_network_verify_ssl: bool = False
    unifi_network_cert_fingerprint: str | None = None

    # Network Integration API — the official ``/proxy/network/integration/v1/``
    # surface on the same appliance as the legacy controller. Reuses the
    # Network host/port/key/TLS config; only the opt-out flag and a UUID site
    # id are distinct. See #408.
    unifi_network_integration_enabled: bool = True
    unifi_network_integration_site: str | None = None

    # Protect API
    unifi_protect_host: str | None = None
    unifi_protect_port: int = Field(default=443, ge=1, le=65535)
    unifi_protect_api: SecretStr | None = None
    unifi_protect_verify_ssl: bool = False
    unifi_protect_cert_fingerprint: str | None = None

    # Site Manager API
    unifi_site_manager_api: SecretStr | None = None

    # General
    unifi_request_timeout: int = Field(default=30, gt=0)
    unifi_max_retries: int = Field(default=3, ge=0)
    # Hard ceiling on ``limit`` for any list tool that accepts one. Caps both
    # the upstream payload size and the agent context the response will
    # consume. Default matches the largest practical page size on UniFi
    # controllers; operators can lower it but not silently raise it past a
    # tool's own per-call validation. See #151.
    unifi_max_list_items: int = Field(default=1000, gt=0)
    # Hard ceiling on ``offset`` for paginated list tools. Stops an agent (or
    # a prompt-injected one) from issuing requests that walk an unbounded
    # cursor space on a controller whose data set is far smaller. See #151.
    unifi_max_list_offset: int = Field(default=100_000, ge=0)
    # Cap raw-byte responses to keep a malicious or misconfigured request
    # from OOMing the server. Video exports and snapshots have very different
    # expected-size distributions (exports: tens to hundreds of MB; snapshots:
    # single MB), so they get independent caps.
    unifi_max_export_bytes: int = Field(default=500 * 1024 * 1024, gt=0)
    unifi_max_snapshot_bytes: int = Field(default=50 * 1024 * 1024, gt=0)
    # When true, full untouched HTTP error bodies are logged at DEBUG. The
    # default redacts sensitive keys (passphrases, secrets, tokens) before
    # logging so a DEBUG-level sink doesn't capture reflected credentials.
    # See #148.
    unifi_log_raw_bodies: bool = False

    @field_validator("unifi_network_cert_fingerprint", "unifi_protect_cert_fingerprint", mode="before")
    @classmethod
    def _validate_fingerprint(cls, value: object) -> str | None:
        """Reject malformed fingerprints at load time.

        Empty/blank strings normalize to ``None`` so an unset env var doesn't
        trip the validator. Non-string non-None values raise.
        """
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("fingerprint must be a string")
        if not value.strip():
            return None
        return _normalize_fingerprint(value)

    @field_validator("unifi_network_site")
    @classmethod
    def _validate_site(cls, value: str) -> str:
        """Reject site identifiers that could rewrite the Network path prefix.

        ``unifi_network_site`` is interpolated into ``_path_prefix`` at
        ``NetworkClient`` construction; an unconstrained value like
        ``default/../foo`` or ``default?evil=1`` would reshape the prefix
        before any per-request ``_segment`` gate runs. See #145.
        """
        if not _SITE_RE.match(value):
            raise ValueError(f"invalid unifi_network_site {value!r}: expected one or more chars from [A-Za-z0-9_-]")
        return value

    @field_validator("unifi_network_integration_site", mode="before")
    @classmethod
    def _validate_integration_site(cls, value: object) -> str | None:
        """Reject a Network Integration site id that isn't a UUID.

        Empty/blank strings normalize to ``None`` (mirroring
        ``_validate_fingerprint``) so an unset env var doesn't trip the
        validator and the client falls back to auto-discovery. A set value is
        interpolated into the per-site Integration path prefix, so it is
        constrained to the UUID form here, ahead of the per-request
        ``_segment`` gate. ``_SITE_RE`` (the legacy slug space) is the wrong
        validator for this identifier. See #408.
        """
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("unifi_network_integration_site must be a string")
        if not value.strip():
            return None
        if not _UUID_RE.match(value):
            raise ValueError(f"invalid unifi_network_integration_site {value!r}: expected a UUID")
        return value

    @model_validator(mode="after")
    def _default_protect_host(self) -> UniFiConfig:
        """Default Protect host to Network host when not explicitly set.

        WARNING: on deployments where Protect runs on a separate NVR (e.g.
        UCK-G2-Plus on a different IP from the gateway), leaving
        ``UNIFI_PROTECT_HOST`` unset points Protect at the wrong device.
        ``validate_connection`` then fails, and all Protect tools deregister
        at startup. See #104 for the lifespan-level diagnostic.

        When the fallback fires *and* a Protect API key is configured, emit
        an INFO log so the operator can see that the default was applied and
        decide whether it matches their topology.
        """
        if self.unifi_protect_host is None:
            if self.unifi_protect_api is not None:
                logger.info(
                    "UNIFI_PROTECT_HOST not set; defaulting to UNIFI_NETWORK_HOST=%s. "
                    "If Protect runs on a different device (e.g. a separate UCK NVR), "
                    "set UNIFI_PROTECT_HOST explicitly to avoid a silent "
                    "validate_connection failure.",
                    self.unifi_network_host,
                )
            self.unifi_protect_host = self.unifi_network_host
        return self

    @model_validator(mode="after")
    def _audit_tls_posture(self) -> UniFiConfig:
        """Audit the startup TLS posture per service that ships an API key.

        For each service with ``verify_ssl=False`` and no pin:

        1. Unconditional WARN — the API key is shipped over a connection with
           no identity check.
        2. If the host resolves to a non-private/non-loopback address, the
           key would cross an untrusted path, so this **refuses to start**
           (see ``_audit_service_tls``) rather than only warning. A private,
           loopback, or link-local host stays permissible (WARN only) for the
           common home-controller case.
        3. A DNS *name* that fails to resolve **refuses to start** as well, so
           an attacker who forces resolution to fail (SERVFAIL/timeout) cannot
           skip the non-private check. IP-literal hosts never hit DNS, so they
           are always classified by step 2.

        Pinning (``*_cert_fingerprint``) suppresses all of the above because
        the pin provides identity even with chain/hostname verification
        disabled. Services without an API key are skipped — their tools never
        register, so the audit would be noise.
        """
        if self.unifi_network_api is not None:
            self._audit_service_tls(
                "Network",
                host=self.unifi_network_host,
                verify_ssl=self.unifi_network_verify_ssl,
                fingerprint=self.unifi_network_cert_fingerprint,
            )
        if self.unifi_protect_api is not None:
            self._audit_service_tls(
                "Protect",
                host=self.unifi_protect_host or self.unifi_network_host,
                verify_ssl=self.unifi_protect_verify_ssl,
                fingerprint=self.unifi_protect_cert_fingerprint,
            )
        return self

    @staticmethod
    def _audit_service_tls(service: str, *, host: str, verify_ssl: bool, fingerprint: str | None) -> None:
        """Audit one service's TLS posture, failing closed for public hosts.

        See ``_audit_tls_posture``. Raises ``ValueError`` (surfaced as a
        ``ValidationError`` by the model validator) when ``host`` resolves to
        any non-private address without ``verify_ssl`` or a pin, and also when a
        DNS *name* host cannot be resolved at all — so an attacker who can force
        resolution to fail (SERVFAIL/timeout) cannot skip the check. IP-literal
        hosts bypass DNS in ``_resolve_host``, so they never reach the
        resolution-failure path and are always classified.
        """
        if verify_ssl or fingerprint is not None:
            return
        logger.warning(
            "verify_ssl=False for %s; API key is sent over unverified TLS to %s",
            service,
            host,
        )
        try:
            resolved = _resolve_host(host)
        except (OSError, ValueError) as exc:
            raise ValueError(
                f"refusing to start: could not resolve {service} host {host!r} ({exc}) to confirm it is "
                f"private, and verify_ssl=False would send the X-API-Key over unverified TLS. Failing closed "
                f"so a network-path attacker cannot skip the check by forcing resolution to fail. Set "
                f"UNIFI_{service.upper()}_VERIFY_SSL=true, pin the cert via UNIFI_{service.upper()}_CERT_FINGERPRINT, "
                f"or use a private/loopback host."
            ) from exc
        non_private = _first_non_private(resolved)
        if non_private is not None:
            raise ValueError(
                f"refusing to start: verify_ssl=False with non-private {service} host {host!r} "
                f"(resolves to {non_private}) would send the X-API-Key over unverified TLS, exposing "
                f"it to a network-path attacker. Set UNIFI_{service.upper()}_VERIFY_SSL=true, pin the "
                f"cert via UNIFI_{service.upper()}_CERT_FINGERPRINT, or use a private/loopback host."
            )

    @property
    def writes_enabled(self) -> bool:
        """Whether write tools are enabled.

        True only when ``UNIFI_MODE=readwrite`` is set explicitly. The default
        ``readonly`` mode leaves the server in a safe, mutation-free posture.
        """
        return self.unifi_mode == UniFiMode.READWRITE

    @property
    def network_enabled(self) -> bool:
        """Whether Network API is configured."""
        return self.unifi_network_api is not None

    @property
    def protect_enabled(self) -> bool:
        """Whether Protect API is configured."""
        return self.unifi_protect_api is not None

    @property
    def site_manager_enabled(self) -> bool:
        """Whether Site Manager API is configured."""
        return self.unifi_site_manager_api is not None

    @property
    def network_integration_enabled(self) -> bool:
        """Whether the Network Integration API should be wired up.

        Gated on a configured Network key *and* the operator not having opted
        out via ``UNIFI_NETWORK_INTEGRATION_ENABLED=false`` (e.g. on firmware
        that predates ``/integration/v1``).
        """
        return self.network_enabled and self.unifi_network_integration_enabled

    @property
    def network_base_url(self) -> str:
        """Base URL for Network API."""
        return _https_base_url(self.unifi_network_host, self.unifi_network_port)

    @property
    def network_integration_base_url(self) -> str:
        """Base URL for the Network Integration API.

        Identical to ``network_base_url`` — the Integration API lives on the
        same appliance root; the client appends the fixed ``_path_prefix``.
        """
        return self.network_base_url

    @property
    def protect_base_url(self) -> str:
        """Base URL for Protect API."""
        host = self.unifi_protect_host or self.unifi_network_host
        return _https_base_url(host, self.unifi_protect_port)


def _https_base_url(host: str, port: int) -> str:
    try:
        ipaddress.IPv6Address(host)
    except ValueError:
        return f"https://{host}:{port}"
    return f"https://[{host}]:{port}"


@functools.lru_cache(maxsize=1)
def get_config() -> UniFiConfig:
    """Return the process-wide ``UniFiConfig`` instance.

    Cached so the ``@model_validator``s — notably ``_audit_tls_posture`` —
    run exactly once per process. Multiple call sites (``create_server``
    and ``server_lifespan``) must share the same instance, otherwise the
    operator sees duplicate "verify_ssl=False" WARN lines for the same
    condition (#190). Tests that need a fresh instance should construct
    ``UniFiConfig(...)`` directly or call ``get_config.cache_clear()``.
    """
    return UniFiConfig()


def _first_non_private(
    addresses: list[ipaddress.IPv4Address | ipaddress.IPv6Address],
) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """Return the first address that is routable off the local network.

    Private, loopback, and link-local addresses are treated as local. A host
    is considered non-private if *any* of its resolved addresses is — an
    attacker only needs one path to the key.
    """
    for address in addresses:
        if not (address.is_private or address.is_loopback or address.is_link_local):
            return address
    return None


def _resolve_host(host: str) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    """Resolve ``host`` to all of its IP addresses with a bounded DNS timeout.

    Numeric hosts (IPv4 or IPv6 literals) short-circuit DNS entirely. For
    names, ``socket.getaddrinfo`` runs on a worker thread bounded by
    ``_DNS_LOOKUP_TIMEOUT_S`` so a slow or unreachable resolver can't hang
    startup. ``getaddrinfo`` (not ``gethostbyname``) returns every A and AAAA
    record the host stack will surface, so a name that resolves to both private
    and public addresses can't dodge the non-private check. One caveat: AAAA
    records are only returned when the host has IPv6 support, so on an
    IPv4-only box an IPv6-only-public name could resolve to nothing and trip the
    fail-closed path in ``_audit_service_tls`` rather than being classified.
    A single daemon worker avoids the executor's blocking shutdown/exit join.
    A timed-out system lookup cannot be cancelled; it retains the sole worker
    slot until it finishes. Later name lookups share the same bounded wait and
    fail closed while that slot is occupied. No process-global socket state is
    changed. Raises ``OSError`` on lookup failure or timeout, or ``ValueError``
    if a result isn't a valid IP literal.
    """
    try:
        return [ipaddress.ip_address(host)]
    except ValueError:
        pass
    deadline = time.monotonic() + _DNS_LOOKUP_TIMEOUT_S
    timeout_message = f"DNS lookup for {host!r} exceeded {_DNS_LOOKUP_TIMEOUT_S}s timeout"
    if not _DNS_WORKER_SLOT.acquire(timeout=_DNS_LOOKUP_TIMEOUT_S):
        raise OSError(timeout_message)
    future: concurrent.futures.Future[list[ipaddress.IPv4Address | ipaddress.IPv6Address]] = concurrent.futures.Future()

    def resolve() -> None:
        try:
            infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
            resolved: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = []
            for info in infos:
                address = ipaddress.ip_address(info[4][0])
                if address not in resolved:
                    resolved.append(address)
            future.set_result(resolved)
        except BaseException as exc:
            future.set_exception(exc)
        finally:
            _DNS_WORKER_SLOT.release()

    try:
        threading.Thread(target=resolve, name="unifi-dns", daemon=True).start()
    except BaseException:
        _DNS_WORKER_SLOT.release()
        raise
    try:
        return future.result(timeout=max(0.0, deadline - time.monotonic()))
    except concurrent.futures.TimeoutError as exc:
        raise OSError(timeout_message) from exc
