"""Public.com as the third curated broker: one stdio route, pinned, real money only, read-only opt-in."""
from __future__ import annotations

import copy
import json
from importlib import resources

import pytest

from fakes import FakePlatform
from trading_agent.catalog import CatalogError
from trading_agent.catalog.merge import merge_overlay
from trading_agent.catalog.schema import validate_entry
from trading_agent.detect.env import detect_env, load_credential_specs, load_info_names
from trading_agent.profile.writer import build_mcp_entry
from trading_agent.wizard.catalog import installable_routes, route_names, route_problem

DATA = resources.files("trading_agent").joinpath("data")
COMMAND = "uvx publicdotcom-mcp-server==0.11.0"


def _overlay():
    return json.loads(DATA.joinpath("overlay.json").read_text(encoding="utf-8"))


def _entry():
    doc = json.loads(DATA.joinpath("catalog.json").read_text(encoding="utf-8"))
    return next(e for e in doc["entries"] if e["slug"] == "public")


def _route():
    (route,) = _entry()["routes"]
    return route


def test_public_is_curated_and_the_snapshot_matches_the_overlay():
    assert set(_overlay()) == {"alpaca", "tradier", "public"}
    entry = _entry()
    validate_entry(entry)
    generated = {k: v for k, v in entry.items()
                 if k not in ("routes", "wizard", "region_codes", "region_notes", "overlay_reviewed_on", "sync")}
    assert merge_overlay([generated], {"public": _overlay()["public"]})[0] == entry
    assert entry["wizard"]["selectable"] is True and "banner" not in entry["wizard"]


def test_one_stdio_route_with_the_pinned_command():
    entry = _entry()
    assert [r["route_id"] for r in entry["routes"]] == ["local"]
    route = _route()
    assert route["kind"] == "local-command" and route["install"]["method"] == "uvx"
    assert route["install"]["command_text"] == COMMAND
    assert route_problem(route) is None and installable_routes(entry) == [route]


def test_the_written_mcp_entry_is_stdio_and_never_sets_mcp_transport():
    route = _route()
    for supplied in (frozenset(), frozenset({"PUBLIC_COM_ACCOUNT_ID", "PUBLIC_COM_READ_ONLY"})):
        entry = build_mcp_entry(route, supplied)
        assert entry["command"] == "uvx" and entry["args"] == ["publicdotcom-mcp-server==0.11.0"]
        assert "url" not in entry
        env = entry.get("env") or {}
        assert env["PUBLIC_COM_SECRET"] == "${PUBLIC_COM_SECRET}"
        for forbidden in ("MCP_TRANSPORT", "HOST", "PORT"):
            assert forbidden not in env
        assert all(v == "${" + k + "}" for k, v in env.items())     # references only, never a value
    assert "PUBLIC_COM_READ_ONLY" not in (build_mcp_entry(route, frozenset()).get("env") or {})
    assert build_mcp_entry(route, frozenset({"PUBLIC_COM_READ_ONLY"}))["env"]["PUBLIC_COM_READ_ONLY"] \
        == "${PUBLIC_COM_READ_ONLY}"


def test_credential_names_and_read_only_is_opt_in():
    by_name = {v["name"]: v for v in _route()["auth"]["env_vars"]}
    assert list(by_name) == ["PUBLIC_COM_SECRET", "PUBLIC_COM_ACCOUNT_ID", "PUBLIC_COM_READ_ONLY"]
    assert by_name["PUBLIC_COM_SECRET"] == {"name": "PUBLIC_COM_SECRET", "role": "secret", "required": True,
                                            "secret": True}
    assert by_name["PUBLIC_COM_ACCOUNT_ID"]["required"] is False and by_name["PUBLIC_COM_ACCOUNT_ID"]["secret"] is False
    ro = by_name["PUBLIC_COM_READ_ONLY"]
    assert ro["role"] == "mode-switch" and ro["required"] is False and ro["secret"] is False
    assert _route()["read_only"]["available"] is True and "PUBLIC_COM_READ_ONLY=true" in _route()["read_only"]["how"]
    assert "PUBLIC_COM_READ_ONLY" in load_info_names()
    specs = {s.name: s for s in route_names(_route())}
    assert specs["PUBLIC_COM_SECRET"].secret and not specs["PUBLIC_COM_READ_ONLY"].secret


def test_real_money_warning_is_explicit():
    route = _route()
    assert route["paper"]["supported"] == "no" and route["paper"]["default"] == "live"
    assert "real money" in route["paper"]["how_to_enable"]
    advice = route["auth"]["key_scope_advice"]
    assert advice.startswith("Real money:") and "no paper trading" in advice and "PUBLIC_COM_READ_ONLY" in advice
    assert "Live money only" in _entry()["wizard"]["summary_line"]
    assert "dedicated-account-advised" in route["risk_flags"]


def test_cli_alias_names_are_detected_but_never_copied(tmp_path):
    specs = load_credential_specs()
    alias = next(s for s in specs if "PUBLIC_PERSONAL_SECRET" in s.names)
    assert set(alias.names) == {"PUBLIC_PERSONAL_SECRET", "PUBLIC_ACCOUNT_ID"}
    assert alias.reusable == "reference-only" and alias.kind == "broker-key"
    p = FakePlatform(tmp_path, environ={"PUBLIC_PERSONAL_SECRET": "sk-LEAK-public", "PUBLIC_ACCOUNT_ID": "5LEAK"})
    found = {f.id: f for f in detect_env(p, [alias])}
    for name in alias.names:
        f = found[f"env:{name}"]
        assert f.state == "present" and f.reusable == "reference-only"
    assert "LEAK" not in repr(found)


@pytest.mark.parametrize("mutate,where", [
    (lambda r: r["auth"]["env_vars"][0].update(role="api-secret"), "role"),
    (lambda r: r["paper"].update(default="paper-only"), "default"),
    (lambda r: r.update(risk_flags=["real-money"]), "risk_flags"),
    (lambda r: r["install"].update(method="curl"), "method"),
    (lambda r: r["auth"]["env_vars"][1].update(name="public_account"), "name"),
    (lambda r: r["submit"].update(extra=True), "submit"),
])
def test_the_schema_rejects_a_broken_public_route(mutate, where):
    entry = copy.deepcopy(_entry())
    mutate(entry["routes"][0])
    with pytest.raises(CatalogError) as e:
        validate_entry(entry)
    assert e.value.args[0].startswith("public: routes.0")
