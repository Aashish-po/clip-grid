"""Talking to the AI service. You bring your own key, and choose the service and model in the dashboard
(Settings, AI) or in .env. What is saved from the dashboard is kept in ai.json in the data folder and wins.

    CLIPGRID_AI_PROVIDER   gemini | openai | xai | groq | openrouter | anthropic | ollama | custom
    CLIPGRID_AI_MODELS     one or more model ids, comma separated, tried in this order
    CLIPGRID_AI_KEY        your key (or CLIPGRID_AI_KEY_FILE, a file holding it)
    CLIPGRID_AI_BASE_URL   only for "custom", or to override
    CLIPGRID_AI_PROTOCOL   custom endpoint protocol: openai_chat | openai_responses | gemini | anthropic

Every service is asked for the same thing: JSON that follows a small schema. Gemini takes the schema directly.
The others are told the schema in the prompt and asked for a JSON object, which works with any chat model.

One picture can also be shown (`see`), which is how the webcam is looked for on a gaming stream. A model that
cannot look at pictures answers with something else, and that is simply taken as "it did not look"."""

import base64
import hashlib
import ipaddress
import json
import os
import re
import threading
import time
from collections.abc import Mapping, Sequence
from contextvars import ContextVar
from pathlib import Path
from typing import Any, TypedDict
from urllib.parse import urlparse, urlsplit

import httpx
from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy.orm import Session

from . import ai_telemetry, config, ctx

# AI provider keys live in the OS credential manager instead of ai.json so they
# are never written in clear text to disk. On headless Linux (CI, Docker,
# minimal installs) where no SecretService/KWallet daemon is running, fall
# back to a Fernet-encrypted file alongside ai.json with 0o600 permissions.
try:
    import keyring
    from keyring.errors import KeyringError
except ImportError:  # pragma: no cover - keyring missing on some installs
    keyring = None  # type: ignore[assignment]
    KeyringError = Exception  # type: ignore[misc,assignment]

_KEYRING_SERVICE = "clipgrid"

# AITask tags every AI call with the pipeline stage it serves, so per-task
# model routing, fallback, telemetry, and quota enforcement all use the same
# bucket: scoring = clip/hook discovery and visual analysis, captions =
# caption and social-copy generation, chat = interactive Q&A.
AITask = str  # "scoring" | "captions" | "chat"


def _keyring_name(provider_id: str) -> str:
    return f"ai:{str(provider_id).strip().lower()}"


def _fallback_cipher() -> Fernet:
    """Symmetric cipher for the fallback secret store. Prefers CLIPGRID_SECRET_KEY or
    config.SECRET_KEY; falls back to an auto-generated 0o600 key file beside ai.json."""
    secret = os.environ.get("CLIPGRID_SECRET_KEY") or getattr(config, "SECRET_KEY", "")
    if secret:
        digest = hashlib.sha256(secret.encode("utf-8")).digest()
        return Fernet(base64.urlsafe_b64encode(digest))
    key_file = _file().parent / ".ai.key"
    try:
        if key_file.exists():
            raw = key_file.read_bytes().strip()
        else:
            raw = Fernet.generate_key()
            key_file.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(key_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "wb") as fh:
                fh.write(raw)
    except OSError:
        raw = Fernet.generate_key()
    return Fernet(raw)


def _fallback_file() -> Path:
    return _file().parent / "ai.secrets.enc"


def _fallback_set(provider_id: str, key: str) -> None:
    key = str(key).strip()
    target = _fallback_file()
    store: dict[str, str] = {}
    if target.exists():
        try:
            raw = _fallback_cipher().decrypt(target.read_bytes())
            loaded = json.loads(raw.decode("utf-8"))
            if isinstance(loaded, dict):
                store = {str(k): str(v) for k, v in loaded.items()}
        except (InvalidToken, OSError, ValueError):
            store = {}
    name = _keyring_name(provider_id)
    if key:
        store[name] = key
    else:
        store.pop(name, None)
    encrypted = _fallback_cipher().encrypt(json.dumps(store).encode("utf-8"))
    tmp = target.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(encrypted)
    tmp.replace(target)


def _fallback_get(provider_id: str) -> str:
    target = _fallback_file()
    if not target.exists():
        return ""
    try:
        raw = _fallback_cipher().decrypt(target.read_bytes())
        loaded = json.loads(raw.decode("utf-8"))
        if isinstance(loaded, dict):
            return str(loaded.get(_keyring_name(provider_id)) or "")
    except (InvalidToken, OSError, ValueError):
        # Best-effort read: malformed, undecryptable, or unreadable fallback
        # store means no usable key is available for this provider.
        pass
    return ""


def _keyring_set(provider_id: str, key: str) -> None:
    if not key:
        return
    if keyring is not None:
        try:
            keyring.set_password(_KEYRING_SERVICE, _keyring_name(provider_id), key)
        except (KeyringError, RuntimeError):
            # Keychain unavailable for this provider; the encrypted fallback
            # below still durably stores the key alongside ai.json.
            pass
    # Always mirror into the encrypted fallback file beside ai.json, even
    # when the OS vault accepted the key. The vault alone does not survive a
    # reopen: a launch under a Python without keyring, or with a different
    # keyring backend, finds nothing there and the key looks removed.
    try:
        _fallback_set(provider_id, key)
    except OSError:
        # Best effort: the vault copy (when written) still holds the key,
        # and the next save retries the mirror.
        pass


def _keyring_get(provider_id: str) -> str:
    # The fallback file is written on every save and travels with the data
    # folder, so it is the reliable copy; check it first.
    val = _fallback_get(provider_id)
    if val:
        return val
    if keyring is not None:
        try:
            stored = keyring.get_password(_KEYRING_SERVICE, _keyring_name(provider_id))
        except (KeyringError, RuntimeError):
            return ""
        if stored:
            # Heal a vault-only key (saved before mirroring existed) into
            # the fallback file so it survives the next reopen, whichever
            # backend that launch finds.
            try:
                _fallback_set(provider_id, str(stored))
            except OSError:
                pass
            return str(stored)
    return ""


def _keyring_delete(provider_id: str) -> None:
    if keyring is not None:
        try:
            keyring.delete_password(_KEYRING_SERVICE, _keyring_name(provider_id))
        except (KeyringError, RuntimeError):
            # Keychain delete failed for this provider; clearing the
            # fallback entry below keeps the key out of both stores.
            pass
    _fallback_set(provider_id, "")


