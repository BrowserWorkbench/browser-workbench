import hashlib
import importlib.util
import io
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location(
    "image_sources", Path(__file__).resolve().parents[1] / "scripts/collect_image_sources.py"
)
sources = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sources)


class SourceDeliveryTests(unittest.TestCase):
    def test_bad_download_never_replaces_a_source_archive(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            original = root / "example.tar.xz"
            original.write_bytes(b"previous")
            item = {
                "name": original.name,
                "sha256": hashlib.sha256(b"wanted").hexdigest(),
                "bytes": 6,
                "urls": ["https://example.invalid/source"],
            }
            with (
                patch.object(sources, "request", side_effect=lambda _: io.BytesIO(b"wrong!")),
                patch.object(sources.time, "sleep"),
            ):
                with self.assertRaisesRegex(ValueError, "Checksum mismatch"):
                    sources.download(item, root)
            self.assertEqual(original.read_bytes(), b"previous")
            self.assertFalse((root / "example.tar.xz.partial").exists())

    def test_snapshot_uses_dsc_names_when_one_hash_has_multiple_names(self):
        content = b"source"
        checksum = hashlib.sha256(content).hexdigest()
        dsc = f"Source: example\nVersion: 1:2\nChecksums-Sha256:\n {checksum} 6 example_2.orig.tar.xz\n"
        responses = [
            {"result": [{"hash": "dsc-hash"}, {"hash": "source-hash"}]},
            {"result": [{"name": "example_2.dsc", "size": len(dsc)}]},
            {
                "result": [
                    {"name": "example_1.orig.tar.xz", "size": 6},
                    {"name": "example_2.orig.tar.xz", "size": 6},
                ]
            },
        ]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "example_2.dsc"
            path.write_text(dsc)
            with (
                patch.object(sources, "json_url", side_effect=responses),
                patch.object(sources, "download", return_value=path),
            ):
                result = sources.snapshot_files("example", "1:2", Path(directory))
            self.assertEqual(result[1]["name"], "example_2.orig.tar.xz")
            self.assertEqual(result[1]["sha256"], checksum)

    def test_source_paths_cannot_escape_destination(self):
        for name in ["../outside", "/tmp/outside", ".", ""]:
            with self.subTest(name=name), self.assertRaises(ValueError):
                sources.safe_name(name)

    def test_split_archives_reconstruct_every_verified_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            files = []
            for name in ["first", "second", "third"]:
                path = root / name
                path.write_bytes(b"example")
                files.append(path)
            archives = sources.bundle(root, files, "sources", limit=14)
            self.assertEqual(len(archives), 2)
            restored = {}
            for item in archives:
                self.assertEqual(sources.digest(root / item["name"]), item["sha256"])
                with tarfile.open(root / item["name"]) as tar:
                    for member in tar:
                        restored[member.name] = tar.extractfile(member).read()
            self.assertEqual(restored, {f"sources/{p.name}": p.read_bytes() for p in files})
