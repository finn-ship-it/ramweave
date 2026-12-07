"""Build or check the standalone Mac kit against this source checkout."""
import argparse
import os
from pathlib import Path
import stat
import tempfile
import zipfile

HERE = Path(__file__).resolve().parent
FILES = (
    "Open RamWeave.command", "START HERE.md", "ram", "mesh_menu.py", "mesh_tour.py",
    "local_offer.py", "parcel.py", "sqlite_snapshot.py", "owner.py", "lender_state.py",
    "contribution_client.py", "contribution_wire.py", "joined_loan.py", "private_transport.py",
    "slab_crypto.py", "LICENSE",
)
PREFIX = "RamWeave Mesh/"
TIMESTAMP = (1980, 1, 1, 0, 0, 0)


def source_member(name):
    path = HERE / name
    if not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError(f"Expected a regular source file: {name}")
    mode = 0o755 if name in ("ram", "Open RamWeave.command") else 0o644
    return path.read_bytes(), stat.S_IFREG | mode


def build(output):
    output = output.absolute()
    with tempfile.NamedTemporaryFile(dir=output.parent, prefix=".mesh-kit-", delete=False) as tmp:
        archive_path = Path(tmp.name)
    try:
        with zipfile.ZipFile(archive_path, "w") as archive:
            for name in FILES:
                data, mode = source_member(name)
                info = zipfile.ZipInfo(PREFIX + name, TIMESTAMP)
                info.create_system = 3
                info.external_attr = mode << 16
                archive.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED)
        os.chmod(archive_path, 0o644)
        os.replace(archive_path, output)
    finally:
        archive_path.unlink(missing_ok=True)


def verify(archive_path):
    with zipfile.ZipFile(archive_path) as archive:
        if archive.namelist() != [PREFIX + name for name in FILES]:
            raise ValueError("The archive file list differs from the release manifest.")
        for name, info in zip(FILES, archive.infolist()):
            data, mode = source_member(name)
            if (info.file_size != len(data) or info.create_system != 3
                    or info.external_attr >> 16 != mode or info.date_time != TIMESTAMP
                    or info.compress_type != zipfile.ZIP_DEFLATED or archive.read(info) != data):
                raise ValueError(f"The archive entry differs from the release source: {name}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path, help="ZIP file to build or check")
    parser.add_argument("--check", action="store_true", help="Compare an existing kit with this checkout")
    options = parser.parse_args()
    try:
        if options.check:
            verify(options.archive)
            print(f"Verified {len(FILES)} archive entries against this checkout.")
        else:
            build(options.archive)
    except (OSError, ValueError, zipfile.BadZipFile) as exc:
        parser.exit(1, f"{exc}\n")