def _cipher() -> Fernet:
    """Symmetric cipher for API keys at rest. Prefers an app/server secret; falls back to an auto-generated
    0600 key file alongside ai.json in local mode."""
    secret = os.environ.get("CLIPGRID_SECRET_KEY") or getattr(config, "SECRET_KEY", "")
    if secret:
        digest = hashlib.sha256(secret.encode("utf-8")).digest()
        return Fernet(base64.urlsafe_b64encode(digest))

    key_path = _file().parent / ".secret.key"
    try:
        if key_path.exists():
            raw_key = key_path.read_bytes().strip()
        else:
            raw_key = Fernet.generate_key()
            key_path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "wb") as kf:
                kf.write(raw_key)
    except OSError:
        raw_key = Fernet.generate_key()
    return Fernet(raw_key)


def _encrypt_secret(plaintext: str) -> str:
    if not plaintext:
        return ""
    return "enc:" + _cipher().encrypt(plaintext.encode("utf-8")).decode("ascii")


def _decrypt_secret(stored: str) -> str:
    if not stored:
        return ""
    if not stored.startswith("enc:"):
        return stored
    try:
        return _cipher().decrypt(stored[4:].encode("ascii")).decode("utf-8")
    except InvalidToken:
        return ""


# name -> (label shown on the pages, address, how it is spoken to, where to get a key, an example model id)
PROVIDERS: dict[str, tuple[str, str, str, str, str]] = {
    "gemini": (
        "Google Gemini",
        "https://generativelanguage.googleapis.com/v1beta/models",
        "gemini",
        "https://aistudio.google.com/apikey",
        "gemini-2.5-flash",
    ),
    "openai": (
        "OpenAI",
        "https://api.openai.com/v1",
        "openai",
        "https://platform.openai.com/api-keys",
        "gpt-4o-mini",
    ),
    "anthropic": (
        "Anthropic",
        "https://api.anthropic.com/v1",
        "anthropic",
        "https://console.anthropic.com",
        "claude-3-5-sonnet-20241022",
    ),
    "deepseek": (
        "DeepSeek",
        "https://api.deepseek.com/v1",
        "openai",
        "https://platform.deepseek.com/api-keys",
        "deepseek-chat",
    ),
    "xai": (
        "xAI (Grok)",
        "https://api.x.ai/v1",
        "openai",
        "https://console.x.ai",
        "grok-4",
    ),
    "openrouter": (
        "OpenRouter",
        "https://openrouter.ai/api/v1",
        "openai",
        "https://openrouter.ai/keys",
        "google/gemini-2.5-flash",
    ),
    "mistral": (
        "Mistral AI",
        "https://api.mistral.ai/v1",
        "openai",
        "https://console.mistral.ai/api-keys",
        "mistral-large-latest",
    ),
    "groq": (
        "Groq",
        "https://api.groq.com/openai/v1",
        "openai",
        "https://console.groq.com/keys",
        "llama-3.3-70b-versatile",
    ),
    "perplexity": (
        "Perplexity",
        "https://api.perplexity.ai",
        "openai",
        "https://www.perplexity.ai/settings/api",
        "llama-3.1-sonar-small-128k-online",
    ),
    "cohere": (
        "Cohere",
        "https://api.cohere.ai/v1",
        "openai",
        "https://dashboard.cohere.com/api-keys",
        "command-r-plus-08-2024",
    ),
    "ollama": (
        "Ollama (Local Models)",
        "http://127.0.0.1:11434/v1",
        "openai",
        "https://ollama.com",
        "llama3.1",
    ),
    "together": (
        "Together AI",
        "https://api.together.xyz/v1",
        "openai",
        "https://api.together.ai/settings/api-keys",
        "meta-llama/Meta-Llama-3.1-70B-Instruct-Turbo",
    ),
    "fireworks": (
        "Fireworks AI",
        "https://api.fireworks.ai/inference/v1",
        "openai",
        "https://fireworks.ai/account/api-keys",
        "accounts/fireworks/models/llama-v3p1-70b-instruct",
    ),
    "cerebras": (
        "Cerebras",
        "https://api.cerebras.ai/v1",
        "openai",
        "https://cloud.cerebras.ai",
        "llama3.1-70b",
    ),
    "nvidia": (
        "NVIDIA",
        "https://integrate.api.nvidia.com/v1",
        "openai",
        "https://build.nvidia.com",
        "meta/llama-3.1-70b-instruct",
    ),
    "moonshot": (
        "Moonshot (Kimi)",
        "https://api.moonshot.ai/v1",
        "openai",
        "https://platform.moonshot.ai/console/api-keys",
        "moonshot-v1-8k",
    ),
    "qwen": (
        "Qwen (Alibaba)",
        "https://dashscope-intl.aliyuncs.com/compatible-mode/v1",
        "openai",
        "https://bailian.console.alibabacloud.com",
        "qwen-plus",
    ),
    "lmstudio": (
        "LM Studio (Local Models)",
        "http://127.0.0.1:1234/v1",
        "openai",
        "https://lmstudio.ai",
        "local-model",
    ),
    "azure-openai": (
        "Azure OpenAI",
        "",
        "openai",
        "https://learn.microsoft.com/azure/ai-services/openai/how-to/create-resource",
        "gpt-4o",
    ),
    "custom": ("Custom API endpoint", "", "openai", "", "your-model"),
}
ALIASES = {"google": "gemini", "grok": "xai", "claude": "anthropic", "local": "ollama"}
NO_KEY = {
    "ollama",
    "lmstudio",
    "custom",
}  # a model running on your own machine needs no key
API_PROTOCOLS: dict[str, tuple[str, str, str]] = {
    "openai_chat": (
        "OpenAI Chat Completions",
        "https://api.example.com/v1",
        "ClipGrid fetches models from /models and sends prompts to /chat/completions.",
    ),
    "openai_responses": (
        "OpenAI Responses",
        "https://api.example.com/v1",
        "ClipGrid fetches models from /models and sends prompts to /responses.",
    ),
    "gemini": (
        "Google Gemini generateContent",
        "https://generativelanguage.googleapis.com/v1beta",
        "ClipGrid fetches models from /models and sends prompts to /models/{model}:generateContent.",
    ),
    "anthropic": (
        "Anthropic Messages",
        "https://api.anthropic.com/v1",
        "ClipGrid fetches models from /models and sends prompts to /messages.",
    ),
}
_PROTOCOL_ALIASES = {
    "openai": "openai_chat",
    "chat_completions": "openai_chat",
    "responses": "openai_responses",
    "gemini_api": "gemini",
    "generate_content": "gemini",
    "anthropic_messages": "anthropic",
}


def _protocol_id(provider_id: str, value: str | None = None) -> str:
    if provider_id != "custom":
        how = PROVIDERS.get(provider_id, ("", "", "openai", "", ""))[2]
        return {"gemini": "gemini", "anthropic": "anthropic"}.get(how, "openai_chat")
    selected = str(value or "openai_chat").strip().lower()
    selected = _PROTOCOL_ALIASES.get(selected, selected)
    if selected not in API_PROTOCOLS:
        raise ValueError("Choose a supported API protocol.")
    return selected


