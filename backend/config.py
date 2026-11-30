"""Explicit application configuration loading.

This module has no application imports and performs no work at import time.
"""

from __future__ import annotations

import ipaddress
import logging
import os
import re
from collections.abc import Mapping, MutableMapping
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from backend.errors import AppError, SchemaRefusedError

DEFAULT_OPENAI_BASE_URL = "https://api.openai.com/v1"
DEFAULT_ANTHROPIC_BASE_URL = "https://api.anthropic.com"
DEFAULT_SYNC_HISTORY_EARLIEST_DATE = date(2000, 1, 1)
_LOGGER = logging.getLogger("intervals_coach")


def validated_base_url(value: str, setting: str) -> str:
    """Accept HTTPS endpoints and HTTP endpoints on loopback only."""
    candidate = str(value or "").strip().rstrip("/")
    try:
        parsed = urlsplit(candidate)
        host = parsed.hostname or ""
        loopback_host = host.casefold() == "localhost"
        if not loopback_host:
            try:
                loopback_host = ipaddress.ip_address(host).is_loopback
            except ValueError:
                loopback_host = False
        if (
            parsed.scheme != "https" and not (parsed.scheme == "http" and loopback_host)
        ) or not host:
            raise ValueError
        if parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError
        if any(part in {".", ".."} for part in parsed.path.split("/")):
            raise ValueError
    except ValueError as exc:
        raise AppError(
            500, f"{setting} muss HTTPS oder HTTP auf Loopback verwenden."
        ) from exc
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path.rstrip("/"), "", ""))


def _read_local_env(path: Path) -> list[str]:
    try:
        return path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []


def _parse_local_env_line(raw_line: str) -> tuple[str, str] | None:
    line = raw_line.strip()
    if not line or line.startswith("#"):
        return None
    if line.startswith("export "):
        line = line[7:].lstrip()
    key, separator, value = line.partition("=")
    key = key.strip()
    if not separator or not re.fullmatch(r"(?a:(?!\d)\w+)", key):
        return None
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
        value = value[1:-1]
    return key, value


def load_local_env(
    root: Path, data_dir: Path, environ: MutableMapping[str, str] | None = None
) -> None:
    """Load persisted settings without overriding non-empty process values."""
    target = environ if environ is not None else os.environ
    for env_path in (root / ".env", data_dir / ".env"):
        for raw_line in _read_local_env(env_path):
            parsed = _parse_local_env_line(raw_line)
            if parsed and not target.get(parsed[0]):
                target[parsed[0]] = parsed[1]


def local_env_defines(env_path: Path, name: str) -> bool:
    """Report whether a local .env file assigns ``name``; never returns values."""
    for raw_line in _read_local_env(env_path):
        parsed = _parse_local_env_line(raw_line)
        if parsed and parsed[0] == name and parsed[1]:
            return True
    return False


def _env_text(environ: Mapping[str, str], name: str, default: str) -> str:
    """A trimmed value; a blank one counts as unset (#2137, I-021)."""
    return str(environ.get(name, "")).strip() or default


def _env_int(environ: Mapping[str, str], name: str, default: int) -> int:
    try:
        return int(environ.get(name, str(default)))
    except TypeError, ValueError:
        return default


def _env_bool(environ: Mapping[str, str], name: str, default: bool = False) -> bool:
    value = str(environ.get(name, "")).strip().casefold()
    return default if not value else value in {"1", "true", "yes", "on"}


def _trusted_network(
    entry: str,
) -> ipaddress.IPv4Network | ipaddress.IPv6Network:
    # strict=True rejects host bits such as 192.168.1.6/24, which would
    # otherwise widen trust silently to the whole subnet.
    network = ipaddress.ip_network(entry, strict=True)
    mapped = getattr(network.network_address, "ipv4_mapped", None)
    if mapped is not None and network.prefixlen >= 96:
        # Client addresses are compared unwrapped, so unwrap the entry too.
        return ipaddress.IPv4Network((mapped, network.prefixlen - 96))
    return network


def _env_networks(
    environ: Mapping[str, str], name: str
) -> tuple[tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...], int]:
    """Return the valid networks and the number of rejected entries."""
    networks = []
    invalid = 0
    for entry in re.split(r"[\s,]+", str(environ.get(name, "")).strip()):
        if not entry:
            continue
        try:
            networks.append(_trusted_network(entry))
        except ValueError:
            invalid += 1
    return tuple(networks), invalid


