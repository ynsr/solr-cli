"""Profile storage and resolution for solr-cli.

Profiles are JSON files under ``~/.config/solr-cli/profiles/`` (override the
directory with ``SOLR_CLI_CONFIG_DIR`` — used by tests). Each profile holds
the Solr base URL, auth material (an Authelia-style session cookie or
basic-auth credentials) and TLS/timeout options.

The active profile is resolved in this order:

1. ``--profile NAME`` CLI flag (or ``SOLR_PROFILE`` env var feeding it)
2. ``SOLR_URL`` environment variable (+ ``SOLR_AUTH_COOKIE`` or
   ``SOLR_USERNAME``/``SOLR_PASSWORD``) — an ephemeral, unnamed profile
3. the profile recorded as default in ``config.json``

Secrets live only in the local profile files (mode 0600); they are never
logged in plaintext.
"""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import asdict, dataclass, field, fields as dataclass_fields
from pathlib import Path
from typing import Any

__all__ = [
    "Profile",
    "ProfileError",
    "config_dir",
    "save_profile",
    "load_profile",
    "list_profiles",
    "delete_profile",
    "get_default_profile_name",
    "set_default_profile_name",
    "resolve_profile",
]


class ProfileError(Exception):
    """Raised for missing or invalid profile configuration."""


@dataclass
class Profile:
    """Connection settings for one Solr server."""

    name: str
    url: str
    auth_cookie: str | None = None
    cookie_name: str = "authelia_session"
    username: str | None = None
    password: str | None = None
    verify_tls: bool = True
    timeout: float = 30.0
    retries: int = 3
    retry_delay: float = 1.0
    donotintercept: bool = True
    default_collection: str | None = None
    extra_headers: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.url:
            raise ProfileError("profile url is required")
        if not self.url.startswith(("http://", "https://")):
            raise ProfileError(f"profile url must start with http:// or https:// (got {self.url!r})")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any], name: str | None = None) -> "Profile":
        known = {f.name for f in dataclass_fields(cls)}
        kwargs = {k: v for k, v in data.items() if k in known}
        if name is not None:
            kwargs["name"] = name
        if "name" not in kwargs:
            raise ProfileError("profile data is missing 'name'")
        try:
            return cls(**kwargs)
        except TypeError as exc:
            raise ProfileError(f"invalid profile data: {exc}") from exc

    def redacted(self) -> dict[str, Any]:
        """Dict safe to print: secrets masked, only their presence shown."""
        d = self.to_dict()
        if d.get("auth_cookie"):
            d["auth_cookie"] = "***set***"
        if d.get("password"):
            d["password"] = "***set***"
        return d

    def has_auth(self) -> bool:
        return bool(self.auth_cookie) or bool(self.username and self.password)


# ---------------------------------------------------------------------------
# storage
# ---------------------------------------------------------------------------

def config_dir() -> Path:
    root = os.environ.get("SOLR_CLI_CONFIG_DIR")
    base = Path(root) if root else Path.home() / ".config" / "solr-cli"
    return base.expanduser()


def _profiles_dir() -> Path:
    return config_dir() / "profiles"


def _profile_path(name: str) -> Path:
    if not name or "/" in name or "\\" in name or name in {".", ".."}:
        raise ProfileError(f"invalid profile name: {name!r}")
    return _profiles_dir() / f"{name}.json"


def profile_path(name: str) -> Path:
    """Public accessor: filesystem path of a profile file."""
    return _profile_path(name)


def _atomic_write_private(path: Path, text: str) -> None:
    """Write atomically (tmp + rename) with 0600 permissions."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def save_profile(profile: Profile) -> Path:
    path = _profile_path(profile.name)
    _atomic_write_private(path, json.dumps(profile.to_dict(), indent=2, ensure_ascii=False) + "\n")
    return path


def load_profile(name: str) -> Profile:
    path = _profile_path(name)
    if not path.is_file():
        available = ", ".join(sorted(p.stem for p in _profiles_dir().glob("*.json"))) or "none"
        raise ProfileError(
            f"profile {name!r} not found at {path} (available: {available}). "
            f"Create it with: solr-cli profile create {name} --url https://your-solr-host --auth-cookie"
        )
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ProfileError(f"profile file {path} is not valid JSON: {exc}") from exc
    return Profile.from_dict(data, name=name)


def list_profiles() -> list[Profile]:
    return sorted(
        (Profile.from_dict(json.loads(p.read_text(encoding="utf-8")), name=p.stem) for p in _profiles_dir().glob("*.json")),
        key=lambda pr: pr.name,
    )


def delete_profile(name: str) -> None:
    path = _profile_path(name)
    if not path.is_file():
        raise ProfileError(f"profile {name!r} not found at {path}")
    path.unlink()


# ---------------------------------------------------------------------------
# default profile bookkeeping
# ---------------------------------------------------------------------------

def _config_path() -> Path:
    return config_dir() / "config.json"


def get_default_profile_name() -> str | None:
    path = _config_path()
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8")).get("default_profile")
    except (json.JSONDecodeError, AttributeError):
        return None


def set_default_profile_name(name: str) -> None:
    load_profile(name)  # validates existence
    path = _config_path()
    data = {}
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            data = {}
    data["default_profile"] = name
    path.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write_private(path, json.dumps(data, indent=2) + "\n")


# ---------------------------------------------------------------------------
# resolution
# ---------------------------------------------------------------------------

def _profile_from_env(name: str = "env") -> Profile:
    url = os.environ.get("SOLR_URL", "").rstrip("/")
    if not url:
        return None
    return Profile(
        name=name,
        url=url,
        auth_cookie=os.environ.get("SOLR_AUTH_COOKIE"),
        username=os.environ.get("SOLR_USERNAME"),
        password=os.environ.get("SOLR_PASSWORD"),
    )


def resolve_profile(explicit: str | None = None) -> Profile:
    """Resolve the active profile; see module docstring for the order."""
    if explicit:
        return load_profile(explicit)

    env_profile = _profile_from_env()
    if env_profile is not None:
        return env_profile

    via_env_name = os.environ.get("SOLR_PROFILE")
    if via_env_name:
        return load_profile(via_env_name)

    default_name = get_default_profile_name()
    if default_name:
        return load_profile(default_name)

    raise ProfileError(
        "no profile available. Either pass --profile NAME, set SOLR_URL (+ SOLR_AUTH_COOKIE), "
        "set SOLR_PROFILE, or mark one as default: solr-cli profile use NAME"
    )