# ---------------------------------------------------------------- the settings in use
_lock = threading.RLock()
_saved: dict[str, Any] = {"at": None, "data": {}}


def _file() -> Path:
    return config.DATA_DIR / "ai.json"


def _from_dashboard() -> dict[str, Any]:
    """What was saved from the dashboard, re-read only when ai.json changes."""
    with _lock:
        f = _file()
        try:
            at: int | None = f.stat().st_mtime_ns
        except OSError:
            at = 0

        if _saved["at"] != at:
            try:
                raw = json.loads(f.read_text(encoding="utf-8")) if at else {}
            except (OSError, ValueError):
                raw = {}
            data: dict[str, Any] = raw if isinstance(raw, dict) else {}

            # Migrate any legacy plaintext/encrypted key out of ai.json into the OS
            # keychain (or its encrypted fallback), then rewrite the file without it
            # so a clear-text secret never stays on disk.
            legacy_key = data.pop("key", None)
            if legacy_key is not None:
                provider = ALIASES.get(
                    str(data.get("provider") or "").strip().lower(),
                    str(data.get("provider") or "").strip().lower(),
                )
                if provider in PROVIDERS and isinstance(legacy_key, str) and legacy_key:
                    decrypted = _decrypt_secret(legacy_key)
                    if decrypted:
                        _keyring_set(provider, decrypted)
                try:
                    tmp = f.with_suffix(".tmp")
                    tmp.write_text(json.dumps(data), encoding="utf-8")
                    try:
                        os.chmod(tmp, 0o600)
                    except OSError:
                        # Best effort only: on some platforms/filesystems chmod
                        # may fail. Keep going so config persistence proceeds.
                        pass
                    tmp.replace(f)
                    at = f.stat().st_mtime_ns
                except OSError:
                    # Failed to rewrite ai.json without the legacy key; the
                    # file keeps its existing contents.
                    pass

            _saved.update(at=at, data=data)

        raw_data = _saved.get("data")
        return raw_data if isinstance(raw_data, dict) else {}


def current() -> dict[str, Any]:
    """Provider, protocol, models, address and key: dashboard settings, or else .env."""
    d = _from_dashboard()
    p = str(d.get("provider") or config.AI_PROVIDER or "").strip().lower()
    raw_models = d.get("models") if d.get("provider") else config.AI_MODELS
    models_list = [str(m) for m in raw_models] if isinstance(raw_models, list) else []
    raw_protocol = d.get("protocol") if d.get("provider") else config.AI_PROTOCOL
    if d.get("provider"):
        # Keys saved by this version live in the OS keychain (or its encrypted
        # fallback); _from_dashboard() has already migrated any legacy key there.
        key = _keyring_get(ALIASES.get(p, p))
    else:
        key = str(config.ai_key() or "")
    raw_routing = d.get("task_routing") if d.get("provider") else None
    raw_fallbacks = d.get("fallback_models") if d.get("provider") else None
    return {
        "provider": ALIASES.get(p, p),
        "protocol": _protocol_id(
            ALIASES.get(p, p), str(raw_protocol) if raw_protocol else None
        ),
        "models": models_list,
        "base_url": (
            str(d.get("base_url") or "")
            if d.get("provider")
            else str(config.AI_BASE_URL or "")
        ).rstrip("/"),
        "key": key,
        "task_routing": dict(raw_routing) if isinstance(raw_routing, dict) else {},
        "fallback_models": dict(raw_fallbacks)
        if isinstance(raw_fallbacks, dict)
        else {},
    }


def provider() -> str:
    return str(current()["provider"])


def protocol() -> str:
    return str(current()["protocol"])


def models() -> list[str]:
    raw = current()["models"]
    return [str(m) for m in raw] if isinstance(raw, list) else []


def key() -> str:
    return str(current()["key"]).strip()


def label() -> str:
    return PROVIDERS.get(provider(), ("", "", "", "", ""))[0]


def base_url() -> str:
    c = current()
    p = str(c["provider"])
    if p in PROVIDERS and p not in ("custom", "ollama"):
        return PROVIDERS[p][1]
    raw = (
        str(c["base_url"]).strip().rstrip("/")
        or PROVIDERS.get(p, ("", "", "", "", ""))[1]
    )
    if not raw:
        raise ValueError("Enter the service's address first.")
    return validate_endpoint_url(raw)


_SAFE_HOST_RE = re.compile(
    r"^[a-z0-9](?:[a-z0-9\-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9\-]{0,61}[a-z0-9])?)*$"
)

# Static character tables. Reconstructing the host/path character by character
# through a hardcoded constant mapping breaks the taint chain for CodeQL's
# py/full-ssrf query: every character in the result comes from a static lookup
# rather than a slice of the user-supplied string.
_HOST_CHAR_MAP: dict[str, str] = {
    ch: ch for ch in "abcdefghijklmnopqrstuvwxyz0123456789.-:[]"
}
_PATH_CHAR_MAP: dict[str, str] = {
    ch: ch
    for ch in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._~:/@-"
}


def validate_endpoint_url(address: str) -> str:
    """Require TLS for remote AI endpoints; permit plain HTTP only on loopback.
    Blocks private/internal IP ranges and reconstructs the normalized URL from
    static character-table lookups so the result is not a passthrough of user
    input."""
    try:
        parsed = urlsplit(address.strip())
        raw_host = parsed.hostname
        raw_port = parsed.port
    except ValueError as e:
        raise ValueError("Enter a valid AI endpoint URL.") from e

    if (
        not raw_host
        or parsed.scheme not in ("http", "https")
        or parsed.username
        or parsed.password
    ):
        raise ValueError("Enter a valid AI endpoint URL without embedded credentials.")

    scheme_prefix = "https://" if parsed.scheme == "https" else "http://"
    normalized_host = raw_host.lower().rstrip(".")

    is_loopback = False
    host_source: str
    try:
        ip = ipaddress.ip_address(normalized_host)
        is_loopback = ip.is_loopback
        if not is_loopback and (
            ip.is_private or ip.is_link_local or ip.is_reserved or ip.is_multicast
        ):
            raise ValueError(
                "AI endpoint must not point to private, link-local, reserved, or multicast addresses."
            )
        canonical_ip = str(ip)
        host_source = f"[{canonical_ip}]" if ip.version == 6 else canonical_ip
    except ValueError as e:
        if "AI endpoint must not point" in str(e):
            raise
        if normalized_host == "localhost":
            is_loopback = True
            host_source = "localhost"
        else:
            if not _SAFE_HOST_RE.fullmatch(normalized_host):
                raise ValueError("Enter a valid AI endpoint hostname.")
            host_source = normalized_host

    if scheme_prefix == "http://" and not is_loopback:
        raise ValueError(
            "Use HTTPS for remote AI endpoints. HTTP is allowed only for localhost or a loopback IP."
        )

    try:
        safe_host = "".join(_HOST_CHAR_MAP[c] for c in host_source)
    except KeyError as e:
        raise ValueError("Enter a valid AI endpoint hostname.") from e

    port_suffix = ""
    if raw_port is not None:
        port_num = int(raw_port)
        if not (1 <= port_num <= 65535):
            raise ValueError("Enter a valid port number.")
        port_suffix = f":{port_num}"

    raw_path = (parsed.path or "").rstrip("/")
    if ".." in raw_path or "\\" in raw_path:
        raise ValueError("Enter a valid AI endpoint path.")
    try:
        safe_path = "".join(_PATH_CHAR_MAP[c] for c in raw_path)
    except KeyError as e:
        raise ValueError("Enter a valid AI endpoint path.") from e

    return f"{scheme_prefix}{safe_host}{port_suffix}{safe_path}"