def _env_date(environ: Mapping[str, str], name: str, default: date) -> date:
    raw = str(environ.get(name, "")).strip()
    if not raw:
        return default
    try:
        return date.fromisoformat(raw)
    except ValueError:
        _LOGGER.warning(
            "Ignoring invalid ISO date setting",
            extra={"event": "config_invalid_date", "context": {"setting": name}},
        )
        return default


@dataclass(frozen=True)
class Config:
    port: int
    openai_api_key: str
    openai_base_url: str
    openai_model: str
    intervals_api_key: str
    intervals_athlete_id: str
    garmin_email: str
    garmin_password: str
    garmin_tokenstore: str
    garmin_fixture_path: str
    calendar_ical_url: str
    app_password: str
    secure_cookies: bool
    data_retention_days: int
    wahoo_client_id: str = ""
    wahoo_client_secret: str = ""
    wahoo_redirect_uri: str = ""
    garmin_personal_api_key: str = ""
    anthropic_api_key: str = ""
    anthropic_base_url: str = DEFAULT_ANTHROPIC_BASE_URL
    # ISO date the athlete entered for the key's expiry; Garmin does not report it.
    garmin_personal_api_key_expires: str = ""
    yazio_email: str = ""
    yazio_password: str = ""
    yazio_user_agent: str = ""
    yazio_country: str = ""
    yazio_credential_generation: int = 0
    sync_history_earliest_date: date = DEFAULT_SYNC_HISTORY_EARLIEST_DATE
    # ``BACKUP_DIR``: empty uses the data directory's default, ``off`` disables (#3760).
    backup_dir: str = ""
    trusted_proxies: tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...] = ()
    invalid_trusted_proxies: int = 0
    # The MCP clients' addresses (#4389); empty keeps /mcp off.
    mcp_allowed_networks: tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...] = ()
    invalid_mcp_networks: int = 0
    # ``IN_APP_COACH=on`` runs the in-app Coach; off by default (#4404).
    in_app_coach: bool = False

    @property
    def wahoo_configured(self) -> bool:
        """Wahoo is usable only when client id, secret and redirect URI are set."""
        return bool(
            self.wahoo_client_id.strip()
            and self.wahoo_client_secret.strip()
            and self.wahoo_redirect_uri.strip()
        )

    @property
    def intervals_export_configured(self) -> bool:
        """The Intervals.icu export needs an API key and the athlete id."""
        return bool(self.intervals_api_key and self.intervals_athlete_id)

    @property
    def yazio_configured(self) -> bool:
        """Yazio is usable only when the account email and password are set."""
        return bool(self.yazio_email.strip() and self.yazio_password.strip())


class ConfigHolder:
    """The live runtime configuration: environment overlaid with stored credentials.

    Saving provider credentials replaces it through ``apply``; every service
    holds the holder (it is callable) and asks on each use, so none caches a
    value. The generation lets a cached service notice a replacement.
    """

    def __init__(self, config: Config) -> None:
        self.value = config
        self.generation = 0

    def __call__(self) -> Config:
        return self.value

    def apply(self, config: Config) -> None:
        """Swap the configuration; readers see the new value at once."""
        if config is self.value:
            return
        self.value = config
        self.generation += 1


DATABASE_KEY_MISMATCH_MESSAGE = (
    "Die Datenbank lässt sich mit diesem App-Passwort nicht öffnen: "
    "Das Passwort passt nicht, oder die Datei ist beschädigt. "
    "Die Datenbank wurde nicht verändert."
)


def refuse_unopenable_database(error: BaseException, logger: logging.Logger) -> None:
    """Stop start-up with one plain reason when the database cannot be opened.

    SQLCipher notices a wrong key only at the first read and reports it as the
    driver's ``DatabaseError`` "file is not a database"; the file is unchanged.
    A schema this release does not open is refused before any write (#3927).
    Logs one critical event without driver text, key or path, and exits non-zero
    (#2912). Any other error returns, for the caller to re-raise.
    """
    if isinstance(error, SchemaRefusedError):
        logger.critical(
            "Secure startup refused",
            extra={
                "event": "secure_startup_refused",
                "context": {"reason": "schema_unsupported"},
            },
        )
        raise SystemExit(str(error)) from None
    if not (
        type(error).__name__ == "DatabaseError"
        and str(error).strip().lower() == "file is not a database"
    ):
        return
    logger.critical(
        "Secure startup refused",
        extra={
            "event": "secure_startup_refused",
            "context": {
                "reason": "database_unreadable",
                "error_class": type(error).__name__,
            },
        },
    )
    raise SystemExit(DATABASE_KEY_MISMATCH_MESSAGE) from None


