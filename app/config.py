"""
config.py - all settings in one place.

Every setting comes from an environment variable (set through the .env file and
docker-compose). Nothing else in the app reads os.environ directly; it receives
a `Settings` object instead. That keeps configuration easy to find.
"""

from __future__ import annotations

import os
import secrets
from dataclasses import dataclass
from pathlib import Path

# Audio formats the server accepts for AUDIO_FORMAT. "best" means "keep the
# original audio stream without re-encoding" (usually Opus or AAC from YouTube).
SUPPORTED_AUDIO_FORMATS = {"mp3", "m4a", "opus", "flac", "best"}


class ConfigError(RuntimeError):
    """Raised at startup when a required setting is missing or invalid."""


def _env_bool(name: str, default: bool = False) -> bool:
    """Read a true/false environment variable ("1", "true", "yes", "on" = True)."""
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    """Immutable bundle of every setting the app needs."""

    # --- Authentication -----------------------------------------------------
    # The one password for the web login page. Required.
    password: str
    # Optional static token for non-browser clients (Android app, curl).
    # Empty string means "token access disabled".
    api_token: str
    # Key used to sign the login cookie.
    session_secret: str
    # True when served over HTTPS, so the cookie is never sent over plain HTTP.
    cookie_secure: bool

    # --- Storage ------------------------------------------------------------
    # The library folder (a bind mount): music folders, _INTAKE, _ARCHIVE,
    # _PLAYLISTS and library.db all live directly inside it.
    library_dir: Path

    # --- Audio --------------------------------------------------------------
    # Target format for new downloads, one of SUPPORTED_AUDIO_FORMATS.
    audio_format: str

    # --- Derived paths (computed, not read from the environment) -----------
    @property
    def db_path(self) -> Path:
        """The library database, at the base of the library folder."""
        return self.library_dir / "library.db"

    @property
    def intake_dir(self) -> Path:
        """Downloaded tracks that have not been entered properly yet."""
        return self.library_dir / "_INTAKE"

    @property
    def incoming_dir(self) -> Path:
        """
        Scratch space for in-progress downloads. It sits INSIDE the library
        folder on purpose: moving a finished file from here to its place is
        then a same-filesystem rename, which is instant and cannot leave a
        half-copied file behind.
        """
        return self.intake_dir / ".tmp"

    @property
    def edit_dir(self) -> Path:
        """
        Where the editor prepares a changed file before swapping it in (see
        services/editor.py). Same file system as the library, so the swap is a
        rename. NOT cleared at startup: a leftover file there after a crash may
        be the only copy of a track, so it is reported instead.
        """
        return self.intake_dir / ".edit"

    # ------------------------------------------------------------------------
    @classmethod
    def from_env(cls) -> "Settings":
        """Build settings from environment variables, validating them."""
        password = os.environ.get("MUSIC_PASSWORD", "").strip()
        if not password:
            # Refusing to start is safer than silently running without a password.
            raise ConfigError(
                "MUSIC_PASSWORD is not set. Copy .env.example to .env and set "
                "a password before starting the server."
            )

        audio_format = os.environ.get("AUDIO_FORMAT", "mp3").strip().lower() or "mp3"
        if audio_format not in SUPPORTED_AUDIO_FORMATS:
            raise ConfigError(
                f"AUDIO_FORMAT={audio_format!r} is not supported. "
                f"Choose one of: {', '.join(sorted(SUPPORTED_AUDIO_FORMATS))}."
            )

        library_dir = Path(os.environ.get("LIBRARY_DIR", "/data/music"))

        # The session secret signs the login cookie. Set it in .env so logins
        # survive restarts; if it is empty, a random one is made at every start
        # (everyone has to log in again after a restart, nothing else breaks).
        session_secret = os.environ.get("SESSION_SECRET", "").strip()
        if not session_secret:
            session_secret = secrets.token_urlsafe(48)

        return cls(
            password=password,
            api_token=os.environ.get("API_TOKEN", "").strip(),
            session_secret=session_secret,
            cookie_secure=_env_bool("COOKIE_SECURE", False),
            library_dir=library_dir,
            audio_format=audio_format,
        )

