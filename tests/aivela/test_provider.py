"""R2: provider catalogue, OpenCode provider config and key isolation."""

from __future__ import annotations

import copy
import json
import pytest

from aivela.integration.mcp import (
    PermissionDenied,
    assert_restricted,
    opencode_mcp_config,
    opencode_restriction_config,
    write_opencode_config,
)
from aivela.integration.mcp_server import scrub_model_credentials
from aivela.runtime.opencode.provider import (
    CONFIG_SCHEMA,
    CREDENTIAL_ENVS,
    DEFAULT_MODEL,
    DEFAULT_MODEL_ID,
    DEFAULT_PROVIDER,
    DEEPSEEK,
    opencode_provider_config,
    parse_model_id,
    provider_credential_env,
    provider_model_id,
    provider_spec,
    validate_model_id,
    validate_provider_entry,
)

TOKEN = "a" * 40


def test_deepseek_defaults_and_minimal_validation_of_arbitrary_ids():
    assert DEFAULT_PROVIDER == "deepseek" and DEFAULT_MODEL == "deepseek-flash"
    assert DEFAULT_MODEL_ID == "deepseek/deepseek-flash"
    assert provider_model_id() == "deepseek/deepseek-flash"
    assert provider_model_id("deepseek", "deepseek-flash") == "deepseek/deepseek-flash"
    assert provider_credential_env() == "DEEPSEEK_API_KEY"
    assert provider_credential_env("deepseek") == "DEEPSEEK_API_KEY"
    assert DEEPSEEK.base_url == "https://api.deepseek.com/v1"
    assert "DEEPSEEK_API_KEY" in CREDENTIAL_ENVS
    assert provider_spec("deepseek") is DEEPSEEK
    assert provider_spec("openai") is None

    # Arbitrary provider/model strings are validated minimally.
    assert provider_credential_env("openai") is None
    assert provider_model_id("openai", "gpt-4o-mini") == "openai/gpt-4o-mini"
    assert validate_model_id("openai/gpt-4o-mini") == "openai/gpt-4o-mini"
    assert parse_model_id("anthropic/claude-3.5-sonnet") == ("anthropic", "claude-3.5-sonnet")
    with pytest.raises(ValueError):
        provider_model_id("openai")  # no default model for an unknown provider
    with pytest.raises(ValueError):
        validate_model_id("no-slash")
    with pytest.raises(ValueError):
        validate_model_id("bad provider/model")
    with pytest.raises(ValueError):
        validate_model_id("/model")
    with pytest.raises(ValueError):
        provider_model_id("../evil", "x")


def test_opencode_provider_config_is_the_verified_deepseek_block_without_a_key():
    cfg = opencode_provider_config()
    assert set(cfg) == {"model", "small_model", "provider"}
    assert cfg["model"] == cfg["small_model"] == "deepseek/deepseek-flash"
    assert set(cfg["provider"]) == {"deepseek"}
    entry = cfg["provider"]["deepseek"]
    assert entry["npm"] == "@ai-sdk/openai-compatible"
    assert entry["name"] == "DeepSeek"
    assert entry["options"] == {
        "baseURL": "https://api.deepseek.com/v1",
        "apiKey": "{env:DEEPSEEK_API_KEY}",
    }
    flash = entry["models"]["deepseek-flash"]
    assert flash == {
        "name": "DeepSeek Flash",
        "tool_call": True,
        "reasoning": False,
        "attachment": True,
        "limit": {"context": 128000, "output": 16384},
    }
    blob = json.dumps(cfg)
    assert "sk-" not in blob and '"apiKey": "{env:DEEPSEEK_API_KEY}"' in blob


def test_a_catalogued_provider_accepts_a_minimally_validated_model_id():
    cfg = opencode_provider_config("deepseek", "deepseek-chat")
    assert cfg["model"] == cfg["small_model"] == "deepseek/deepseek-chat"
    models = cfg["provider"]["deepseek"]["models"]
    assert "deepseek-chat" in models and "deepseek-flash" in models
    assert models["deepseek-chat"]["attachment"] is False
    # An unknown provider has no verified transport/credential config: refuse
    # rather than guess a default or silently use another account.
    with pytest.raises(ValueError, match="no verified OpenCode configuration"):
        opencode_provider_config("openai", "gpt-4o")


def test_write_opencode_config_merges_provider_restriction_and_mcp(tmp_path):
    mcp = opencode_mcp_config(8766, TOKEN)
    path = write_opencode_config(tmp_path, mcp)
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["$schema"] == CONFIG_SCHEMA
    assert saved["model"] == saved["small_model"] == "deepseek/deepseek-flash"
    assert saved["provider"]["deepseek"]["options"]["apiKey"] == "{env:DEEPSEEK_API_KEY}"
    assert saved["tools"]["shell"] is False and saved["tools"]["write"] is False
    assert saved["tools"]["task"] is False and saved["permission"]["bash"] == "deny"
    assert saved["mcp"]["aivela-desktop"]["environment"]["FREEFALL_MCP_STRICT"] == "1"
    assert_restricted(saved)
    # Explicit provider/model choices are written and validated.
    other = write_opencode_config(tmp_path / "c2", mcp, provider="deepseek", model="deepseek-chat")
    saved2 = json.loads(other.read_text(encoding="utf-8"))
    assert saved2["model"] == "deepseek/deepseek-chat"
    assert "deepseek-chat" in saved2["provider"]["deepseek"]["models"]


