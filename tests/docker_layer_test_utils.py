# Copyright (c) 2026, NVIDIA CORPORATION. All rights reserved.
#
# NVIDIA CORPORATION and its licensors retain all intellectual property
# and proprietary rights in and to this software, related documentation
# and any modifications thereto. Any use, reproduction, disclosure or
# distribution of this software and related documentation without an express
# license agreement from NVIDIA CORPORATION is strictly prohibited.

from pathlib import Path
from unittest.mock import patch

from isaac_ros_cli.config import ConfigScope
from isaac_ros_cli.config import loader as config_loader
import yaml


def write_workspace_config(workspace: Path, repo_root: Path) -> None:
    """Write the source-tree equivalent of the installed CLI configuration."""
    default_config = repo_root / "scripts" / "isaac-ros-cli" / "config" / "config.yaml"
    workspace_config = repo_root / ".isaac-ros-cli" / "config.yaml"
    with patch.object(
        config_loader,
        "_config_source_candidates",
        return_value={
            ConfigScope.READ_ONLY: default_config,
            ConfigScope.SYSTEM: None,
            ConfigScope.USER: None,
            ConfigScope.WORKSPACE: workspace_config,
        },
    ):
        config = config_loader.load_config().dict()
    path = workspace / ".isaac-ros-cli" / "config.yaml"
    path.parent.mkdir(parents=True)
    path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
