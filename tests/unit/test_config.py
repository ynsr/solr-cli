"""Unit tests for profile storage and resolution."""

import json

import pytest

from solr_cli import config as cfg
from solr_cli.config import Profile, ProfileError


def test_save_and_load_roundtrip(make_profile):
    make_profile("p1", auth_cookie="abc123", default_collection="orders")
    p = cfg.load_profile("p1")
    assert p.url == "https://solr.test"
    assert p.auth_cookie == "abc123"
    assert p.cookie_name == "authelia_session"
    assert p.default_collection == "orders"


def test_profile_file_mode_is_0600(make_profile, isolated_config):
    make_profile("p1", auth_cookie="secret")
    path = isolated_config / "profiles" / "p1.json"
    mode = path.stat().st_mode & 0o777
    assert mode == 0o600


def test_url_validation():
    with pytest.raises(ProfileError):
        Profile(name="x", url="solr.example.com")  # missing scheme


def test_invalid_profile_name_rejected():
    with pytest.raises(ProfileError):
        cfg.load_profile("../evil")
    with pytest.raises(ProfileError):
        cfg.load_profile("a/b")


def test_load_missing_profile_lists_available(make_profile):
    make_profile("alpha")
    with pytest.raises(ProfileError) as exc:
        cfg.load_profile("nope")
    assert "alpha" in str(exc.value)


def test_list_profiles_sorted(make_profile):
    make_profile("zeta")
    make_profile("alpha")
    names = [p.name for p in cfg.list_profiles()]
    assert names == ["alpha", "zeta"]


def test_delete_profile(make_profile):
    make_profile("gone")
    cfg.delete_profile("gone")
    with pytest.raises(ProfileError):
        cfg.load_profile("gone")


def test_default_profile_roundtrip(make_profile):
    make_profile("p1")
    assert cfg.get_default_profile_name() is None
    cfg.set_default_profile_name("p1")
    assert cfg.get_default_profile_name() == "p1"
    # default must reference an existing profile
    with pytest.raises(ProfileError):
        cfg.set_default_profile_name("ghost")


def test_resolve_explicit_flag_wins(make_profile, monkeypatch):
    make_profile("a", url="https://a.test")
    make_profile("b", url="https://b.test")
    monkeypatch.setenv("SOLR_PROFILE", "a")
    p = cfg.resolve_profile("b")
    assert p.name == "b"


def test_resolve_env_profile(monkeypatch):
    monkeypatch.setenv("SOLR_URL", "https://env.test/")
    monkeypatch.setenv("SOLR_AUTH_COOKIE", "tok")
    p = cfg.resolve_profile()
    assert p.name == "env"
    assert p.url == "https://env.test"  # trailing slash stripped
    assert p.auth_cookie == "tok"


def test_resolve_env_profile_name(monkeypatch, make_profile):
    make_profile("named", url="https://named.test")
    monkeypatch.setenv("SOLR_PROFILE", "named")
    assert cfg.resolve_profile().name == "named"


def test_resolve_default_profile(make_profile):
    make_profile("def1", url="https://def.test")
    cfg.set_default_profile_name("def1")
    assert cfg.resolve_profile().name == "def1"


def test_resolve_nothing_raises():
    with pytest.raises(ProfileError):
        cfg.resolve_profile()


def test_redacted_profile(make_profile):
    make_profile("sec", auth_cookie="topsecret", username="u", password="pw")
    d = cfg.load_profile("sec").redacted()
    assert d["auth_cookie"] == "***set***"
    assert d["password"] == "***set***"
    assert "topsecret" not in json.dumps(d)
