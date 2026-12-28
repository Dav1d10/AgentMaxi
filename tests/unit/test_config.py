import pytest

from maxi.config import Environment, LogLevel, Settings


def test_config_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MAXI_ENVIRONMENT", raising=False)
    monkeypatch.delenv("MAXI_LOG_LEVEL", raising=False)

    settings = Settings.from_environment()

    assert settings.environment is Environment.LOCAL
    assert settings.log_level is LogLevel.INFO


def test_config_reads_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MAXI_ENVIRONMENT", "production")
    monkeypatch.setenv("MAXI_LOG_LEVEL", "WARNING")

    settings = Settings.from_environment()

    assert settings.environment is Environment.PRODUCTION
    assert settings.log_level is LogLevel.WARNING


@pytest.mark.parametrize(
    ("name", "value", "choices"),
    [
        (
            "MAXI_ENVIRONMENT",
            "synthetic-invalid-value",
            "local, development, production",
        ),
        ("MAXI_LOG_LEVEL", "info", "DEBUG, INFO, WARNING, ERROR, CRITICAL"),
        ("MAXI_LOG_LEVEL", "", "DEBUG, INFO, WARNING, ERROR, CRITICAL"),
    ],
)
def test_invalid_config_has_safe_error(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str, choices: str
) -> None:
    monkeypatch.delenv("MAXI_ENVIRONMENT", raising=False)
    monkeypatch.delenv("MAXI_LOG_LEVEL", raising=False)
    monkeypatch.setenv(name, value)

    with pytest.raises(ValueError) as raised:
        Settings.from_environment()

    assert str(raised.value) == f"{name} must be one of {choices}"
