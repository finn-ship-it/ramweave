"""Check the contents, reproducibility and failure handling of the release kit."""

from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import bundle


class BundleTests(unittest.TestCase):
    def setUp(self):
        work = Path(__file__).resolve().parent / ".work"
        work.mkdir(mode=0o700, exist_ok=True)
        directory = tempfile.TemporaryDirectory(dir=work)
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name)

    def test_two_builds_are_identical_and_verified_against_source(self):
        first = self.folder / "first.zip"
        second = self.folder / "second.zip"
        bundle.build(first)
        bundle.build(second)
        bundle.verify(first)
        self.assertEqual(first.read_bytes(), second.read_bytes())
        with zipfile.ZipFile(first) as archive:
            executables = {item.filename for item in archive.infolist() if item.external_attr >> 16 & 0o111}
            self.assertEqual(executables, {bundle.PREFIX + "ram", bundle.PREFIX + "Open RamWeave.command"})

    def test_verifier_rejects_extra_file_or_changed_launcher(self):
        original = self.folder / "kit.zip"
        bundle.build(original)
        for change in ("extra", "launcher"):
            candidate = self.folder / (change + ".zip")
            with zipfile.ZipFile(original) as source, zipfile.ZipFile(candidate, "w") as altered:
                for member in source.infolist():
                    data = source.read(member)
                    if change == "launcher" and member.filename == bundle.PREFIX + "ram":
                        data = data.replace(b"#!/bin/sh", b"#!/bin/SH", 1)
                    altered.writestr(member, data)
                if change == "extra":
                    altered.writestr(bundle.PREFIX + "unlisted.txt", b"extra")
            with self.subTest(change=change), self.assertRaises(ValueError):
                bundle.verify(candidate)

    def test_symlink_in_source_preserves_existing_archive(self):
        checkout = self.folder / "source"
        checkout.mkdir()
        for name in bundle.FILES:
            shutil.copyfile(bundle.HERE / name, checkout / name)
        archive = self.folder / "existing.zip"
        bundle.build(archive)
        good = archive.read_bytes()
        original = checkout / "ram"
        original.unlink()
        original.symlink_to(checkout / "LICENSE")
        with patch.object(bundle, "HERE", checkout), self.assertRaisesRegex(ValueError, "regular source file"):
            bundle.build(archive)
        self.assertEqual(archive.read_bytes(), good)
        self.assertFalse(list(self.folder.glob(".mesh-kit-*")))


if __name__ == "__main__":
    unittest.main()
