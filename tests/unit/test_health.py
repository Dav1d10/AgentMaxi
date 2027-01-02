import subprocess
import sys

from maxi.api.app import health


def test_health_returns_ok() -> None:
    assert health() == {"status": "ok"}


def test_http_handler_does_not_load_the_aws_sdk() -> None:
    code = "import maxi.handlers.http, sys; sys.exit('botocore' in sys.modules)"
    environment = {"PYTHONPATH": ":".join(sys.path)}

    result = subprocess.run([sys.executable, "-c", code], env=environment)  # noqa: S603

    assert result.returncode == 0
