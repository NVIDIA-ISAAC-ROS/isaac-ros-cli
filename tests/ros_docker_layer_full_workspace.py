#!/usr/bin/env python3
# Copyright (c) 2026, NVIDIA CORPORATION. All rights reserved.
#
# NVIDIA CORPORATION and its licensors retain all intellectual property
# and proprietary rights in and to this software, related documentation
# and any modifications thereto. Any use, reproduction, disclosure or
# distribution of this software and related documentation without an express
# license agreement from NVIDIA CORPORATION is strictly prohibited.
"""Integration coverage for full-workspace Docker layer generation."""

import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest

from click.testing import CliRunner

from isaac_ros_cli.commands.generate_docker_layer import generate_docker_layer

from .docker_layer_test_utils import write_workspace_config

REPO_ROOT = Path(__file__).resolve().parents[3]


def create_test_workspace() -> tempfile.TemporaryDirectory:
    workspace = tempfile.TemporaryDirectory(
        prefix="ros-docker-layer-full-workspace-",
        dir=REPO_ROOT,
    )
    root = Path(workspace.name)
    (root / "scripts").symlink_to(REPO_ROOT / "scripts")
    (root / "ros_ws").symlink_to(REPO_ROOT / "ros_ws")
    write_workspace_config(root, REPO_ROOT)
    return workspace


class TestFullWorkspaceDockerLayer(unittest.TestCase):
    """Verify the workspace resolves as a complete package set."""

    @classmethod
    def setUpClass(cls):
        if shutil.which("docker") is None:
            raise unittest.SkipTest("docker must be installed")

    def test_generates_full_workspace_layer(self):
        with create_test_workspace() as workspace:
            workspace_path = Path(workspace)
            result = CliRunner().invoke(
                generate_docker_layer,
                ["--all"],
                env=os.environ | {"ISAAC_ROS_WS": str(workspace_path)},
            )

            self.assertEqual(result.exit_code, 0, result.output)
            output = Path(next(
                line.removeprefix("Generated Dockerfile: ")
                for line in result.output.splitlines()
                if line.startswith("Generated Dockerfile: ")
            ))
            self.assertTrue(output.is_file())
            manifest = output.with_name(f"{output.name}.packages.json")
            combinations = json.loads(manifest.read_text(encoding="utf-8"))["package_combinations"]
            self.assertEqual(len(combinations), 1)
            self.assertTrue(combinations[0])


if __name__ == "__main__":
    unittest.main()
