from configparser import ParsingError
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from build import manifest_version


class ManifestBuildTests(unittest.TestCase):
    def test_rejects_documentation_accidentally_appended_to_manifest(self):
        source = Path(__file__).resolve().parents[1] / "addon" / "manifest.ini"
        with TemporaryDirectory() as folder:
            manifest = Path(folder) / "manifest.ini"
            manifest.write_text(
                source.read_text(encoding="utf-8") + "\nLocal vision protocol reference: https://example.org\n",
                encoding="utf-8",
            )
            with self.assertRaises(ParsingError):
                manifest_version(manifest)


if __name__ == "__main__":
    unittest.main()