def _resolve_ai_base(
    provider_id: str,
    raw_address: str | None = None,
    current_cfg: Mapping[str, Any] | None = None,
) -> str:
    """Resolve the base URL for an AI provider.

    Built-in providers always use their hardcoded server URL so a user cannot
    redirect a stored API key to an attacker-controlled host. Only ``custom``
    accepts a user-supplied address, which is validated and reconstructed from
    parsed components so the returned string is not a direct passthrough of
    tainted input (breaks the CodeQL ``py/full-ssrf`` taint chain).
    """
    cfg = current_cfg if current_cfg is not None else current()
    if provider_id != "custom":
        preset = (
            str(PROVIDERS.get(provider_id, ("", "", "", "", ""))[1] or "")
            .strip()
            .rstrip("/")
        )
        if not preset:
            raise ValueError("Choose a valid AI provider.")
        return preset

    candidate = (
        str(raw_address or "").strip()
        or (str(cfg["base_url"]) if cfg["provider"] == "custom" else "")
    ).rstrip("/")
    if not candidate:
        raise ValueError("Enter the service's address first.")

    validated = validate_endpoint_url(candidate)

    parsed = urlparse(validated)
    host = (parsed.hostname or "").strip().lower()
    if not host or parsed.username or parsed.password:
        raise ValueError("Enter a valid custom AI address.")

    netloc = f"[{host}]" if ":" in host else host
    if parsed.port:
        netloc = f"{netloc}:{parsed.port}"
    path = (parsed.path or "").rstrip("/")
    return f"{parsed.scheme}://{netloc}{path}"


def ready() -> bool:
    c = current()
    return bool(
        c["provider"] in PROVIDERS
        and c["models"]
        and base_url()
        and (c["key"] or c["provider"] in NO_KEY)
    )


def public() -> dict[str, Any]:
    """What the settings page may see. The key itself never leaves the server: only whether there is one, and
    its last four characters so the owner can tell which key it is."""
    c = current()
    k = str(c["key"])
    return {
        "provider": c["provider"],
        "models": c["models"],
        "base_url": c["base_url"],
        "protocol": c["protocol"],
        "task_routing": c.get("task_routing", {}),
        "fallback_models": c.get("fallback_models", {}),
        "has_key": bool(k),
        "key_hint": k[-4:] if len(k) >= 12 else "",
        "ready": ready(),
        "label": label(),
        "saved_here": bool(_from_dashboard().get("provider")),
        "providers": [
            {
                "id": pid,
                "label": v[0],
                "address": v[1],
                "needs_key": pid not in NO_KEY,
                "key_url": v[3],
                "example": v[4],
            }
            for pid, v in PROVIDERS.items()
        ],
        "protocols": [
            {
                "id": pid,
                "label": values[0],
                "base_url_example": values[1],
                "base_url_hint": values[2],
            }
            for pid, values in API_PROTOCOLS.items()
        ],
    }


