# Copyright (c) 2026, NVIDIA CORPORATION. All rights reserved.
#
# NVIDIA CORPORATION and its licensors retain all intellectual property
# and proprietary rights in and to this software, related documentation
# and any modifications thereto. Any use, reproduction, disclosure or
# distribution of this software and related documentation without an express
# license agreement from NVIDIA CORPORATION is strictly prohibited.

import contextlib
import hashlib
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock
from unittest.mock import DEFAULT, patch

import click
from click.testing import CliRunner

from isaac_ros_cli.cli import cli
from isaac_ros_cli.commands import generate_docker_layer as command
from isaac_ros_cli.platform import Platform


class DockerLayerHelpersTests(unittest.TestCase):
    """Cover dependency-layer generation helpers."""

    def _generation_patches(self):
        return patch.multiple(
            command,
            detect_platform=DEFAULT,
            get_isaac_debian_build_args=DEFAULT,
            resolve_build_config_path=DEFAULT,
            resolve_image_name=DEFAULT,
            ensure_base_image=DEFAULT,
            run_probe=DEFAULT,
        )

    def test_packages_are_canonical_and_validated(self):
        self.assertEqual(
            command.validate_requested_packages(["zeta", "alpha"]),
            ["alpha", "zeta"],
        )
        with self.assertRaisesRegex(RuntimeError, "Invalid package"):
            command.validate_requested_packages(["not-a-package"])
        with self.assertRaisesRegex(RuntimeError, "Duplicate package"):
            command.validate_requested_packages(["same", "same"])

    def test_layer_name_is_deterministic(self):
        self.assertEqual(
            command.default_layer_name(["zeta", "alpha"]),
            command.default_layer_name(["alpha", "zeta"]),
        )

    def test_default_source_dir_uses_workspace_src(self):
        workspace = Path("/workspace")
        self.assertEqual(command.default_source_dir(workspace), workspace / "src")

    def test_default_source_dir_uses_workspace_local_layout(self):
        with tempfile.TemporaryDirectory() as temporary:
            workspace = Path(temporary)
            config_path = workspace / "scripts" / ".build_image_layers.yaml"
            config_path.parent.mkdir()
            config_path.touch()

            self.assertEqual(
                command.default_source_dir(workspace), workspace / "ros_ws" / "src"
            )

    def test_default_output_dir_uses_workspace_config_directory(self):
        workspace = Path("/workspace")
        self.assertEqual(
            command.default_output_dir(workspace),
            workspace / ".isaac-ros-cli" / "docker",
        )

    def test_resolves_build_config_through_shared_resolver(self):
        config_path = "/etc/isaac-ros-cli/.build_image_layers.yaml"
        config_utils = SimpleNamespace(
            get_isaac_ros_common_config_path=lambda: config_path,
        )
        with patch.object(command, "load_runtime_module", return_value=config_utils):
            self.assertEqual(command.resolve_build_config_path(), Path(config_path))

    def test_parses_apt_and_pip_dependencies(self):
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            output.joinpath("rosdep_simulate.txt").write_text(
                "sudo -H apt-get install -y curl zlib1g-dev\n"
                "pip3 install --no-input pydantic numpy>=2\n",
                encoding="utf-8",
            )
            self.assertEqual(
                command.parse_dependencies(output),
                (["curl", "zlib1g-dev"], ["numpy>=2", "pydantic"]),
            )

    def test_reports_malformed_rosdep_output(self):
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            output.joinpath("rosdep_simulate.txt").write_text(
                'apt-get install "unterminated\n', encoding="utf-8"
            )
            with self.assertRaisesRegex(RuntimeError, "Could not parse"):
                command.parse_dependencies(output)

    def test_probe_uses_standalone_script(self):
        script = Path("/usr/lib/isaac-ros-cli/rosdep_dependency_probe.sh")
        with (
            tempfile.TemporaryDirectory() as temporary,
            patch.object(command, "runtime_file", return_value=script),
            patch.object(command.subprocess, "run") as run,
        ):
            run.return_value.returncode = 0
            command.run_probe(
                "base:latest",
                Path(temporary) / "out",
                Path("/workspace/src"),
                ["example_package"],
            )

        docker_command = run.call_args.args[0]
        self.assertIn(
            f"{script}:/usr/local/bin/rosdep_dependency_probe.sh:ro",
            docker_command,
        )
        self.assertEqual(
            docker_command[-2:],
            ["/usr/local/bin/rosdep_dependency_probe.sh", "example_package"],
        )

    def test_renders_deterministic_dockerfile(self):
        layer_name = command.default_layer_name(["alpha", "zeta"])
        content = command.render_dockerfile(
            layer_name, ["curl", "zlib1g-dev", "curl"],
            ["pydantic", "numpy", "pydantic"],
        )
        self.assertEqual(
            content,
            command.render_dockerfile(
                layer_name,
                ["zlib1g-dev", "curl"],
                ["numpy", "pydantic"],
            ),
        )
        self.assertTrue(content.startswith(command.GENERATED_MARKER))
        self.assertIn("    curl", content)
        self.assertIn("    python3-pip", content)
        self.assertIn("    pydantic", content)
        self.assertIn("--break-system-packages", content)
        self.assertIn(command.default_layer_name(["alpha", "zeta"]), content)
        self.assertIn(
            "no external dependencies",
            command.render_dockerfile("ros_packages_example", [], []),
        )

    def test_only_overwrites_generated_files_and_updates_manifest(self):
        with tempfile.TemporaryDirectory() as temporary:
            dockerfile = Path(temporary) / "Dockerfile.test"
            dockerfile.write_text("FROM ubuntu:24.04\n", encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "hand-authored"):
                command.write_generated_layer("replacement\n", dockerfile)

            dockerfile.write_text(
                f"{command.GENERATED_MARKER}\nold\n", encoding="utf-8"
            )
            command.write_generated_layer("replacement\n", dockerfile)
            command.write_package_combinations(dockerfile, ["zeta", "alpha"])
            command.write_package_combinations(dockerfile, ["beta"])
            manifest = dockerfile.with_name(f"{dockerfile.name}.packages.json")
            self.assertEqual(
                json.loads(manifest.read_text(encoding="utf-8")),
                {"package_combinations": [["alpha", "zeta"], ["beta"]]},
            )

    def test_generates_full_workspace_layer(self):
        cases = [
            ({}, ["isaac_ros"]),
            ({"probe_image_key": "isaac_ros.custom_layer"}, ["isaac_ros", "custom_layer"]),
        ]
        for options, expected_keys in cases:
            with self.subTest(options=options):
                with tempfile.TemporaryDirectory() as temporary:
                    workspace = Path(temporary)
                    source = workspace / "src"
                    source.mkdir()

                    def probe(base_image, output, _source, requested):
                        self.assertEqual(base_image, "base:latest")
                        self.assertEqual(requested, [])
                        output.mkdir(parents=True)
                        output.joinpath("selected_packages.txt").write_text(
                            "beta\nalpha\n", encoding="utf-8"
                        )
                        output.joinpath("rosdep_simulate.txt").write_text(
                            "apt-get install -y curl\n", encoding="utf-8"
                        )

                    with (
                        patch.dict("os.environ", {"ISAAC_ROS_WS": str(workspace)}, clear=True),
                        self._generation_patches() as mocks,
                    ):
                        mocks["detect_platform"].return_value = Platform.AMD64
                        mocks["get_isaac_debian_build_args"].return_value = []
                        mocks["resolve_build_config_path"].return_value = Path("config.yaml")
                        mocks["resolve_image_name"].return_value = (
                            expected_keys, "base:latest"
                        )
                        mocks["run_probe"].side_effect = probe
                        dockerfile, layer_name = command.generate(
                            [], all_packages=True, src=source, **options
                        )

                        mocks["resolve_image_name"].assert_called_once_with(
                            expected_keys, "amd64", [], Path("config.yaml")
                        )
                        mocks["ensure_base_image"].assert_called_once_with(
                            "base:latest", expected_keys, "amd64", no_cache=False,
                            build_args=[], config_path=Path("config.yaml"),
                        )

                    digest = hashlib.sha256(b"alpha\nbeta").hexdigest()[:8]
                    self.assertEqual(layer_name, f"ros_packages_{digest}")
                    self.assertTrue(dockerfile.is_file())
                    self.assertIn("    curl", dockerfile.read_text(encoding="utf-8"))

    def test_reports_requested_packages_missing_from_workspace(self):
        with tempfile.TemporaryDirectory() as temporary:
            workspace = Path(temporary)
            source = workspace / "src"
            source.mkdir()

            def probe(_base_image, output, _source, _requested):
                output.mkdir(parents=True)
                output.joinpath("selected_packages.txt").write_text(
                    "existing\n", encoding="utf-8"
                )

            with (
                patch.dict("os.environ", {"ISAAC_ROS_WS": str(workspace)}, clear=True),
                self._generation_patches() as mocks,
            ):
                mocks["detect_platform"].return_value = Platform.AMD64
                mocks["get_isaac_debian_build_args"].return_value = []
                mocks["resolve_build_config_path"].return_value = Path("config.yaml")
                mocks["resolve_image_name"].return_value = (
                    ["isaac_ros"], "base:latest"
                )
                mocks["run_probe"].side_effect = probe
                with self.assertRaisesRegex(
                    RuntimeError,
                    "Requested package\\(s\\) not found in the workspace: missing",
                ):
                    command.generate(["existing", "missing"], src=source)