def security_configuration_error(
    config: Config, *, sqlcipher_available: bool
) -> str | None:
    if not config.app_password:
        return "APP_PASSWORD ist nicht konfiguriert. Lege ein langes, zufälliges Passwort als Container-Umgebungsvariable fest."
    if len(config.app_password) < 12:
        return "APP_PASSWORD muss mindestens 12 Zeichen lang sein."
    if not sqlcipher_available:
        return "SQLCipher ist nicht verfügbar; die verschlüsselte Datenbank kann nicht geöffnet werden."
    return None


def data_dir_env_warning(data_dir: Path) -> str | None:
    """Warn when the database key is persisted beside the encrypted database."""
    if not local_env_defines(data_dir / ".env", "APP_PASSWORD"):
        return None
    return (
        "APP_PASSWORD steht in DATA_DIR/.env neben der verschlüsselten Datenbank. "
        "Wer eine Kopie des Datenverzeichnisses hat, kann sie damit entschlüsseln. "
        "Lege APP_PASSWORD stattdessen als Container-Umgebungsvariable oder in der "
        ".env im Projektverzeichnis fest und entferne den Eintrag aus DATA_DIR/.env."
    )


def proxy_list_warning(invalid_entries: int) -> str | None:
    """Describe rejected TRUSTED_PROXY_IPS entries without repeating them."""
    # The message stays static: the count only decides whether to warn, so no
    # configuration-derived value reaches the log.
    if not invalid_entries:
        return None
    return (
        "Ungültige Einträge in TRUSTED_PROXY_IPS "
        "wurden ignoriert. Erlaubt sind IP-Adressen oder Netze ohne Hostanteil, "
        "z. B. 192.168.1.6. Trage nur die Proxys selbst ein."
    )


def _private_block(address: Any) -> str | None:
    """The non-routable block an address belongs to, or None (#4389).

    An explicit allowlist, read from the address bytes: loopback, the RFC 1918
    networks, link-local, the shared 100.64.0.0/10 and the IPv6 unique-local
    and link-local ranges. Teredo, NAT64, 6to4 and documentation ranges are
    not in it, although the standard library calls some of them non-global.
    """
    mapped = getattr(address, "ipv4_mapped", None)
    address = mapped or address
    b = address.packed
    blocks: tuple[tuple[Any, str], ...]
    if address.version == 4:
        blocks = (
            (b[0] == 127, "loopback"),  # 127.0.0.0/8
            (b[0] == 10, "10/8"),  # 10.0.0.0/8
            (b[0] == 172 and 16 <= b[1] <= 31, "172.16/12"),  # 172.16.0.0/12
            (b[0] == 192 and b[1] == 168, "192.168/16"),  # 192.168.0.0/16
            (b[0] == 169 and b[1] == 254, "169.254/16"),  # 169.254.0.0/16
            (b[0] == 100 and 64 <= b[1] <= 127, "100.64/10"),  # 100.64.0.0/10
        )
    else:
        blocks = (
            (address.is_loopback, "loopback"),  # ::1/128
            ((b[0] & 0xFE) == 0xFC, "fc00::/7"),  # unique local
            (b[0] == 0xFE and (b[1] & 0xC0) == 0x80, "fe80::/10"),  # link-local
        )
    return next((name for matched, name in blocks if matched), None)


def _not_routable(network: Any) -> bool:
    """Whether the whole network lies in one non-routable block.

    The blocks are contiguous, so a network lies in one exactly when its first
    and last address fall in the same block.
    """
    first = _private_block(network.network_address)
    return first is not None and first == _private_block(network.broadcast_address)


def _holds_loopback(network: Any) -> bool:
    return (
        _private_block(network.network_address) == "loopback"
        or _private_block(network.broadcast_address) == "loopback"
    )


def _overlaps(network: Any, others: tuple[Any, ...]) -> bool:
    return any(
        network.version == other.version and network.overlaps(other) for other in others
    )