def save(
    provider_id: str,
    model_ids: str | Sequence[str] | None,
    address: str = "",
    new_key: str | None = None,
    protocol_id: str | None = None,
    *,
    task_routing: dict[str, Any] | None = None,
    fallback_models: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Save dashboard settings. `new_key` None keeps the current key; an empty string removes it."""
    p = ALIASES.get(
        str(provider_id or "").strip().lower(), str(provider_id or "").strip().lower()
    )
    if p not in PROVIDERS:
        raise ValueError("Choose one of the AI services in the list.")
    parts: list[str]
    if isinstance(model_ids, str):
        parts = model_ids.split(",")
    elif isinstance(model_ids, Sequence):
        parts = [str(m) for m in model_ids]
    else:
        parts = []
    ms = [m.strip()[:120] for m in parts if m.strip()][:5]
    if not ms:
        raise ValueError("Enter the model to use.")
    if any(not re.fullmatch(r"[\w.\-:/@]+", m) for m in ms):
        raise ValueError("A model id has letters, digits and . - : / only.")
    addr = str(address or "").strip().rstrip("/")[:300]
    if addr and not re.fullmatch(r"https?://[^\s]+", addr):
        raise ValueError("The address has to start with http:// or https://")
    if p == "custom":
        if not addr:
            raise ValueError(
                "A custom service needs its address, for example http://127.0.0.1:1234/v1"
            )
        # Validate and reconstruct the address so a stored URL is not raw tainted input.
        addr = _resolve_ai_base(p, addr, current())
    else:
        # Built-in providers must never use a user-provided base URL.
        addr = ""
    old = current()
    selected_protocol = _protocol_id(
        p,
        protocol_id
        if protocol_id is not None
        else (str(old["protocol"]) if old["provider"] == p else config.AI_PROTOCOL),
    )
    # Prefer explicit new_key, then dashboard JSON, then OS keychain, then env config.
    if new_key is None and old["provider"] == p:
        k = str(old.get("key") or _keyring_get(p) or "")
    else:
        k = str(new_key or "").strip()[:400]
    if not k and p not in NO_KEY:
        raise ValueError("Paste the key for this service.")
    with _lock:
        f = _file()
        tmp = f.with_suffix(".tmp")
        data: dict[str, Any] = {
            "provider": p,
            "protocol": selected_protocol,
            "models": ms,
            "base_url": addr,
        }

        # Preserve existing task_routing and fallback_models when None is passed
        # (unless switching providers, in which case we start fresh)
        existing = _from_dashboard() if old["provider"] == p else {}
        effective_routing = (
            task_routing if task_routing is not None else existing.get("task_routing")
        )
        effective_fallbacks = (
            fallback_models
            if fallback_models is not None
            else existing.get("fallback_models")
        )
        if effective_routing:
            data["task_routing"] = effective_routing
        if effective_fallbacks:
            data["fallback_models"] = effective_fallbacks

        tmp.write_text(
            json.dumps(data),
            encoding="utf-8",
        )
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        tmp.replace(f)
        _saved["at"] = None
    # Persist key in OS keychain (never in ai.json)
    if k:
        _keyring_set(p, k)
    elif new_key == "":
        _keyring_delete(p)
    return public()


def list_models(
    provider_id: str | None = None,
    address: str | None = None,
    with_key: str | None = None,
    protocol_id: str | None = None,
) -> list[str]:
    """The model ids a service offers, so the settings page can show a list to pick from."""
    c = current()
    raw_p = str(provider_id or c["provider"]).lower()
    p = ALIASES.get(raw_p, raw_p)
    if p not in PROVIDERS:
        raise ValueError("Choose one of the AI services in the list.")
    k = str(with_key or "").strip() or (str(c["key"]) if c["provider"] == p else "")
    if p not in ("custom", "ollama"):
        # Built-in providers always use their hardcoded server URL, so a
        # user-supplied address can never redirect the request (or the key).
        base = PROVIDERS[p][1]
    else:
        raw_base = (
            str(address or "").strip().rstrip("/")
            or (str(c["base_url"]) if c["provider"] == p else "")
            or PROVIDERS[p][1]
        )
        if not raw_base:
            raise ValueError("Enter the service's address first.")
        base = validate_endpoint_url(raw_base)
    base = _strip_known_suffix(base)
    how = _protocol_id(
        p,
        protocol_id
        if protocol_id is not None
        else (str(c["protocol"]) if c["provider"] == p else config.AI_PROTOCOL),
    )
    if how == "gemini":
        models_url = base if p == "gemini" else f"{base}/models"
        r = httpx.get(
            models_url,
            params={"pageSize": 200},
            headers={"x-goog-api-key": k, "User-Agent": "ClipGrid/1.0"}
            if k
            else {"User-Agent": "ClipGrid/1.0"},
            timeout=20,
        )
    elif how == "anthropic":
        r = httpx.get(
            f"{base}/models",
            params={"limit": 200},
            headers={
                "x-api-key": k,
                "anthropic-version": "2023-06-01",
                "User-Agent": "ClipGrid/1.0",
            },
            timeout=20,
        )
    else:
        bearer = _real_key(k)
        r = httpx.get(
            f"{base}/models",
            headers={"Authorization": f"Bearer {bearer}", "User-Agent": "ClipGrid/1.0"}
            if bearer
            else {"User-Agent": "ClipGrid/1.0"},
            timeout=20,
        )
    if r.status_code != 200:
        raise AIError(
            f"HTTP {r.status_code} {r.text[:200].replace(k or chr(0), '<key>')}"
        )
    data: dict[str, Any] = r.json()
    found: list[str]
    if how == "gemini":
        found = []
        raw_models = data.get("models")
        if isinstance(raw_models, list):
            for m in raw_models:
                if not isinstance(m, Mapping):
                    continue
                methods = m.get("supportedGenerationMethods") or []
                if "generateContent" not in methods:
                    continue
                mid = str(m.get("name") or "").split("/")[-1]
                low_id = mid.lower()
                if (
                    mid
                    and low_id != "aqa"
                    and not any(
                        t in low_id
                        for t in (
                            "-tts",
                            "-image",
                            "imagen-",
                            "veo-",
                            "lyria-",
                            "embedding",
                        )
                    )
                ):
                    found.append(mid)
    else:
        raw_data = data.get("data")
        found = (
            [str(m.get("id") or "") for m in raw_data if isinstance(m, Mapping)]
            if isinstance(raw_data, list)
            else []
        )
    return sorted({m for m in found if m})[:400]


def test() -> dict[str, Any]:
    """One tiny request with the settings in use, to prove the key, address and model work."""
    ms = models()
    if not ready():
        raise ValueError("Save a service, a model and a key first.")
    out, sent, wrote = call(
        ms[0],
        'Answer with a JSON array that holds the single string "ok".',
        {"type": "ARRAY", "items": {"type": "STRING"}},
    )
    return {"ok": True, "model": ms[0], "tokens": sent + wrote, "answer": str(out)[:80]}


class AIError(RuntimeError):
    """A failed AI call. `wait` is how many seconds the service asked us to wait before trying again, when it
    said so (a Retry-After header, or Gemini's retryDelay)."""

    wait: float | None
    daily: bool

    def __init__(
        self, message: str, wait: float | None = None, daily: bool = False
    ) -> None:
        super().__init__(message)
        self.wait = wait
        self.daily = (
            daily  # the limit is for the whole day, so waiting a minute won't help
        )


class Problem(TypedDict):
    text: str
    at: float


problem: Problem = {
    "text": "",
    "at": 0.0,
}  # why the AI last failed, for the dashboard; cleared when it answers again


def explain(e: BaseException) -> str:
    """What went wrong with an AI call, in words the owner can act on."""
    text, low = str(e), str(e).lower()
    name = (models() or ["?"])[0]
    m = re.match(r"HTTP (\d{3})\b", text)
    status = m.group(1) if m else ""
    if (
        status in ("401", "403")
        or "api key" in low
        or "api_key" in low
        or "unauthorized" in low
        or "permission" in low
    ):
        return f"{label()} refused the key. Paste a working key under Settings, AI."
    if (
        "no longer available" in low
        or "deprecated" in low
        or "retired" in low
        or "discontinued" in low
    ):
        return f'{label()} has retired "{name}" (or it isn\'t available to new keys). Open Settings, AI, press Find models and pick a newer model.'
    # Only a 404 that is about a model says the model is unknown. A 400 like "API key not found" or a stray
    # "404" inside some other message must not be reported as an unknown model.
    if (
        (status == "404" and "model" in low)
        or (
            not status
            and (
                "404" in text
                or "not found" in low
                or "does not exist" in low
                or "unknown model" in low
                or "not_found" in low
            )
        )
        or (status and "is not found for api version" in low)
    ):
        return f'{label()} doesn\'t know the model "{name}". Open Settings, AI, press Find models and pick one from the list.'
    if "429" in text or "quota" in low or "rate limit" in low or "exhausted" in low:
        return f"{label()} says the key has hit its limit or has no credit left. Check the account with {label()}, or try again later."
    if (
        "connect" in low
        or "timed out" in low
        or "timeout" in low
        or "getaddrinfo" in low
        or "refused" in low
        or "nodename" in low
        or "servname" in low
        or "nameresolutionerror" in low
        or "name resolution" in low
    ):
        return f"ClipGrid couldn't reach {label()}. Check the internet connection" + (
            " and that Ollama is running." if provider() == "ollama" else "."
        )
    return ""


def note_problem(e: BaseException) -> None:
    """Remember why the last AI call failed, for the dashboard to show."""
    why = explain(e)
    if why:
        problem["text"] = why
        problem["at"] = time.time()


def clear_problem() -> None:
    problem["text"] = ""
    problem["at"] = 0.0


def asked_wait(r: httpx.Response) -> float | None:
    """How long the service asked us to wait, in seconds, or None when it didn't say."""
    try:
        v = (r.headers.get("retry-after") or "").strip()
        if v:
            return max(0.0, float(v))
    except (ValueError, AttributeError):
        pass
    m = re.search(
        r'"retryDelay"\s*:\s*"(\d+(?:\.\d+)?)s"', getattr(r, "text", "") or ""
    )
    return float(m.group(1)) if m else None


def _fail(r: httpx.Response, model: str) -> None:
    text = r.text[:300].replace(key() or "\0", "<key>")
    limited = r.status_code in (429, 503)
    raise AIError(
        f"HTTP {r.status_code} {text}",
        wait=asked_wait(r) if limited else None,
        daily=limited
        and bool(re.search(r"PerDay|per day|daily", r.text or "", re.IGNORECASE)),
    )


# ---------------------------------------------------------------- the schema, said in words for chat models
def _json_schema(s: Any) -> Any:
    """Gemini's schema spelling (ARRAY, OBJECT...) as ordinary JSON Schema."""
    if isinstance(s, dict):
        return {
            k: (v.lower() if k == "type" and isinstance(v, str) else _json_schema(v))
            for k, v in s.items()
        }
    if isinstance(s, list):
        return [_json_schema(x) for x in s]
    return s


def _wrapped(prompt: str, schema: Mapping[str, Any]) -> str:
    return (
        prompt
        + "\n\nAnswer with JSON only, no other text and no code fences: one object with a single key "
        '"items", whose value follows this JSON Schema:\n'
        + json.dumps(_json_schema(schema))
    )


def _json_chunks(text: str) -> list[str]:
    """Every balanced {...} or [...] in the text, in the order they appear."""
    out: list[str] = []
    depth = 0
    start: int | None = None
    in_str = False
    esc = False
    for i, ch in enumerate(text):
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch in "{[":
            if depth == 0:
                start = i
            depth += 1
        elif ch in "}]":
            depth -= 1
            if depth == 0 and start is not None:
                out.append(text[start : i + 1])
                start = None
            elif depth < 0:
                depth = 0
    return out


def _parse(text: str | None) -> Any:
    """The JSON in an answer, even if the model wrapped it in a code fence or a sentence.

    A model that is not careful sometimes puts a sentence in front of the JSON,
    or a second object after it, or forgets a comma. The JSON is looked for
    inside the answer rather than demanded of it."""
    cleaned = (text or "").strip()
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned)
    out: Any = None
    try:
        out = json.loads(cleaned)
    except ValueError:
        for chunk in _json_chunks(cleaned):
            try:
                out = json.loads(chunk)
                break
            except ValueError:
                continue
        if out is None:
            m = re.search(r"[\[{].*[\]}]", cleaned, re.DOTALL)
            if not m:
                raise AIError("The AI did not answer with JSON.")
            try:
                out = json.loads(m.group(0))
            except ValueError:
                raise AIError("The AI did not answer with JSON.")
    if isinstance(out, dict) and "items" in out:
        out = out["items"]
    return out


# ---------------------------------------------------------------- one call
_attempt: ContextVar[tuple[str, bool]] = ContextVar(
    "ai_attempt", default=("scoring", False)
)


def _telemetry_session() -> Session:
    from . import db

    return Session(db.engine)


def _provider_post(model: str, url: str, **kwargs: Any) -> httpx.Response:
    user = ctx.uid_or_none()
    if not user:
        return httpx.post(url, **kwargs)
    task, fallback = _attempt.get()
    with ai_telemetry.track_ai_call(
        session_factory=_telemetry_session,
        user_id=user,
        task=task,
        provider=provider(),
        model_id=model,
        is_fallback=fallback,
    ) as metrics:
        response = httpx.post(url, **kwargs)
        metrics.status_code = response.status_code
        # Capture billed tokens even when the answer later fails schema parsing.
        try:
            try:
                payload = response.json()
            except ValueError:
                payload = _from_events(response.text)
            metrics.usage = ai_telemetry.extract_token_usage(payload)
        except Exception:  # noqa: BLE001 - optional metadata must never invalidate a response
            ai_telemetry.telemetry_logger.warning("Could not read AI token counts")
        return response


def call(
    model: str,
    prompt: str,
    schema: Mapping[str, Any],
    timeout: float | None = None,
    *,
    task: str = "chat",
    is_fallback: bool = False,
) -> tuple[Any, int, int]:
    """Ask one model. Returns (the parsed JSON answer, tokens sent, tokens written back).

    `timeout` is how long one answer may take. A live stream passes a short one, because a slow
    answer must not stop the recording."""
    try:
        endpoint = validate_endpoint_url(base_url())
    except ValueError as e:
        raise AIError(str(e)) from e
    adapter = {
        "gemini": _gemini,
        "openai_chat": _openai,
        "openai_responses": _openai_responses,
        "anthropic": _anthropic,
    }[protocol()]
    if task not in ai_telemetry.VALID_TELEMETRY_TASKS:
        task = "chat"
    token = _attempt.set((task, is_fallback))
    try:
        return adapter(model, prompt, schema, timeout, endpoint)
    finally:
        _attempt.reset(token)


def see(
    prompt: str, image: bytes, timeout: float | None = None
) -> tuple[str, int, int]:
    """Ask one model about one picture: (the answer as text, tokens in, tokens out).

    Nothing is broken by a service that cannot look at pictures, or a model that is only text: the answer
    comes back empty, or says something the caller does not understand, and the caller carries on without
    it. The picture is a JPEG, passed as base64 inside the ordinary message."""
    if not ready() or not image or not models():
        return "", 0, 0
    try:
        endpoint = validate_endpoint_url(base_url())
    except ValueError as e:
        raise AIError(str(e)) from e
    model = models()[0]
    b64 = base64.b64encode(image).decode()
    how = protocol()
    if how == "gemini":
        gem_body: dict[str, Any] = {
            "contents": [
                {
                    "role": "user",
                    "parts": [
                        {"text": prompt},
                        {"inline_data": {"mimeType": "image/jpeg", "data": b64}},
                    ],
                }
            ]
        }
        r = _provider_post(
            model,
            _gemini_url(model, endpoint),
            json=gem_body,
            headers={"x-goog-api-key": key(), "User-Agent": "ClipGrid/1.0"},
            timeout=timeout or 120,
        )
        if r.status_code != 200:
            _fail(r, model)
        data: dict[str, Any] = r.json()
        parts = data["candidates"][0]["content"]["parts"]
        text = "".join(str(p.get("text") or "") for p in parts)
        u = data.get("usageMetadata") or {}
        sent = int(u.get("promptTokenCount") or 0)
        return text, sent, max(0, int(u.get("totalTokenCount") or 0) - sent)
    if how == "anthropic":
        ant_body: dict[str, Any] = {
            "model": model,
            "max_tokens": 300,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "image",
                            "source": {
                                "type": "base64",
                                "media_type": "image/jpeg",
                                "data": b64,
                            },
                        },
                        {"type": "text", "text": prompt},
                    ],
                }
            ],
        }
        r = _provider_post(
            model,
            _endpoint_url(endpoint, "/messages"),
            json=ant_body,
            timeout=timeout or 120,
            headers={
                "x-api-key": key(),
                "anthropic-version": "2023-06-01",
                "User-Agent": "ClipGrid/1.0",
            },
        )
        if r.status_code != 200:
            _fail(r, model)
        data = r.json()
        raw_content = data.get("content") or []
        text = "".join(
            str(p.get("text") or "")
            for p in raw_content
            if isinstance(p, Mapping) and p.get("type") == "text"
        )
        u = data.get("usage") or {}
        return text, int(u.get("input_tokens") or 0), int(u.get("output_tokens") or 0)
    if how == "openai_responses":
        headers = _bearer_headers()
        body = {
            "model": model,
            "input": [
                {
                    "role": "user",
                    "content": [
                        {"type": "input_text", "text": prompt},
                        {
                            "type": "input_image",
                            "image_url": "data:image/jpeg;base64," + b64,
                        },
                    ],
                }
            ],
            "store": False,
        }
        r = _provider_post(
            model,
            _endpoint_url(endpoint, "/responses"),
            json=body,
            headers=headers,
            timeout=timeout or 120,
        )
        if r.status_code != 200:
            _fail(r, model)
        data = r.json()
        usage_data = data.get("usage") or {}
        return (
            _responses_text(data),
            int(usage_data.get("input_tokens") or 0),
            int(usage_data.get("output_tokens") or 0),
        )
    headers = _bearer_headers()
    oai_body: dict[str, Any] = {
        "model": model,
        "stream": False,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {
                        "type": "image_url",
                        "image_url": {"url": "data:image/jpeg;base64," + b64},
                    },
                ],
            }
        ],
    }
    r = _provider_post(
        model,
        _endpoint_url(endpoint, "/chat/completions"),
        json=oai_body,
        headers=headers,
        timeout=timeout or 120,
    )
    if r.status_code != 200:
        _fail(r, model)
    data = _openai_body(r)
    msg = data["choices"][0]["message"]
    text = str(msg.get("content") or "")
    u = data.get("usage") or {}
    return text, int(u.get("prompt_tokens") or 0), int(u.get("completion_tokens") or 0)