class DockerLayerCommandTests(unittest.TestCase):
    """Cover command registration, dispatch, and user-facing errors."""

    def test_cli_registers_generate_docker_layer(self):
        result = CliRunner().invoke(cli, ["--help"])
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("generate-docker-layer", result.output)

    def test_command_dispatches_packages_and_options(self):
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / "src"
            source.mkdir()
            with patch.object(
                command,
                "generate",
                return_value=(Path("Dockerfile.custom"), "custom"),
            ) as generate:
                result = CliRunner().invoke(
                    command.generate_docker_layer,
                    ["--src", str(source), "--name", "custom",
                     "--probe-image-key", "isaac_ros.custom_layer", "zeta", "alpha"],
                )

        self.assertEqual(result.exit_code, 0, result.output)
        generate.assert_called_once_with(
            ["zeta", "alpha"],
            all_packages=False,
            probe_image_key="isaac_ros.custom_layer",
            src=source,
            name="custom",
            output_dir=None,
        )
        self.assertIn("Image key: custom", result.output)

    def test_command_uses_all_for_full_workspace(self):
        with patch.object(
            command,
            "generate",
            return_value=(Path("Dockerfile.layer"), "ros_packages_deadbeef"),
        ) as generate:
            result = CliRunner().invoke(command.generate_docker_layer, ["--all"])
        self.assertEqual(result.exit_code, 0, result.output)
        generate.assert_called_once_with(
            [],
            all_packages=True,
            probe_image_key="isaac_ros",
            src=None,
            name=None,
            output_dir=None,
        )

    def test_command_passes_requested_output_directory(self):
        with patch.object(
            command,
            "generate",
            return_value=(Path("Dockerfile.custom"), "custom"),
        ) as generate:
            result = CliRunner().invoke(
                command.generate_docker_layer,
                ["--output-dir", "/tmp/docker", "target"],
            )

        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(generate.call_args.kwargs["output_dir"], Path("/tmp/docker"))

    def test_rejects_invalid_probe_image_keys_before_building(self):
        for key in ("", "isaac_ros..custom", ".custom", "isaac_ros.", "image:latest", "a/b"):
            with self.subTest(key=key), patch.object(command, "ensure_base_image") as build:
                with self.assertRaisesRegex(click.BadParameter, "dot-separated"):
                    command.generate([], all_packages=True, probe_image_key=key)
                build.assert_not_called()

    def test_generate_requires_packages_or_all(self):
        with self.assertRaisesRegex(click.UsageError, "Specify PACKAGE"):
            command.generate([])
        with self.assertRaisesRegex(click.UsageError, "Specify PACKAGE"):
            command.generate(["target"], all_packages=True)

    def test_command_requires_packages_or_all(self):
        runner = CliRunner()
        self.assertEqual(runner.invoke(command.generate_docker_layer, []).exit_code, 2)
        self.assertEqual(
            runner.invoke(command.generate_docker_layer, ["--all", "target"]).exit_code,
            2,
        )

    def test_command_reports_expected_failures(self):
        with patch.object(
            command,
            "generate",
            side_effect=RuntimeError("probe failed"),
        ):
            result = CliRunner().invoke(command.generate_docker_layer, ["target"])
        self.assertEqual(result.exit_code, 1)
        self.assertEqual(result.output, "Error: probe failed\n")


