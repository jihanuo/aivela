"""Provider catalogue and model configuration for OpenCode 1.19.6.

DeepSeek is the verified provider for this runtime:

- endpoint ``https://api.deepseek.com/v1`` (OpenAI-compatible);
- model ``deepseek-flash`` with tool calling and attachment (image) input;
- credential environment variable ``DEEPSEEK_API_KEY``.

The key never enters ``opencode.json``: the configuration refers to the
environment placeholder ``{env:DEEPSEEK_API_KEY}`` and only the OpenCode
child process receives the value through its explicit environment.

The validation helpers accept arbitrary syntactically valid provider/model
identifiers (for configurations that name a provider built into OpenCode);
only providers with a verified catalogue entry can generate a complete
provider block here, so a default model can never silently fall back to an
unverified provider.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Mapping

DEFAULT_PROVIDER = "deepseek"
DEFAULT_MODEL = "deepseek-flash"
DEFAULT_MODEL_ID = f"{DEFAULT_PROVIDER}/{DEFAULT_MODEL}"
CONFIG_SCHEMA = "https://opencode.ai/config.json"

_PROVIDER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]*$")
_ENV_REF_RE = re.compile(r"^\{env:([A-Za-z_][A-Za-z0-9_]*)\}$")

_RESERVED_PROVIDER_KEYS = frozenset({"tools", "permission", "mcp", "allow", "deny"})
_RESERVED_MODEL_KEYS = frozenset({"tools", "permission", "mcp"})


@dataclass(frozen=True)
class ModelSpec:
    """One model entry in the OpenCode provider catalogue."""

    id: str
    name: str
    tool_call: bool = True
    reasoning: bool = False
    attachment: bool = False
    context: int = 128_000
    output: int = 16_384


@dataclass(frozen=True)
class ProviderSpec:
    """One OpenCode provider: transport, credential variable, models."""

    id: str
    name: str
    npm: str
    base_url: str
    credential_env: str | None
    default_model: str
    models: Mapping[str, ModelSpec]


DEEPSEEK_MODELS: Mapping[str, ModelSpec] = MappingProxyType(
    {
        "deepseek-flash": ModelSpec(
            id="deepseek-flash",
            name="DeepSeek Flash",
            tool_call=True,
            reasoning=False,
            attachment=True,
            context=128_000,
            output=16_384,
        ),
    }
)

DEEPSEEK = ProviderSpec(
    id="deepseek",
    name="DeepSeek",
    npm="@ai-sdk/openai-compatible",
    base_url="https://api.deepseek.com/v1",
    credential_env="DEEPSEEK_API_KEY",
    default_model="deepseek-flash",
    models=DEEPSEEK_MODELS,
)

PROVIDERS: Mapping[str, ProviderSpec] = MappingProxyType({DEEPSEEK.id: DEEPSEEK})

# Every environment variable that carries a model provider credential. The
# MCP child and logs must never see a non-empty value for any of these.
CREDENTIAL_ENVS: frozenset[str] = frozenset(
    spec.credential_env for spec in PROVIDERS.values() if spec.credential_env
)

CREDENTIAL_OWNERS: Mapping[str, str] = MappingProxyType(
    {spec.credential_env: spec.id for spec in PROVIDERS.values() if spec.credential_env}
)


def _ident(value: Any, what: str, pattern: re.Pattern[str]) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{what} must be a string, not {type(value).__name__}")
    candidate = value.strip()
    if not candidate or not pattern.match(candidate):
        raise ValueError(f"{what} is not a valid identifier: {value!r}")
    return candidate


def normalize_provider(provider: str | None = None) -> str:
    """A syntactically valid provider id; ``None``/empty means ``deepseek``."""
    if provider is None or provider == "":
        return DEFAULT_PROVIDER
    return _ident(provider, "provider", _PROVIDER_RE)


def normalize_model(provider: str | None, model: str | None = None) -> str:
    """A syntactically valid model id; empty means the provider's default.

    A default exists only for a catalogued provider; an arbitrary provider
    must name its model explicitly.
    """
    p = normalize_provider(provider)
    if model is None or model == "":
        spec = PROVIDERS.get(p)
        if spec is None:
            raise ValueError(f"model is required for provider {p!r}")
        return spec.default_model
    return _ident(model, "model", _MODEL_RE)


def parse_model_id(value: Any) -> tuple[str, str]:
    """Split ``provider/model`` into its two validated identifiers."""
    if not isinstance(value, str) or "/" not in value:
        raise ValueError(f"model must be 'provider/model', not {value!r}")
    provider, model = value.split("/", 1)
    p = _ident(provider, "provider", _PROVIDER_RE)
    m = _ident(model, "model", _MODEL_RE)
    return p, m


def validate_model_id(value: Any) -> str:
    """Validate a ``provider/model`` string minimally; returns it trimmed."""
    p, m = parse_model_id(value)
    return f"{p}/{m}"


def provider_model_id(provider: str | None = None, model: str | None = None) -> str:
    """The explicit ``provider/model`` id OpenCode selects."""
    p = normalize_provider(provider)
    m = normalize_model(p, model)
    return f"{p}/{m}"


def provider_spec(provider: str | None = None) -> ProviderSpec | None:
    """The catalogued provider, or None for an arbitrary valid id."""
    return PROVIDERS.get(normalize_provider(provider))


def provider_credential_env(provider: str | None = None) -> str | None:
    """The environment variable carrying the provider's key, or None.

    DeepSeek uses ``DEEPSEEK_API_KEY``. An arbitrary valid provider id with
    no catalogue entry returns None; the caller decides what that means.
    """
    spec = provider_spec(provider)
    return spec.credential_env if spec is not None else None


def _model_config(spec: ModelSpec) -> dict:
    return {
        "name": spec.name,
        "tool_call": spec.tool_call,
        "reasoning": spec.reasoning,
        "attachment": spec.attachment,
        "limit": {"context": spec.context, "output": spec.output},
    }


def opencode_provider_config(provider: str | None = None, model: str | None = None) -> dict:
    """The OpenCode ``model``/``small_model``/``provider`` configuration.

    DeepSeek (the default) uses the verified OpenAI-compatible provider
    block. The API key is the environment reference, never a literal value.
    A catalogued provider accepts any valid model id; a model missing from
    the catalogue is configured with conservative defaults (no image input
    claimed). An arbitrary provider without a verified catalogue entry is
    refused rather than guessed.
    """
    p = normalize_provider(provider)
    spec = PROVIDERS.get(p)
    if spec is None:
        raise ValueError(
            f"provider {p!r} has no verified OpenCode configuration; verified providers: {sorted(PROVIDERS)}"
        )
    m = normalize_model(p, model)
    model_id = f"{p}/{m}"
    specs: dict[str, ModelSpec] = dict(spec.models)
    if m not in specs:
        specs[m] = ModelSpec(id=m, name=m, tool_call=True, reasoning=False, attachment=False)
    options: dict[str, Any] = {"baseURL": spec.base_url}
    if spec.credential_env:
        options["apiKey"] = "{env:" + spec.credential_env + "}"
    return {
        "model": model_id,
        "small_model": model_id,
        "provider": {
            p: {
                "npm": spec.npm,
                "name": spec.name,
                "options": options,
                "models": {mid: _model_config(ms) for mid, ms in specs.items()},
            }
        },
    }


def env_reference_name(value: Any) -> str | None:
    """The variable named by an OpenCode ``{env:NAME}`` reference, else None."""
    if not isinstance(value, str):
        return None
    match = _ENV_REF_RE.match(value.strip())
    return match.group(1) if match else None


def validate_provider_entry(provider_id: Any, entry: Any) -> None:
    """Validate one ``provider.<id>`` block of an OpenCode configuration.

    Rejects attempts to smuggle permissions/tools/MCP through the provider
    block, literal API keys, non-HTTPS endpoints, and reuse of another
    provider's credential variable. A catalogued provider must match its
    verified endpoint and environment reference exactly.
    """
    pid = _ident(provider_id, "provider", _PROVIDER_RE)
    if not isinstance(entry, dict):
        raise ValueError("provider entry must be an object")
    reserved = set(entry) & _RESERVED_PROVIDER_KEYS
    if reserved:
        raise ValueError(f"provider block may not set {sorted(reserved)}")
    known = PROVIDERS.get(pid)

    npm = entry.get("npm")
    if npm is not None and (not isinstance(npm, str) or not npm.strip()):
        raise ValueError("npm must be a non-empty string")
    name = entry.get("name")
    if name is not None and (not isinstance(name, str) or not name.strip()):
        raise ValueError("name must be a non-empty string")

    options = entry.get("options")
    if known is not None:
        if not isinstance(options, dict):
            raise ValueError("options must be an object")
        if set(options) - {"baseURL", "apiKey"}:
            raise ValueError(f"unexpected provider options: {sorted(set(options) - {'baseURL', 'apiKey'})}")
        if options.get("baseURL") != known.base_url:
            raise ValueError(f"baseURL must be {known.base_url}")
        expected_key = "{env:" + known.credential_env + "}" if known.credential_env else None
        if expected_key is not None:
            if options.get("apiKey") != expected_key:
                raise ValueError(f"apiKey must be the environment reference {expected_key}")
            if npm is not None and npm != known.npm:
                raise ValueError(f"npm must be {known.npm}")
        else:
            if "apiKey" in options and env_reference_name(options["apiKey"]) is None:
                raise ValueError("apiKey must use an {env:NAME} reference, never a literal key")
    elif options is not None:
        if not isinstance(options, dict):
            raise ValueError("options must be an object")
        reserved = set(options) & _RESERVED_PROVIDER_KEYS
        if reserved:
            raise ValueError(f"provider options may not set {sorted(reserved)}")
        base_url = options.get("baseURL")
        if base_url is not None:
            if not isinstance(base_url, str) or not base_url.startswith("https://"):
                raise ValueError("baseURL must be an https:// URL")
        if "apiKey" in options:
            env_name = env_reference_name(options["apiKey"])
            if env_name is None:
                raise ValueError("apiKey must use an {env:NAME} reference, never a literal key")
            owner = CREDENTIAL_OWNERS.get(env_name)
            if owner is not None and owner != pid:
                raise ValueError(f"credential {env_name} belongs to provider {owner!r}, not {pid!r}")

    models = entry.get("models")
    if models is not None:
        if not isinstance(models, dict):
            raise ValueError("models must be an object")
        for model_id, spec in models.items():
            _ident(model_id, "model", _MODEL_RE)
            if not isinstance(spec, dict):
                raise ValueError(f"model '{model_id}' must be an object")
            reserved = set(spec) & _RESERVED_MODEL_KEYS
            if reserved:
                raise ValueError(f"model '{model_id}' may not set {sorted(reserved)}")
            for flag in ("tool_call", "reasoning", "attachment"):
                if flag in spec and not isinstance(spec[flag], bool):
                    raise ValueError(f"model '{model_id}' {flag} must be boolean")
            if "name" in spec and (not isinstance(spec["name"], str) or not spec["name"].strip()):
                raise ValueError(f"model '{model_id}' name must be a non-empty string")
            if "limit" in spec:
                limit = spec["limit"]
                if not isinstance(limit, dict):
                    raise ValueError(f"model '{model_id}' limit must be an object")
                for field in ("context", "output"):
                    value = limit.get(field)
                    if value is not None and (
                        not isinstance(value, int) or isinstance(value, bool) or value <= 0
                    ):
                        raise ValueError(f"model '{model_id}' limit.{field} must be a positive integer")


__all__ = [
    "CONFIG_SCHEMA",
    "CREDENTIAL_ENVS",
    "CREDENTIAL_OWNERS",
    "DEFAULT_MODEL",
    "DEFAULT_MODEL_ID",
    "DEFAULT_PROVIDER",
    "DEEPSEEK",
    "DEEPSEEK_MODELS",
    "ModelSpec",
    "PROVIDERS",
    "ProviderSpec",
    "env_reference_name",
    "normalize_model",
    "normalize_provider",
    "opencode_provider_config",
    "parse_model_id",
    "provider_credential_env",
    "provider_model_id",
    "provider_spec",
    "validate_model_id",
    "validate_provider_entry",
]
