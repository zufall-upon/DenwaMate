#!/usr/bin/env python3
"""Compatibility entry point for the development-only integrated PoC checks."""
import sys
import poc_runtime

def main():
    lab = poc_runtime
    lab.check(lab.RUSTC.is_file() and lab.ASTERISK.is_file() and lab.MODULES.is_dir(),
              f'missing private Rust/Asterisk runtime: {lab.RUNTIME}; run tools/setup_poc.sh')
    lab.PRIVATE.joinpath('logs').mkdir(parents=True, exist_ok=True)
    runs = lab.PRIVATE / 'runs'
    runs.mkdir(parents=True, exist_ok=True)
    with lab.tempfile.TemporaryDirectory(prefix='check-', dir=runs) as temp:
        run = lab.Path(temp)
        lab.LOG = run / 'asterisk.log'
        tests, binary = run / 'rust-tests', run / 'bridge'
        for target, extra in ((tests, ['--test']), (binary, [])):
            lab.subprocess.run([str(lab.RUSTC), '--edition=2021', *extra,
                                str(lab.ROOT / 'src/main.rs'), '-o', str(target)],
                               env=lab.ENV, check=True, timeout=90)
        lab.subprocess.run([str(tests)], check=True, timeout=30)
        print(lab.subprocess.check_output([str(lab.RUSTC), '--version'], env=lab.ENV, text=True).strip(), flush=True)
        print(lab.subprocess.check_output([str(lab.ASTERISK), '-V'], env=lab.ENV, text=True).strip(), flush=True)
        try:
            lab.integration(binary, run)
            import check_registration
            check_registration.run(binary, run)
        except Exception:
            if lab.LOG.exists():
                print('\nAsterisk failure log:\n' + '\n'.join(lab.LOG.read_text(errors='replace').splitlines()[-45:]), file=sys.stderr)
            raise
    for script in ('check_voice_contract.py', 'check_console.py', 'check_browser.py', 'check_readiness.py',
                   'check_mobile_boundary.py', 'check_trial_media.py', 'check_incoming.py'):
        lab.subprocess.run([sys.executable, '-B', str(lab.ROOT / 'tools' / script)], check=True, timeout=180)
    print('PASS: integrated PoC checks (Rust/Asterisk + voice contract + public console + real browser + readiness interpretation, not hardware compatibility)', flush=True)


if __name__ == '__main__':
    try:
        main()
    except (AssertionError, OSError, poc_runtime.subprocess.SubprocessError) as error:
        print(f'FAIL: {error}\nAsterisk log (latest run, if launched): {poc_runtime.LOG}', file=sys.stderr)
        sys.exit(1)
else:
    # Existing callers patch this public module's helpers and paths. Preserve
    # their identity instead of copying function globals into a second module.
    poc_runtime.main = main
    sys.modules[__name__] = poc_runtime
