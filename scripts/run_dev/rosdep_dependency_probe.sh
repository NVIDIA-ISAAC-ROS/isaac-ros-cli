#!/usr/bin/env bash
# Copyright (c) 2026, NVIDIA CORPORATION. All rights reserved.

set -eo pipefail
: "${ROS_ROOT:?ROS_ROOT must be set by the ROS base layer}"
# shellcheck source=/dev/null
source "${ROS_ROOT}/setup.bash"

apt-get update
apt-get install -y python3-pip
export PIP_BREAK_SYSTEM_PACKAGES=1

cd /tmp/rosdep_ws
selection=()
if (($#)); then
  selection=(--packages-up-to "$@")
fi
colcon list --base-paths src --names-only "${selection[@]}" \
  | sort -u >/out/selected_packages.txt || true
if ! test -s /out/selected_packages.txt; then
  if (($#)); then
    printf 'No workspace packages matched: %s\n' "$*" >/out/rosdep_simulate.err
  else
    printf 'No packages found in the workspace\n' >/out/rosdep_simulate.err
  fi
  exit 1
fi
colcon list --base-paths src --paths-only "${selection[@]}" \
  >/out/selected_paths.txt
test -s /out/selected_paths.txt
mapfile -t selected_paths </out/selected_paths.txt

rosdep update --rosdistro="${ROS_DISTRO}" || rosdep update
rosdep install \
  --from-paths "${selected_paths[@]}" --ignore-src -y --reinstall --simulate \
  >/out/rosdep_simulate.txt 2>/out/rosdep_simulate.err
