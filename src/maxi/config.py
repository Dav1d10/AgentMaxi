import logging
from dataclasses import dataclass, field
from enum import IntEnum, StrEnum
from os import environ
from typing import Self
from uuid import UUID


class Environment(StrEnum):
    LOCAL = "local"
    DEVELOPMENT = "development"
    PRODUCTION = "production"


class LogLevel(IntEnum):
    DEBUG = logging.DEBUG
    INFO = logging.INFO
    WARNING = logging.WARNING
    ERROR = logging.ERROR
    CRITICAL = logging.CRITICAL


@dataclass(frozen=True)
class Settings:
    environment: Environment
    log_level: LogLevel

    @classmethod
    def from_environment(cls) -> Self:
        try:
            environment = Environment(
                environ.get("MAXI_ENVIRONMENT", Environment.LOCAL)
            )
        except ValueError:
            choices = ", ".join(Environment)
            raise ValueError(f"MAXI_ENVIRONMENT must be one of {choices}") from None

        try:
            log_level = LogLevel[environ.get("MAXI_LOG_LEVEL", LogLevel.INFO.name)]
        except KeyError:
            choices = ", ".join(LogLevel.__members__)
            raise ValueError(f"MAXI_LOG_LEVEL must be one of {choices}") from None

        return cls(environment=environment, log_level=log_level)


@dataclass(frozen=True)
class NotionSettings:
    """Separate from Settings, so the service can start without Notion access."""

    token: str = field(repr=False)
    data_source_id: str

    @classmethod
    def from_environment(cls) -> Self:
        token = environ.get("MAXI_NOTION_TOKEN", "")
        if not token or not token.isascii() or any(map(str.isspace, token)):
            raise ValueError("MAXI_NOTION_TOKEN must be a Notion integration token")

        try:
            data_source_id = str(UUID(environ.get("MAXI_NOTION_DATA_SOURCE_ID", "")))
        except ValueError:
            raise ValueError("MAXI_NOTION_DATA_SOURCE_ID must be a UUID") from None

        return cls(token=token, data_source_id=data_source_id)