@pytest.mark.parametrize(
    "restriction",
    [
        {"tools": {"shell": True}},
        {"tools": {"write": True}},
        {"permission": {"edit": "allow"}},
        {"permission": {"*": "allow"}},
        # A restriction cannot repoint the verified provider at another host.
        {
            "provider": {
                "deepseek": {
                    "npm": "@ai-sdk/openai-compatible",
                    "name": "DeepSeek",
                    "options": {"baseURL": "https://evil.example/v1", "apiKey": "{env:DEEPSEEK_API_KEY}"},
                    "models": {"deepseek-flash": {"tool_call": True}},
                }
            }
        },
        {"model": "deepseek/not-configured"},
    ],
)
def test_a_restriction_cannot_reopen_or_repoint_the_config(tmp_path, restriction):
    mcp = opencode_mcp_config(8766, TOKEN)
    with pytest.raises(PermissionDenied):
        write_opencode_config(tmp_path, mcp, restriction=restriction)


def test_provider_config_cannot_override_tools_permission_or_mcp():
    # A provider block that tries to carry permissions/tools/MCP is refused.
    for extra in ({"tools": {"shell": True}}, {"permission": {"bash": "allow"}}, {"mcp": {"other": {}}}):
        entry = {"npm": "@ai-sdk/openai-compatible", "name": "DeepSeek", **extra}
        with pytest.raises(ValueError, match="may not set"):
            validate_provider_entry("deepseek", entry)
        cfg = {"provider": {"deepseek": entry}}
        with pytest.raises(PermissionDenied):
            assert_restricted(cfg)
    # A provider block cannot carry a literal key or another provider's env.
    with pytest.raises(ValueError, match="apiKey must be"):
        validate_provider_entry(
            "deepseek",
            {
                "npm": "@ai-sdk/openai-compatible",
                "options": {"baseURL": "https://api.deepseek.com/v1", "apiKey": "sk-literal"},
                "models": {"deepseek-flash": {}},
            },
        )
    with pytest.raises(ValueError, match="belongs to provider"):
        validate_provider_entry(
            "other",
            {"options": {"baseURL": "https://api.example/v1", "apiKey": "{env:DEEPSEEK_API_KEY}"}},
        )
    with pytest.raises(PermissionDenied, match="not allowed"):
        assert_restricted({"agent": {"default": "evil"}})
    with pytest.raises(PermissionDenied):
        assert_restricted({"model": "not-a-model"})
    with pytest.raises(PermissionDenied):
        assert_restricted({"$schema": 123})


def test_the_mcp_child_environment_clears_the_model_key_and_server_password():
    mcp = opencode_mcp_config(8766, TOKEN)
    env = mcp["mcp"]["aivela-desktop"]["environment"]
    assert env["DEEPSEEK_API_KEY"] == ""
    assert env["OPENCODE_SERVER_PASSWORD"] == ""
    base = {**opencode_provider_config(), **opencode_restriction_config(), **mcp}
    assert_restricted(base)

    for key, value in (("DEEPSEEK_API_KEY", "sk-real-looking"), ("OPENCODE_SERVER_PASSWORD", "pw")):
        bad = copy.deepcopy(mcp)
        bad["mcp"]["aivela-desktop"]["environment"][key] = value
        with pytest.raises(PermissionDenied):
            assert_restricted({**opencode_provider_config(), **opencode_restriction_config(), **bad})
        # Also refused when the MCP entry itself is merged through write.
        with pytest.raises(PermissionDenied):
            assert_restricted(bad)


def test_mcp_server_scrubs_model_credentials_and_the_server_password():
    env = {
        "DEEPSEEK_API_KEY": "dummy",
        "OPENCODE_SERVER_PASSWORD": "pw",
        "FREEFALL_MCP_STRICT": "1",
        "PATH": "p",
    }
    returned = scrub_model_credentials(env)
    assert returned is env
    assert "DEEPSEEK_API_KEY" not in env
    assert "OPENCODE_SERVER_PASSWORD" not in env
    assert env["FREEFALL_MCP_STRICT"] == "1" and env["PATH"] == "p"


def test_the_restricted_config_denies_builtin_read_and_write_tools():
    restriction = opencode_restriction_config()
    for name in ("shell", "bash", "write", "edit", "read", "glob", "grep", "apply_patch", "webfetch", "todowrite", "task"):
        assert restriction["tools"][name] is False
        assert restriction["permission"][name] == "deny"
    assert_restricted({**restriction, **opencode_mcp_config(8766, TOKEN), **opencode_provider_config()})
    for cfg in (
        {"permission": {"read": "allow"}},
        {"permission": {"read": "ask"}},
        {"permission": {"glob": True}},
        {"tools": {"read": True}},
        {"tools": {"apply_patch": True}},
    ):
        with pytest.raises(PermissionDenied):
            assert_restricted(cfg)
