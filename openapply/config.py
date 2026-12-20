"""Load and validate config.yaml.

The config is the one place a user describes themselves and what they want.
Everything personal lives here (and in the resume file it points to), and both
are gitignored, so the repo itself never holds anyone's data.
"""

from __future__ import annotations

import copy
import os
import re
from pathlib import Path
from typing import Any

import yaml

DEFAULTS: dict[str, Any] = {
    "profile": {
        "name": "",
        "first_name": "",
        "last_name": "",
        "email": "",
        "phone": "",
        "location": "",
        "linkedin": "",
        "github": "",
        "website": "",
        "resume_file": "profile/resume.md",
        "years_experience": 0,
        "facts": {},
    },
    "search": {
        "titles_include": [],
        "titles_exclude": [],
        "locations": [],
        "max_years_required": None,
        "max_age_days": 45,
        "exclude_companies": [],
        "block_citizenship_required": False,
        "min_score": 50,
        "must_have_skills": [],
    },
    "sources": {
        "greenhouse": [],
        "lever": [],
        "ashby": [],
        "smartrecruiters": [],
        "workday": [],
        "sites": [],
    },
    # Resume tracks: one per resume, each with the roles it targets. Empty = one track
    # made from profile.resume_file and search.titles_include.
    "tracks": [],
    "llm": {
        "provider": "none",
        "model": "",
        "base_url": "",
        "api_key_env": "",
        "max_calls_per_run": 40,
        "temperature": 0.2,
    },
    # The apply agent (openapply apply <id> --agent, or Apply on the dashboard).
    # Keys come only from environment variables (GEMINI_API_KEY, OPENAI_API_KEY), never this file.
    "agent": {
        "providers": ["gemini"],          # tried in order; e.g. [gemini, ollama] falls back to a local model
        "models": {},                     # e.g. {gemini: gemini-2.5-flash-lite}
        "daily_limit": {"gemini": 200},   # stop using a provider for the day after this many calls
        "seconds_between_calls": 6,
        "max_calls_per_application": 12,
        "max_pages": 12,
        "sign_in": {                      # your login lives in Keychain: openapply creds set
            "use_saved_login": True,      # sign in by itself on application sites (Workday, Greenhouse...)
            "codes_from_email": True,     # read the site's sign-in code or link from your inbox (tracker settings)
            "create_accounts": False,     # fill a site's create-account form for you (terms box stays yours)
            "extra_hosts": [],            # more career-site hosts it may sign in to, e.g. careers.example.com
        },
    },
    # The daily autopilot (openapply autopilot; openapply schedule sets it up each morning).
    "autopilot": {
        "per_day": 10,          # most jobs waiting in your queue at once
        "per_company": 2,       # most from one company at once (0 = no limit)
        "min_score": None,      # blank = search.min_score
        "fill": "dashboard",    # dashboard = you press Fill all; morning = fill right after the morning run
        "notify": True,         # a Mac notification when new jobs are queued
        "at": "08:30",          # the time `openapply schedule` sets up
    },
    "tracker": {
        "imap_host": "imap.gmail.com",
        "imap_port": 993,
        "username": "",
        "password_env": "OPENAPPLY_IMAP_PASSWORD",
        "folders": ["INBOX"],
        "lookback_days": 30,
        "follow_up_after_days": 10,
    },
    "data_dir": "data",
}

# Base URLs and default models for OpenAI-compatible providers.
# All of these speak the same /chat/completions protocol, so one client covers them.
LLM_PRESETS = {
    "openai": ("https://api.openai.com/v1", "gpt-4o-mini", "OPENAI_API_KEY"),
    "groq": ("https://api.groq.com/openai/v1", "llama-3.3-70b-versatile", "GROQ_API_KEY"),
    "gemini": ("https://generativelanguage.googleapis.com/v1beta/openai", "gemini-3.1-flash-lite", "GEMINI_API_KEY"),
    "openrouter": ("https://openrouter.ai/api/v1", "meta-llama/llama-3.3-70b-instruct:free", "OPENROUTER_API_KEY"),
    "ollama": ("http://localhost:11434/v1", "llama3.1:8b", ""),
}


