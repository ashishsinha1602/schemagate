"""`pip install "schemagate[select]"` must bring the add-on to every machine it has a wheel for, and to no other.

The [select] extra's marker once left macOS out (the add-on was silently missing there) and named Linux ARM before
any wheel existed for it (the install failed there). This pins the marker to the machines the wheels cover."""
from pathlib import Path

import pytest

tomllib = pytest.importorskip("tomllib", reason="tomllib is 3.11+")
packaging = pytest.importorskip("packaging")
from packaging.requirements import Requirement  # noqa: E402

PYPROJECT = Path(__file__).resolve().parents[1] / "pyproject.toml"

WINDOWS_X64 = {"sys_platform": "win32", "platform_system": "Windows", "platform_machine": "AMD64", "os_name": "nt"}
WINDOWS_ARM = {"sys_platform": "win32", "platform_system": "Windows", "platform_machine": "ARM64", "os_name": "nt"}
LINUX_X64 = {"sys_platform": "linux", "platform_system": "Linux", "platform_machine": "x86_64", "os_name": "posix"}
LINUX_ARM = {"sys_platform": "linux", "platform_system": "Linux", "platform_machine": "aarch64", "os_name": "posix"}
MAC_ARM = {"sys_platform": "darwin", "platform_system": "Darwin", "platform_machine": "arm64", "os_name": "posix"}
MAC_INTEL = {"sys_platform": "darwin", "platform_system": "Darwin", "platform_machine": "x86_64", "os_name": "posix"}
SUPPORTED_PY = ["3.10", "3.11", "3.12", "3.13", "3.14", "3.15"]


def _rule():
    (req,) = tomllib.loads(PYPROJECT.read_text("utf-8"))["project"]["optional-dependencies"]["select"]
    return Requirement(req)


def _asks(machine, py):
    env = {**machine, "python_version": py, "python_full_version": py + ".0", "implementation_name": "cpython",
           "platform_python_implementation": "CPython", "platform_release": "", "platform_version": "", "extra": "select"}
    return _rule().marker.evaluate(env)


def test_a_plain_install_brings_the_same_add_on():
    deps = tomllib.loads(PYPROJECT.read_text("utf-8"))["project"]["dependencies"]
    assert str(_rule()) in [str(Requirement(d)) for d in deps]


def test_the_extra_names_only_the_add_on():
    assert _rule().name == "schemagate-select"


@pytest.mark.parametrize("py", SUPPORTED_PY)
@pytest.mark.parametrize("machine", [WINDOWS_X64, LINUX_X64, LINUX_ARM, MAC_ARM, MAC_INTEL],
                         ids=["windows-x64", "linux-x64", "linux-arm", "mac-arm", "mac-intel"])
def test_every_machine_with_a_wheel_gets_the_add_on(machine, py):
    assert _asks(machine, py)


@pytest.mark.parametrize("py", SUPPORTED_PY[1:])
def test_windows_arm_gets_it_from_311(py):
    assert _asks(WINDOWS_ARM, py)


def test_no_add_on_where_no_wheel_exists():
    assert not _asks(WINDOWS_ARM, "3.10")                     # python.org has no Windows ARM64 3.10
    assert not _asks(LINUX_X64, "3.16")                       # not built yet: the extra installs core only
    assert not _asks({"sys_platform": "freebsd14", "platform_system": "FreeBSD", "platform_machine": "amd64",
                      "os_name": "posix"}, "3.12")


def test_the_add_on_version_has_the_privacy_fixes():
    assert str(_rule().specifier) == ">=0.5.4"
