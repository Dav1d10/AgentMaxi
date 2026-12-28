import logging
from dataclasses import dataclass
from enum import IntEnum, StrEnum
from os import environ
from typing import Self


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