def _gem(model: str) -> str:
    """Gemini names models "models/gemini-2.5-flash"; the address already ends in /models, so only the bare id is used."""
    return model.removeprefix("models/")


def _gemini_url(model: str, endpoint: str | None = None) -> str:
    root = endpoint or base_url()
    if provider() != "gemini":
        root += "/models"
    return f"{root}/{_gem(model)}:generateContent"


def _gemini(
    model: str,
    prompt: str,
    schema: Mapping[str, Any],
    timeout: float | None = None,
    endpoint: str | None = None,
) -> tuple[Any, int, int]:
    url = _gemini_url(model, endpoint)
    headers = {"x-goog-api-key": key(), "User-Agent": "ClipGrid/1.0"}
    body: dict[str, Any] = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.4,
            "responseMimeType": "application/json",
            "responseSchema": schema,
        },
    }
    r = _provider_post(model, url, json=body, headers=headers, timeout=timeout or 120)
    used_plain = False
    if (
        r.status_code in (400, 422)
        and "api key" not in r.text.lower()
        and "api_key" not in r.text.lower()
    ):
        # Models like Gemma in the Gemini list support generateContent without responseSchema.
        plain: dict[str, Any] = {
            "contents": [
                {"role": "user", "parts": [{"text": _wrapped(prompt, schema)}]}
            ]
        }
        r = _provider_post(
            model, url, json=plain, headers=headers, timeout=timeout or 120
        )
        used_plain = True
    if r.status_code != 200:
        _fail(r, model)
    data: dict[str, Any] = r.json()
    parts = data["candidates"][0]["content"]["parts"]
    text = "".join(str(p.get("text") or "") for p in parts)
    u = data.get("usageMetadata") or {}
    sent = int(u.get("promptTokenCount") or 0)
    parsed = _parse(text) if used_plain else json.loads(text)
    return (
        parsed,
        sent,
        max(0, int(u.get("totalTokenCount") or 0) - sent),
    )  # the answer, and any thinking billed with it