def mcp_network_error(config: Config, gateways: tuple[Any, ...] = ()) -> str | None:
    """Why MCP_ALLOWED_NETWORKS keeps /mcp off, or None (#4389).

    LAN access is opt-in: only networks without a globally routable address
    that contain no trusted proxy, no loopback while a proxy is configured and
    no default gateway (through which every client of a NAT would appear) are
    accepted. The message stays static, so no configured value reaches the log.
    """
    if config.invalid_mcp_networks:
        return "Die freigegebenen Client-Adressen enthalten ungültige Einträge."
    for network in config.mcp_allowed_networks:
        gateway_inside = any(
            gateway.version == network.version and gateway in network
            for gateway in gateways
        )
        if (
            not _not_routable(network)
            or _overlaps(network, config.trusted_proxies)
            or (config.trusted_proxies and _holds_loopback(network))
            or gateway_inside
        ):
            return (
                "Die freigegebenen Client-Adressen dürfen nur private Adressen "
                "enthalten, keinen Proxy und kein Gateway."
            )
    return None


def load_config(
    root: Path, data_dir: Path, environ: MutableMapping[str, str] | None = None
) -> Config:
    """Load one independent configuration snapshot from explicit paths."""
    target = environ if environ is not None else os.environ
    load_local_env(root, data_dir, target)
    value = target.get
    trusted_proxies, invalid_trusted_proxies = _env_networks(
        target, "TRUSTED_PROXY_IPS"
    )
    mcp_networks, invalid_mcp_networks = _env_networks(target, "MCP_ALLOWED_NETWORKS")
    return Config(
        port=_env_int(target, "PORT", 8090),
        openai_api_key=value("OPENAI_API_KEY", ""),
        openai_base_url=validated_base_url(
            value("OPENAI_BASE_URL", "").strip() or DEFAULT_OPENAI_BASE_URL,
            "OPENAI_BASE_URL",
        ),
        openai_model=_env_text(target, "OPENAI_MODEL", "gpt-6-luna"),
        intervals_api_key=value("INTERVALS_API_KEY", ""),
        intervals_athlete_id=_env_text(target, "INTERVALS_ATHLETE_ID", "0"),
        garmin_email=value("GARMIN_EMAIL", ""),
        garmin_password=value("GARMIN_PASSWORD", ""),
        garmin_tokenstore=_env_text(
            target, "GARMINTOKENS", str(data_dir / "garmin_tokens")
        ),
        garmin_fixture_path=value("GARMIN_FIXTURE_PATH", ""),
        calendar_ical_url=value("CALENDAR_ICAL_URL", ""),
        app_password=value("APP_PASSWORD", ""),
        secure_cookies=_env_bool(target, "COOKIE_SECURE"),
        data_retention_days=_env_int(target, "DATA_RETENTION_DAYS", -1),
        backup_dir=_env_text(target, "BACKUP_DIR", ""),
        wahoo_client_id=value("WAHOO_CLIENT_ID", "").strip(),
        wahoo_client_secret=value("WAHOO_CLIENT_SECRET", "").strip(),
        wahoo_redirect_uri=value("WAHOO_REDIRECT_URI", "").strip(),
        garmin_personal_api_key=value("GARMIN_PERSONAL_API_KEY", "").strip(),
        anthropic_api_key=value("ANTHROPIC_API_KEY", "").strip(),
        anthropic_base_url=validated_base_url(
            value("ANTHROPIC_BASE_URL", "").strip() or DEFAULT_ANTHROPIC_BASE_URL,
            "ANTHROPIC_BASE_URL",
        ),
        garmin_personal_api_key_expires=value(
            "GARMIN_PERSONAL_API_KEY_EXPIRES", ""
        ).strip(),
        yazio_email=value("YAZIO_EMAIL", "").strip(),
        yazio_password=value("YAZIO_PASSWORD", "").strip(),
        yazio_user_agent=value("YAZIO_USER_AGENT", "").strip(),
        yazio_country=value("YAZIO_COUNTRY", "").strip(),
        sync_history_earliest_date=_env_date(
            target, "SYNC_HISTORY_EARLIEST_DATE", DEFAULT_SYNC_HISTORY_EARLIEST_DATE
        ),
        trusted_proxies=trusted_proxies,
        invalid_trusted_proxies=invalid_trusted_proxies,
        mcp_allowed_networks=mcp_networks,
        invalid_mcp_networks=invalid_mcp_networks,
        in_app_coach=_env_bool(target, "IN_APP_COACH"),
    )
