#!/usr/bin/env python3
# Copyright (c) 2026, NVIDIA CORPORATION. All rights reserved.
#
# NVIDIA CORPORATION and its licensors retain all intellectual property
# and proprietary rights in and to this software, related documentation
# and any modifications thereto. Any use, reproduction, disclosure or
# distribution of this software and related documentation without an express
# license agreement from NVIDIA CORPORATION is strictly prohibited.
"""Integration coverage for the generate-docker-layer CLI command."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from click.testing import CliRunner

from isaac_ros_cli.commands.generate_docker_layer import (
    generate_docker_layer,
    get_isaac_debian_build_args,
    resolve_build_config_path,
    resolve_image_name,
)
from isaac_ros_cli.platform import detect_platform

from .docker_layer_test_utils import write_workspace_config

REPO_ROOT = Path(__file__).resolve().parents[3]


def create_test_workspace() -> tuple[tempfile.TemporaryDirectory, Path]:
    workspace = tempfile.TemporaryDirectory(
        prefix="ros-docker-layer-test-",
        dir=os.environ.get("CI_PROJECT_DIR", REPO_ROOT),
    )
    workspace_root = Path(workspace.name)
    isaac_ros_ws = workspace_root / "workspace"
    (workspace_root / "scripts").symlink_to(REPO_ROOT / "scripts")
    write_workspace_config(isaac_ros_ws, REPO_ROOT)
    return workspace, isaac_ros_ws


def write_package(src: Path, name: str, dependencies: list[str]) -> None:
    package_dir = src / name
    package_dir.mkdir(parents=True)
    dependencies_xml = "\n".join(
        f"  <exec_depend>{dependency}</exec_depend>" for dependency in dependencies
    )
    package_dir.joinpath("package.xml").write_text(
        f"""<?xml version="1.0"?>
<package format="3">
  <name>{name}</name>
  <version>0.0.0</version>
  <description>Docker layer generator test fixture.</description>
  <maintainer email="noreply@nvidia.com">NVIDIA</maintainer>
  <license>Apache-2.0</license>
{dependencies_xml}
</package>
""",
        encoding="utf-8",
    )


class TestGenerateRosDockerLayer(unittest.TestCase):

    COMMAND_TIMEOUT_SEC = 600

    cases = [
        (["layer_test_apt"], ["curl"], None),
        (["layer_test_pip"], ["python3-pip"], "pydantic"),
        (["layer_test_apt", "layer_test_pip"], ["curl", "python3-pip"], "pydantic"),
    ]

    @classmethod
    def setUpClass(cls):
        if shutil.which("docker") is None:
            raise unittest.SkipTest("docker must be installed")
        cls.workspace, cls.isaac_ros_ws = create_test_workspace()
        cls.fixture_src = cls.isaac_ros_ws / "src"
        cls.environment = os.environ | {"ISAAC_ROS_WS": str(cls.isaac_ros_ws)}
        cls.runner = CliRunner()
        write_package(cls.fixture_src, "layer_test_apt", ["curl"])
        write_package(cls.fixture_src, "layer_test_pip", ["python3-pydantic-pip"])
        cls.images = []

    @classmethod
    def tearDownClass(cls):
        for image in cls.images:
            subprocess.run(
                ["docker", "image", "rm", "--force", image],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
                timeout=cls.COMMAND_TIMEOUT_SEC,
            )
        cls.workspace.cleanup()

    def test_generates_and_builds_each_dependency_combination(self):
        with patch.dict(os.environ, self.environment):
            _, base_image = resolve_image_name(
                ["isaac_ros"],
                str(detect_platform()),
                get_isaac_debian_build_args(),
                resolve_build_config_path(),
            )
        for packages, apt_packages, pip_package in self.cases:
            result = self.runner.invoke(
                generate_docker_layer,
                ["--src", str(self.fixture_src), *packages],
                env=self.environment,
            )
            self.assertEqual(result.exit_code, 0, result.output)
            output_lines = result.output.splitlines()
            dockerfile = Path(next(
                line.removeprefix("Generated Dockerfile: ")
                for line in output_lines
                if line.startswith("Generated Dockerfile: ")
            ))
            layer_name = next(
                line.removeprefix("Image key: ")
                for line in output_lines
                if line.startswith("Image key: ")
            )
            content = dockerfile.read_text(encoding="utf-8")
            manifest = dockerfile.with_name(f"{dockerfile.name}.packages.json")
            self.assertEqual(
                json.loads(manifest.read_text(encoding="utf-8")),
                {"package_combinations": [sorted(packages)]},
            )
            for apt_package in apt_packages:
                self.assertIn(f"    {apt_package}", content)
            if pip_package:
                self.assertIn(
                    "python3 -m pip install --break-system-packages --no-cache-dir",
                    content,
                )
                self.assertIn(f"    {pip_package}", content)
            else:
                self.assertNotIn("python3 -m pip install", content)

            image = f"ros-docker-layer-test:{layer_name}"
            self.images.append(image)
            subprocess.run(
                [
                    "docker", "build",
                    "--build-arg", f"BASE_IMAGE={base_image}",
                    "--tag", image,
                    "--file", str(dockerfile),
                    str(REPO_ROOT),
                ],
                cwd=REPO_ROOT,
                check=True,
                timeout=self.COMMAND_TIMEOUT_SEC,
            )
            subprocess.run(
                ["docker", "image", "inspect", image],
                check=True,
                timeout=self.COMMAND_TIMEOUT_SEC,
            )

    def test_reports_no_matching_workspace_packages(self):
        result = self.runner.invoke(
            generate_docker_layer,
            ["--src", str(self.fixture_src), "missing_package"],
            env=self.environment,
        )

        self.assertEqual(result.exit_code, 1, result.output)
        self.assertIn(
            "No workspace packages matched: missing_package",
            result.output,
        )

    def test_reports_empty_workspace(self):
        empty_source = self.isaac_ros_ws / "empty_src"
        empty_source.mkdir()
        result = self.runner.invoke(
            generate_docker_layer,
            ["--all", "--src", str(empty_source)],
            env=self.environment,
        )

        self.assertEqual(result.exit_code, 1, result.output)
        self.assertIn("No packages found in the workspace", result.output)


if __name__ == "__main__":
    unittest.main()