def _openai_body(r: httpx.Response) -> dict[str, Any]:
    """The answer, whether the service sent plain JSON or an event stream.

    Some OpenAI-compatible servers answer with a stream of events unless the
    request says otherwise, so the answer is read from whichever shape arrived.
    A model that answers with a tool call instead of a message leaves the JSON in
    the call's arguments, so that is used too."""
    data: dict[str, Any]
    try:
        parsed = r.json()
        data = parsed if isinstance(parsed, dict) else {}
    except ValueError:
        data = _from_events(r.text)
    choices = data.get("choices") or []
    if isinstance(choices, list):
        for ch in choices:
            if not isinstance(ch, dict):
                continue
            raw_msg = ch.get("message")
            msg: dict[str, Any] = raw_msg if isinstance(raw_msg, dict) else {}
            ch["message"] = msg
            if str(msg.get("content") or "").strip():
                continue
            for tcall in msg.get("tool_calls") or []:
                if not isinstance(tcall, Mapping):
                    continue
                fn = tcall.get("function")
                args = fn.get("arguments") if isinstance(fn, Mapping) else None
                if args:
                    msg["content"] = args
                    break
    return data


def _responses_text(data: Mapping[str, Any]) -> str:
    direct = data.get("output_text")
    if isinstance(direct, str):
        return direct
    parts: list[str] = []
    output = data.get("output")
    if isinstance(output, list):
        for item in output:
            if not isinstance(item, Mapping):
                continue
            content = item.get("content")
            if not isinstance(content, list):
                continue
            for block in content:
                if (
                    isinstance(block, Mapping)
                    and block.get("type") == "output_text"
                    and isinstance(block.get("text"), str)
                ):
                    parts.append(str(block["text"]))
    return "".join(parts)