class ImageNameMatchesBuildTests(unittest.TestCase):
    """The tag `isaac-ros` looks up must be the tag the build produces."""

    def test_resolve_image_name_uses_the_build_config(self):
        # The runtime module is loaded from scripts/run_dev (source tree) or
        # /usr/lib/isaac-ros-cli (package); neither has a .build_image_layers.yaml
        # beside it, so the lookup must be given the resolved config explicitly.
        builder = command.load_runtime_module(
            "build_image_layers.py", "_isaac_ros_image_builder"
        )

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            docker_dir = root / "docker"
            profiles = docker_dir / "middleware_profiles"
            profiles.mkdir(parents=True)
            (docker_dir / "Dockerfile.isaac_ros").write_text("FROM scratch\n")
            (profiles / "transport_profile.xml").write_text("<profiles/>\n")
            config_path = root / "build.yaml"
            config_path.write_text(
                "image_key_order:\n  - isaac_ros\n"
                "context_overrides:\n  isaac_ros: ..\n"
                "cache_from_registry_names:\n  - registry.example\n"
            )

            with (
                mock.patch.object(builder.Config, "load_shell_common_config", return_value=False),
                mock.patch.object(builder, "config_docker_search_dirs", return_value=[docker_dir]),
                mock.patch.object(builder, "check_docker_logins", return_value="registry.example"),
                mock.patch.object(builder, "check_docker_image_exists", return_value=False),
                mock.patch.object(builder, "run_shell", return_value=(True, "", "")),
                mock.patch.object(
                    builder.ImageBuildPlan, "as_hcl_str",
                    wraps=builder.ImageBuildPlan.as_hcl_str,
                ) as as_hcl,
                contextlib.redirect_stdout(io.StringIO()),
            ):
                _, looked_up = command.resolve_image_name(
                    ["isaac_ros"], "amd64", [], config_path
                )
                builder.main(
                    ["isaac_ros"], config_file=str(config_path), platform_="x86_64",
                    isaac_ros_platform="amd64", build_args=[], build_local=True,
                )
                bake = as_hcl.call_args.args[0]

        built_tags = [tag for target in bake["targets"].values() for tag in target["tags"]]
        self.assertIn(looked_up, built_tags)


if __name__ == "__main__":
    unittest.main()
