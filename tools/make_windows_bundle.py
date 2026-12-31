#!/usr/bin/env python3
"""Create a source-only Windows/WSL PoC handoff, without private data."""
import argparse
from pathlib import Path
import stat
import zipfile

ROOT = Path(__file__).resolve().parents[1]
FILES = (
    'docs/windows-visual-review.md', 'src/main.rs',
    'web/app.js', 'web/audio-worklet.js', 'web/index.html', 'web/style.css',
    'fixtures/greeting.wav', 'fixtures/speech/caller.wav', 'fixtures/speech/manifest.json',
    'fixtures/speech/operator.wav', 'fixtures/speech/prompt.wav',
    'fixtures/incoming_reception_synthetic.json', 'fixtures/reception-closing.wav',
    'tools/api_budget.py', 'tools/api_setup.py', 'tools/asterisk_ami.py', 'tools/budget_transfer.py',
    'tools/check_api_setup.py', 'tools/check_browser.py', 'tools/check_console.py',
    'tools/check_foolproof_ui.py', 'tools/check_incoming.py',
    'tools/check_pipewire_routes.py', 'tools/check_poc.py', 'tools/check_readiness.py',
    'tools/check_registration.py', 'tools/check_speech_scenario.py', 'tools/check_trial_media.py',
    'tools/check_voice_contract.py', 'tools/desktop_dots.py', 'tools/desktop_dots_trial.py',
    'tools/dots_isolated_launcher.py', 'tools/dots_nonbilling_probe.py', 'tools/dots_output_diagnose.py',
    'tools/external_audio.py', 'tools/external_pcm_bridge.py', 'tools/gemini_live.py', 'tools/incoming_trial.py',
    'tools/live_transport.py', 'tools/live_trial.py', 'tools/local_caller.py',
    'tools/make_speech_fixtures.py', 'tools/make_windows_bundle.py', 'tools/media_diagnostics.py', 'tools/mobile_adapter.py',
    'tools/mobile_profile.py', 'tools/poc_server.py', 'tools/private_audio.py', 'tools/private_browser_short_trial.py', 'tools/private_store.py',
    'tools/probe_readiness.py', 'tools/plan_browser_trial.py', 'tools/reception_history.py', 'tools/setup_mobile.py',
    'tools/setup_poc.sh', 'tools/sip_registration.py', 'tools/speech_media.py',
    'tools/start_wsl_poc.sh', 'tools/trial_media.py', 'tools/voice_ai.py', 'tools/windows_launcher.py',
    'tools/windows_phone/call_input.hpp', 'tools/windows_phone/media.hpp',
    'tools/windows_phone/phone_call.hpp', 'tools/windows_phone/normal_standby.hpp',
    'tools/windows_phone/reception_frame.hpp',
    'tools/windows_phone/unanswered.hpp', 'tools/windows_phone/phone_peer.py',
    'tools/windows_phone/worker_link.py', 'tools/windows_phone/worker_link.hpp',
    'tools/windows_phone/registration.hpp',
    'tools/windows_phone/supervisor.py',
    'tools/windows_phone/worker.cpp', 'tools/windows_phone/build_package.ps1',
    'tools/windows_phone/closing.hpp',
    'tools/windows_phone/standby.py',
    'tools/windows_phone/headset_switch.py', 'tools/windows_phone/headset_switch.ps1',
    'tools/windows_phone/install_headset_switch.ps1', 'tools/windows_phone/device_check.py',
    'tools/windows_phone/package_status.py',
    'tools/windows_phone/normal_policy.py',
    'tools/windows_phone/normal_release.py',
    'tools/windows_phone/WorkerAlias.cs',
    'tools/windows_phone/NormalRelay.cs', 'tools/windows_phone/normal_parent.ps1',
    'tools/windows_phone/activation_pipe.hpp',
    'tools/windows_phone/AppxManifest.xml', 'tools/windows_phone/Assets/Logo150.png',
    'tools/windows_phone/Assets/Logo44.png', 'tools/windows_phone/Assets/StoreLogo.png',
)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path, help='new ZIP path; an existing file is never replaced')
    args = parser.parse_args()
    for name in FILES:
        path = ROOT / name
        if any((ROOT / Path(*Path(name).parts[:i])).is_symlink() for i in range(1, len(Path(name).parts) + 1)):
            raise ValueError('source symlink is not allowed: ' + name)
        if not stat.S_ISREG(path.stat().st_mode):
            raise ValueError('source is not a regular file: ' + name)
    with zipfile.ZipFile(args.output, mode='x', compression=zipfile.ZIP_DEFLATED) as bundle:
        for name in FILES:
            bundle.write(ROOT / name, 'DenwaMate/' + name)
    print(f'Source-only bundle: {args.output} ({len(FILES)} files; no private directories)')


if __name__ == '__main__':
    main()