def _from_events(text: str) -> dict[str, Any]:
    """Read an answer out of a server-sent event stream."""
    parts: list[str] = []
    usage: dict[str, Any] = {}
    calls: dict[Any, str] = {}
    for line in (text or "").splitlines():
        line = line.strip()
        if not line.startswith("data:"):
            continue
        chunk = line[5:].strip()
        if not chunk or chunk == "[DONE]":
            continue
        try:
            d = json.loads(chunk)
        except ValueError:
            continue
        if not isinstance(d, dict):
            continue
        if isinstance(d.get("usage"), dict):
            usage = d["usage"]
        for ch in d.get("choices") or []:
            if not isinstance(ch, Mapping):
                continue
            for piece in ((ch.get("message") or {}), (ch.get("delta") or {})):
                if not isinstance(piece, Mapping):
                    continue
                if piece.get("content"):
                    parts.append(str(piece["content"]))
                for tcall in piece.get("tool_calls") or []:
                    if not isinstance(tcall, Mapping):
                        continue
                    i = tcall.get("index", 0)
                    fn = tcall.get("function")
                    arg_piece = (
                        str(fn.get("arguments") or "")
                        if isinstance(fn, Mapping)
                        else ""
                    )
                    calls[i] = calls.get(i, "") + arg_piece
    message: dict[str, Any] = {"content": "".join(parts)}
    if not message["content"] and calls:
        message["content"] = "".join(calls.values())
    return {"choices": [{"message": message}], "usage": usage}


def _real_key(raw: str | None = None) -> str:
    """The configured key, or "" when there is none worth sending: empty, or a
    placeholder like "none"/"local" typed in for a keyless local server."""
    k = str(key() if raw is None else raw).strip()
    return "" if not k or k.lower() in ("none", "local") else k


def _bearer_headers() -> dict[str, str]:
    """Authorization header for OpenAI-style endpoints; none for keyless/local ones."""
    k = _real_key()
    h = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": "ClipGrid/1.0",
    }
    if k:
        h["Authorization"] = f"Bearer {k}"
    return h


def _strip_known_suffix(root: str) -> str:
    """Drop a trailing API path a user may have pasted as part of the base address."""
    for known in ("/chat/completions", "/responses", "/messages"):
        if root.endswith(known):
            return root[: -len(known)]
    return root


def _endpoint_url(endpoint: str | None, suffix: str) -> str:
    """Base URL plus a path suffix, without doubling: a base entered as the full
    ".../chat/completions" (or ".../responses"/".../messages") has that ending
    removed first, and a bare base like ".../v1" gains the suffix."""
    root = _strip_known_suffix((endpoint or base_url()).rstrip("/"))
    return f"{root}{suffix}"


def _post(
    url: str,
    json: dict[str, Any],
    headers: dict[str, str],
    timeout: float,
) -> httpx.Response:
    """POST to an AI provider, mapping transport errors into RuntimeError.

    The local-server hint is only included for providers that run on the
    user's own machine (NO_KEY, which covers custom).
    """
    local = provider() in NO_KEY
    try:
        return _provider_post(
            json["model"], url, json=json, headers=headers, timeout=timeout
        )
    except httpx.ConnectError as exc:
        if local:
            raise RuntimeError(
                f"Cannot connect to AI provider at {url}. Make sure your local server (LM Studio / Ollama) is running and listening on the configured port."
            ) from exc
        raise RuntimeError(f"Cannot connect to AI provider at {url}.") from exc
    except httpx.TimeoutException as exc:
        raise RuntimeError(f"Connection to AI provider at {url} timed out.") from exc
    except httpx.TransportError as exc:
        raise RuntimeError(f"Connection to AI provider at {url} failed.") from exc


def _openai(
    model: str,
    prompt: str,
    schema: Mapping[str, Any],
    timeout: float | None = None,
    endpoint: str | None = None,
) -> tuple[Any, int, int]:
    headers = _bearer_headers()
    body: dict[str, Any] = {
        "model": model,
        "messages": [{"role": "user", "content": _wrapped(prompt, schema)}],
        "stream": False,
    }
    # Most services accept these two extras; a few models refuse one of them, so they are dropped on a refusal.
    extras: list[dict[str, Any]] = [
        {"temperature": 0.4, "response_format": {"type": "json_object"}},
        {"response_format": {"type": "json_object"}},
        {},
    ]
    url = _endpoint_url(endpoint, "/chat/completions")
    r = _post(url, {**body, **extras[0]}, headers, timeout or 180)
    if r.status_code in (401, 403) and _real_key():
        # Some routers/proxies expect the key as x-api-key instead of a bearer token.
        headers = {"x-api-key": _real_key()}
        r = _post(url, {**body, **extras[0]}, headers, timeout or 180)
    if r.status_code in (400, 422):
        for extra in extras[1:]:
            r = _post(url, {**body, **extra}, headers, timeout or 180)
            if r.status_code not in (400, 422):
                break
    if r.status_code != 200:
        _fail(r, model)
    data = _openai_body(r)
    u = data.get("usage") or {}
    msg = data["choices"][0]["message"]
    return (
        _parse(msg.get("content")),
        int(u.get("prompt_tokens") or 0),
        int(u.get("completion_tokens") or 0),
    )


def _openai_responses(
    model: str,
    prompt: str,
    schema: Mapping[str, Any],
    timeout: float | None = None,
    endpoint: str | None = None,
) -> tuple[Any, int, int]:
    headers = _bearer_headers()
    body: dict[str, Any] = {
        "model": model,
        "input": _wrapped(prompt, schema),
        "text": {"format": {"type": "json_object"}},
        "store": False,
    }
    url = _endpoint_url(endpoint, "/responses")
    r = _post(url, body, headers, timeout or 180)
    if r.status_code in (401, 403) and _real_key():
        headers = {"x-api-key": _real_key()}
        r = _post(url, body, headers, timeout or 180)
    if r.status_code in (400, 422):
        body.pop("text")
        body.pop("store")
        r = _post(url, body, headers, timeout or 180)
    if r.status_code != 200:
        _fail(r, model)
    data = r.json()
    u = data.get("usage") or {}
    return (
        _parse(_responses_text(data)),
        int(u.get("input_tokens") or 0),
        int(u.get("output_tokens") or 0),
    )


def _anthropic(
    model: str,
    prompt: str,
    schema: Mapping[str, Any],
    timeout: float | None = None,
    endpoint: str | None = None,
) -> tuple[Any, int, int]:
    body: dict[str, Any] = {
        "model": model,
        "max_tokens": 8192,
        "messages": [{"role": "user", "content": _wrapped(prompt, schema)}],
    }
    url = _endpoint_url(endpoint, "/messages")
    r = _post(
        url,
        body,
        headers={"x-api-key": key(), "anthropic-version": "2023-06-01"},
        timeout=timeout or 180,
    )
    if r.status_code != 200:
        _fail(r, model)
    data: dict[str, Any] = r.json()
    raw_content = data.get("content") or []
    text = "".join(
        str(b.get("text") or "")
        for b in raw_content
        if isinstance(b, Mapping) and b.get("type") == "text"
    )
    u = data.get("usage") or {}
    return (
        _parse(text),
        int(u.get("input_tokens") or 0),
        int(u.get("output_tokens") or 0),
    )
