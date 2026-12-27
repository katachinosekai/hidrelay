#!/bin/sh
set -eu

if [ "$#" -ne 1 ]; then
    printf '%s\n' 'Usage: sh build-gui.sh OUTPUT_DIRECTORY' >&2
    exit 2
fi

source_dir=$(dirname -- "$(readlink -f -- "$0")")
output_dir=$1
runtime_dir="$output_dir/app"
mkdir -p -- "$runtime_dir"

"${CC:-cc}" -std=c11 -O2 -Wall -Wextra -Werror \
    "$source_dir/gui_launcher.c" -o "$output_dir/HIDRelay"
for program in hidrelay-bridge hidrelay-run; do
    install -m 755 -- "$source_dir/app/$program" "$runtime_dir/$program"
done
for resource in hidrelay_gui.py app_dirs.py wheel_probe.py motor.py alpha_profile.py local_gain.py bridge_state.py wheel_visibility.py \
    device_registry.py device_consent.py settings_gate.py hotplug.py; do
    install -m 644 -- "$source_dir/app/$resource" "$runtime_dir/$resource"
done
for resource in setup_bootstrap.py setup_requirements.py setup_admin.py \
    wheelbase_settings.py wheelbase_widget.py wheelbase_presets.py wheelbase_backups.py \
    gts_lighting.py gts_lighting_widget.py rim_lighting.py \
    gts_rpm.py gts_rpm_matrix.py rpm_telemetry.py \
    app_updater.py update_widget.py install_bridge.py setting_help.py gts_wheel_map.py \
    rim_detection.py rim_capture.py rim_capture_dialog.py rim_diagram_widget.py rim_artwork.py rim_drawing.py; do
    install -m 644 -- "$source_dir/app/$resource" "$runtime_dir/$resource"
done
for artwork in "$source_dir"/app/rim_art_*.py; do
    install -m 644 -- "$artwork" "$runtime_dir/"
done
PYTHONPATH="$source_dir/app" python3 -B - "$runtime_dir/release.json" "${HIDRELAY_RELEASE_VERSION:-${SIMAGIC_RELEASE_VERSION:-0.3.0}}" "${HIDRELAY_GITHUB_REPO:-${SIMAGIC_GITHUB_REPO:-}}" <<'PY'
from dataclasses import asdict
import json
from pathlib import Path
import sys

from app_updater import UpdateError, release_build

path, version, repo = sys.argv[1:]
try:
    build = release_build(version, repo)
except UpdateError as error:
    raise SystemExit(str(error)) from error
Path(path).write_text(json.dumps(asdict(build)) + "\n", encoding="utf-8")
PY
# Bundles that ship the release public key only accept signed updates.
if [ -f "$source_dir/app/release_key.pub" ]; then
    install -m 644 -- "$source_dir/app/release_key.pub" "$runtime_dir/release_key.pub"
fi
install -m 644 -- "$source_dir/COMMUNITY.md" "$output_dir/README.md"
install -m 644 -- "$source_dir/LICENSE" "$output_dir/LICENSE"
install -m 755 -- "$source_dir/install.sh" "$output_dir/install.sh"
