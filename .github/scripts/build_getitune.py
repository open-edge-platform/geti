# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Build self-contained GetiTune release artifacts with GetiData bundled."""

import argparse
import shutil
import subprocess
import sys
import tempfile
from email.parser import BytesParser
from pathlib import Path
from zipfile import ZipFile

import tomlkit
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

LIBRARIES = Path(__file__).resolve().parents[2] / "libraries"


def stage_project(staged_project: Path) -> None:
    """Prepare a standalone source tree without changing the editable projects."""
    getitune = LIBRARIES / "getitune"
    getidata = LIBRARIES / "getidata"
    staged_project.mkdir()
    for filename in ("pyproject.toml", "MANIFEST.in", "README.md"):
        shutil.copy2(getitune / filename, staged_project / filename)
    for directory in ("src", "tests"):
        shutil.copytree(
            getitune / directory,
            staged_project / directory,
            ignore=shutil.ignore_patterns("__pycache__", "*.egg-info"),
        )
    shutil.copytree(
        getidata / "src" / "getidata",
        staged_project / "src" / "getidata",
        ignore=shutil.ignore_patterns("__pycache__"),
    )

    pyproject = staged_project / "pyproject.toml"
    config = tomlkit.parse(pyproject.read_text(encoding="utf-8"))
    data_config = tomlkit.parse(
        (getidata / "pyproject.toml").read_text(encoding="utf-8")
    )
    dependencies = list(config["project"]["dependencies"])
    dependencies.remove("getidata")
    dependencies.extend(data_config["project"]["dependencies"])
    config["project"]["dependencies"] = list(dict.fromkeys(dependencies))
    del config["tool"]["uv"]["sources"]["getidata"]
    config["tool"]["setuptools"]["packages"]["find"]["include"].append("getidata*")
    config["tool"]["setuptools"].setdefault("package-data", {})["getidata"] = [
        "_bundled_version.txt"
    ]
    (staged_project / "src" / "getidata" / "_bundled_version.txt").write_text(
        data_config["project"]["version"], encoding="utf-8"
    )
    pyproject.write_text(tomlkit.dumps(config), encoding="utf-8")


def check_wheel(wheel: Path) -> None:
    """Reject a release wheel that still requires a separate GetiData install."""
    with ZipFile(wheel) as archive:
        files = archive.namelist()
        if "getidata/__init__.py" not in files:
            raise RuntimeError(f"{wheel.name} does not contain the GetiData package")
        (metadata_path,) = (
            name for name in files if name.endswith(".dist-info/METADATA")
        )
        metadata = BytesParser().parsebytes(archive.read(metadata_path))
        requirements = metadata.get_all("Requires-Dist", [])
        if any(
            canonicalize_name(Requirement(requirement).name) == "getidata"
            for requirement in requirements
        ):
            raise RuntimeError(
                f"{wheel.name} still requires the standalone GetiData distribution"
            )


def main() -> None:
    """Build the sdist and a wheel from it, then export the checked artifacts."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "output_dir", type=Path, help="Directory for the release artifacts"
    )
    args = parser.parse_args()

    with tempfile.TemporaryDirectory(prefix="getitune-release-") as temporary_dir:
        work_dir = Path(temporary_dir)
        staged_project = work_dir / "getitune"
        stage_project(staged_project)
        build_dir = work_dir / "dist"
        subprocess.run(
            [
                sys.executable,
                "-m",
                "build",
                "--outdir",
                str(build_dir),
                str(staged_project),
            ],
            check=True,
        )
        (wheel,) = build_dir.glob("*.whl")
        (sdist,) = build_dir.glob("*.tar.gz")
        check_wheel(wheel)

        args.output_dir.mkdir(parents=True, exist_ok=True)
        for artifact in (sdist, wheel):
            shutil.copy2(artifact, args.output_dir / artifact.name)


if __name__ == "__main__":
    main()
