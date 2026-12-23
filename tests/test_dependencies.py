"""Test the pins of the test dependencies."""

from pathlib import Path
import re


def test_home_assistant_pins_match() -> None:
    """The test package supports only the Home Assistant release it is named after."""
    requirements = (Path(__file__).parents[1] / "requirements_test.txt").read_text()
    pins = dict(re.findall(r"^([\w-]+)==(\S+)", requirements, re.MULTILINE))

    assert pins["pytest-homeassistant"] == pins["homeassistant"]