class ConfigError(ValueError):
    pass


def api_key(env_name: str) -> str:
    """A model's API key: the environment variable if set, else the one saved on the Setup page
    (kept in your computer's password store, never in config.yaml)."""
    if not env_name:
        return ""
    if os.environ.get(env_name):
        return os.environ[env_name]
    if os.environ.get("OPENAPPLY_NO_KEYRING"):
        return ""
    try:
        import keyring
        return keyring.get_password("openapply", f"key:{env_name}") or ""
    except Exception:
        return ""


def _merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = value
    return out


class Config:
    def __init__(self, data: dict[str, Any], path: Path | None = None):
        self.path = path
        self.root = path.parent if path else Path.cwd()
        self.data = _merge(DEFAULTS, data)
        self._fill_names()
        self._validate()

    # ---- convenience accessors -------------------------------------------------
    @property
    def profile(self) -> dict[str, Any]:
        return self.data["profile"]

    @property
    def search(self) -> dict[str, Any]:
        return self.data["search"]

    @property
    def sources(self) -> dict[str, Any]:
        return self.data["sources"]

    @property
    def llm(self) -> dict[str, Any]:
        return self.data["llm"]

    @property
    def agent(self) -> dict[str, Any]:
        return self.data["agent"]

    @property
    def tracker(self) -> dict[str, Any]:
        return self.data["tracker"]

    @property
    def data_dir(self) -> Path:
        p = Path(self.data["data_dir"])
        return p if p.is_absolute() else self.root / p

    @property
    def db_path(self) -> Path:
        return self.data_dir / "openapply.db"

    @property
    def resume_path(self) -> Path:
        p = Path(self.profile["resume_file"])
        return p if p.is_absolute() else self.root / p

    def _path(self, value) -> Path | None:
        if not value:
            return None
        p = Path(value)
        return p if p.is_absolute() else self.root / p

    def tracks(self) -> list[dict[str, Any]]:
        """Each resume and the roles it's for. Always at least one.

        A track with no titles of its own uses search.titles_include. A track with no
        upload file uses its resume file when that's a PDF, else profile.resume_upload.
        """
        default_upload = self._path(self.profile.get("resume_upload"))
        raw = self.data.get("tracks") or []
        if not raw:
            raw = [{"name": "Main", "resume_file": self.profile["resume_file"]}]
        out = []
        for t in raw:
            resume = self._path(t.get("resume_file") or self.profile["resume_file"])
            upload = self._path(t.get("resume_upload"))
            if upload is None:
                upload = resume if resume.suffix.lower() == ".pdf" else default_upload
            out.append({
                "name": str(t.get("name") or "Main"),
                "resume_file": resume,
                "resume_upload": upload,
                "titles": list(t.get("titles") or []) or list(self.search.get("titles_include") or []),
            })
        return out

    def track(self, name: str | None) -> dict[str, Any]:
        tracks = self.tracks()
        return next((t for t in tracks if t["name"] == name), tracks[0])

    def all_titles(self) -> list[str]:
        """Every title any track looks for (what the finder keeps)."""
        seen, out = set(), []
        for t in [*(self.search.get("titles_include") or []), *[x for tr in self.tracks() for x in tr["titles"]]]:
            if t.lower() not in seen:
                seen.add(t.lower())
                out.append(t)
        return out

    def llm_settings(self) -> dict[str, Any] | None:
        """Resolved LLM settings, or None when no model is configured."""
        llm = self.llm
        provider = (llm.get("provider") or "none").lower()
        if provider == "none":
            return None
        base, model, key_env = LLM_PRESETS.get(provider, ("", "", ""))
        base = llm.get("base_url") or base
        model = llm.get("model") or model
        key_env = llm.get("api_key_env") or key_env
        if not base or not model:
            raise ConfigError(f"llm.provider '{provider}' needs llm.base_url and llm.model")
        key = api_key(key_env) if key_env else ""
        if key_env and not key and provider != "ollama":
            raise ConfigError(f"Save your {provider} key on the Setup page (or set {key_env}) for llm.provider "
                              f"'{provider}'")
        return {
            "provider": provider,
            "base_url": base.rstrip("/"),
            "model": model,
            "api_key": key,
            "max_calls": int(llm.get("max_calls_per_run") or 40),
            "temperature": float(llm.get("temperature") or 0.2),
        }

    # ---- internals ---------------------------------------------------------------
    def _fill_names(self) -> None:
        p = self.profile
        if p.get("name") and not (p.get("first_name") and p.get("last_name")):
            parts = p["name"].split()
            p.setdefault("first_name", "")
            p.setdefault("last_name", "")
            p["first_name"] = p["first_name"] or parts[0]
            p["last_name"] = p["last_name"] or (" ".join(parts[1:]) if len(parts) > 1 else "")

    def _validate(self) -> None:
        s = self.search
        for key in ("titles_include", "titles_exclude", "exclude_companies", "must_have_skills"):
            if not isinstance(s.get(key), list):
                raise ConfigError(f"search.{key} must be a list")
        if not isinstance(s.get("locations"), list):
            raise ConfigError("search.locations must be a list")
        for i, loc in enumerate(s["locations"]):
            if not isinstance(loc, dict) or "country" not in loc:
                raise ConfigError(f"search.locations[{i}] needs a 'country' key")
        for name in ("greenhouse", "lever", "ashby", "smartrecruiters", "workday", "sites"):
            if not isinstance(self.sources.get(name) or [], list):
                raise ConfigError(f"sources.{name} must be a list")
        tracks = self.data.get("tracks") or []
        if not isinstance(tracks, list):
            raise ConfigError("tracks must be a list")
        names = set()
        for i, t in enumerate(tracks):
            if not isinstance(t, dict) or not t.get("name"):
                raise ConfigError(f"tracks[{i}] needs a 'name'")
            if str(t["name"]).lower() in names:
                raise ConfigError(f"Two resume tracks are called '{t['name']}'")
            names.add(str(t["name"]).lower())
            if not isinstance(t.get("titles") or [], list):
                raise ConfigError(f"tracks[{i}].titles must be a list")
        a = self.agent
        if not isinstance(a.get("providers"), list) or not a["providers"]:
            raise ConfigError("agent.providers must be a list, for example [gemini] or [gemini, ollama]")
        for name in a["providers"]:
            if str(name).lower() not in LLM_PRESETS:
                raise ConfigError(f"agent.providers: unknown provider '{name}' (use {', '.join(LLM_PRESETS)})")
        for key in ("models", "daily_limit"):
            if not isinstance(a.get(key) or {}, dict):
                raise ConfigError(f"agent.{key} must be a mapping")
        sign = a.get("sign_in") or {}
        if not isinstance(sign, dict):
            raise ConfigError("agent.sign_in must be a mapping")
        if not isinstance(sign.get("extra_hosts") or [], list):
            raise ConfigError("agent.sign_in.extra_hosts must be a list of hosts")
        for h in sign.get("extra_hosts") or []:
            if not re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)+", str(h).lower().strip().lstrip(".")):
                raise ConfigError(f"agent.sign_in.extra_hosts: '{h}' isn't a host like careers.example.com")


def load_config(path: str | os.PathLike | None = None) -> Config:
    p = Path(path or os.environ.get("OPENAPPLY_CONFIG", "config.yaml")).resolve()
    if not p.exists():
        raise ConfigError(f"No config at {p}. Run `openapply init` to create one.")
    with p.open() as fh:
        data = yaml.safe_load(fh) or {}
    if not isinstance(data, dict):
        raise ConfigError(f"{p} must be a YAML mapping")
    return Config(data, p)
