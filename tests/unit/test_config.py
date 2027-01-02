import pytest

from maxi.config import Environment, LogLevel, NotionSettings, Settings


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


def test_notion_settings_read_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MAXI_NOTION_TOKEN", "synthetic-token")
    monkeypatch.setenv("MAXI_NOTION_DATA_SOURCE_ID", "00000000000040008000000000000001")

    settings = NotionSettings.from_environment()

    assert settings.token == "synthetic-token"  # noqa: S105
    assert settings.data_source_id == "00000000-0000-4000-8000-000000000001"
    assert "synthetic-token" not in repr(settings)


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("MAXI_NOTION_TOKEN", None),
        ("MAXI_NOTION_TOKEN", "private token"),
        ("MAXI_NOTION_TOKEN", "private\n"),
        ("MAXI_NOTION_DATA_SOURCE_ID", None),
        ("MAXI_NOTION_DATA_SOURCE_ID", "private/../users"),
    ],
)
def test_invalid_notion_settings_have_safe_errors(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str | None
) -> None:
    monkeypatch.setenv("MAXI_NOTION_TOKEN", "synthetic-token")
    monkeypatch.setenv(
        "MAXI_NOTION_DATA_SOURCE_ID", "00000000-0000-4000-8000-000000000001"
    )
    if value is None:
        monkeypatch.delenv(name)
    else:
        monkeypatch.setenv(name, value)

    with pytest.raises(ValueError, match=name) as raised:
        NotionSettings.from_environment()

    assert "private" not in str(raised.value)
