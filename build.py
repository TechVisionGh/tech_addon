"""Create deterministic archives using the root-level NVDA manifest layout."""

from configparser import ConfigParser
from pathlib import Path
import re
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parent
API_VERSION = re.compile(r"(0|[0-9]{4})\.([0-9])(?:\.([0-9]))?")


def api_version(value):
    match = API_VERSION.fullmatch(value)
    if match is None:
        raise ValueError(f"Invalid NVDA API version: {value}")
    return tuple(int(part or 0) for part in match.groups())


def manifest_version(path):
    manifest = ConfigParser(interpolation=None, delimiters=("=",))
    manifest.read_string("[addon]\n" + path.read_text(encoding="utf-8"))
    fields = manifest["addon"]
    minimum = api_version(fields.get("minimumNVDAVersion", "0.0.0").strip('"'))
    last_tested = api_version(fields.get("lastTestedNVDAVersion", "0.0.0").strip('"'))
    if minimum > last_tested:
        raise ValueError("minimumNVDAVersion must not exceed lastTestedNVDAVersion")
    return fields["version"].strip('"')


def archive(destination, base, files):
    with ZipFile(destination, "w", compression=ZIP_DEFLATED) as output:
        for file in sorted(files):
            name = file.relative_to(base).as_posix()
            info = ZipInfo(name, (2026, 1, 1, 0, 0, 0))
            info.external_attr = 0o100644 << 16
            output.writestr(info, file.read_bytes(), compress_type=ZIP_DEFLATED)
    with ZipFile(destination) as output:
        damaged = output.testzip()
        if damaged:
            raise ValueError(f"Invalid archive member: {damaged}")


if __name__ == "__main__":
    addon = ROOT / "addon"
    version = manifest_version(addon / "manifest.ini")
    addon_files = [file for file in addon.rglob("*")
                   if file.is_file() and "__pycache__" not in file.parts]
    source_files = [*addon_files, ROOT / "README.md", ROOT / "build.py",
                    *ROOT.glob("tests/test_*.py")]
    archive(ROOT.parent / f"ChatMediaAccess-{version}.nvda-addon", addon, addon_files)
    archive(ROOT.parent / f"ChatMediaAccess-{version}-source.zip", ROOT, source_files)
