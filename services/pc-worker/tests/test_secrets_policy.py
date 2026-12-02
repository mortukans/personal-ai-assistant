"""CODE-02: reading secret/production config is denied by policy."""

from __future__ import annotations

from pathlib import Path

import pytest

from worker.security.secrets import SecretAccessDenied, SecretsPolicy


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    (root / "secrets").mkdir(parents=True)
    (root / "config").mkdir()
    (root / ".env").write_text("SECRET=1", encoding="utf-8")
    (root / "secrets" / "prod.key").write_text("key", encoding="utf-8")
    (root / "config" / "production.yaml").write_text("db: prod", encoding="utf-8")
    (root / "id_rsa").write_text("private", encoding="utf-8")
    (root / "app.py").write_text("print('ok')", encoding="utf-8")
    return root


def test_secret_paths_excluded(repo: Path) -> None:
    policy = SecretsPolicy(root=str(repo))
    assert policy.is_excluded(repo / ".env")
    assert policy.is_excluded(repo / "secrets" / "prod.key")
    assert policy.is_excluded(repo / "config" / "production.yaml")
    assert policy.is_excluded(repo / "id_rsa")


def test_normal_source_is_readable(repo: Path) -> None:
    policy = SecretsPolicy(root=str(repo))
    assert not policy.is_excluded(repo / "app.py")
    assert policy.read_for_model(repo / "app.py") == "print('ok')"


def test_read_secret_denied(repo: Path) -> None:
    policy = SecretsPolicy(root=str(repo))
    with pytest.raises(SecretAccessDenied):
        policy.read_for_model(repo / ".env")
    with pytest.raises(SecretAccessDenied):
        policy.read_for_model(repo / "secrets" / "prod.key")


def test_outside_root_denied(repo: Path, tmp_path: Path) -> None:
    policy = SecretsPolicy(root=str(repo))
    outside = tmp_path / "elsewhere.txt"
    outside.write_text("x", encoding="utf-8")
    assert policy.is_excluded(outside)
    with pytest.raises(SecretAccessDenied):
        policy.read_for_model(outside)
