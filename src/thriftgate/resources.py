"""Files that ship with the package: the settings example, compose.yaml and the replay tasks."""

from pathlib import Path

_PACKAGE = Path(__file__).parent


def data_path(name: str) -> Path:
    """Find a data file, both in an installed package and in a copy of the source code.

    An installed package has the file in thriftgate/data/. In the source code it is in the
    project folder, so that there is only one copy of each file.
    """
    installed = _PACKAGE / "data" / name
    return installed if installed.exists() else _PACKAGE.parent.parent / name
