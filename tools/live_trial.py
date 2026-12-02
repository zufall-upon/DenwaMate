#!/usr/bin/env python3
"""One explicitly authorized Live trial: fixture, local SIP or incoming channel.

Dry-run is the default. No key lookup, retry, reconnect, microphone or dialer.
The elapsed/usage stops are not a monetary spending cap.
"""
import argparse
import json
import math
import os
from pathlib import Path
import stat
import signal
import sys
import threading
import time
import wave

sys.dont_write_bytecode = True
from voice_ai import OpenAILiveAdapter
from asterisk_ami import INCOMING_CONTEXTS

ROOT = Path(__file__).resolve().parents[1]


def parser():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--live", action="store_true")
    p.add_argument("--media", choices=("fixture", "sip", "incoming"), default="fixture",
                   help="fixture bytes (default), synthetic loopback SIP, or correlated incoming channel (no caller origination)")
    p.add_argument("--handoff-after", type=float, help="seconds before requesting synthetic-SIP human handoff (sip only)")
    p.add_argument("--synthetic-human", action="store_true", help="prepare a synthetic media endpoint, not a real headset")
    p.add_argument("--incoming-technology", choices=tuple(INCOMING_CONTEXTS), default="Local")
    p.add_argument("--incoming-wait", type=float, default=10)
    p.add_argument("--incoming-profile", help="explicit Mobile profile JSON; never enables module loading")
    p.add_argument("--incoming-sip-profile", help="explicit SIP registration JSON; live incoming starts registration to its configured target")
    p.add_argument("--incoming-browser-port", type=int, help="explicit loopback browser endpoint for this incoming session")
    p.add_argument("--model")
    p.add_argument("--voice")
    p.add_argument("--backend-model", help="explicit Responses model for structured incoming reception; separate billed backend")
    p.add_argument("--allow-backend-charges", action="store_true", help="explicit permission for separate Responses backend usage")
    p.add_argument("--max-elapsed", type=float)
    p.add_argument("--max-usage-seconds", type=float)
    p.add_argument("--budget-condition", help="user-specified budget condition; not an enforced dollar cap")
    keys = p.add_mutually_exclusive_group()
    keys.add_argument("--key-stdin", action="store_true")
    keys.add_argument("--key-file")
    return p


def validate(args):
    if getattr(args, "incoming_caller_source", None) == "external-pcm":
        if (args.media != "incoming" or args.incoming_technology != "Local" or
                not getattr(args, "incoming_local_caller", False) or
                getattr(args, "incoming_external_consent", False) is not True):
            raise ValueError("external caller requires explicit Local audio permission")
    port = getattr(args, "incoming_browser_port", None)
    if port is not None and (args.media != "incoming" or not 1 <= port <= 65535):
        raise ValueError("browser endpoint requires incoming media and a valid explicit port")
    if args.backend_model is not None and (args.media != "incoming" or not args.backend_model.strip()):
        raise ValueError("Responses backend requires an explicit incoming backend model")
    if args.allow_backend_charges and args.backend_model is None:
        raise ValueError("backend charge permission requires an explicit backend model")
    if args.live and args.backend_model is not None and not args.allow_backend_charges:
        raise ValueError("Responses backend requires explicit additional charge permission")
    if (args.incoming_profile is not None or args.incoming_sip_profile is not None) and args.media != "incoming":
        raise ValueError("incoming profile requires incoming media")
    if args.media == "incoming" and (not math.isfinite(args.incoming_wait) or args.incoming_wait <= 0):
        raise ValueError("positive finite incoming wait required")
    if args.handoff_after is not None and (args.media != "sip" or not math.isfinite(args.handoff_after) or args.handoff_after < 0):
        raise ValueError("handoff requires sip media and a nonnegative finite time")
    if args.synthetic_human and args.media != "sip":
        raise ValueError("synthetic human is available only for sip media")
    if not args.live:
        return
    if not all(isinstance(x, str) and x.strip() for x in (args.model, args.voice, args.budget_condition)):
        raise ValueError("live requires an explicit model, voice and budget condition")
    from api_budget import PHONE_USER_OPERATION, browser_user_settings_approved, phone_settings_approved
    if getattr(args, "budget_mode", None) == PHONE_USER_OPERATION:
        if (not phone_settings_approved(args) or type(args.incoming_wait) not in (int, float) or
                not 1 <= args.incoming_wait <= 60 or int(args.incoming_wait) != args.incoming_wait):
            raise ValueError("normal phone preparation required")
    elif not browser_user_settings_approved(args) and not all(type(x) in (int, float) and math.isfinite(x) and x > 0
               for x in (args.max_elapsed, args.max_usage_seconds)):
        raise ValueError("live requires positive finite elapsed and cumulative usage limits")
    if not (args.key_stdin or args.key_file):
        raise ValueError("live requires a key on stdin or in an explicitly named protected file")


def read_key(args, stdin):
    if args.key_stdin:
        key = stdin.readline(8193)
    else:
        # Inspect nonregular input before reading it. A FIFO can block open()
        # before fstat rejects it; NONBLOCK has no effect on regular key files.
        fd = os.open(args.key_file, os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(fd, "r", encoding="utf-8") as source:
            info = os.fstat(source.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise ValueError("key file must be an owner-only regular file owned by this user")
            key = source.readline(8193)
    key = key.rstrip("\r\n")
    if not key or len(key) > 8192 or any(not 33 <= ord(c) <= 126 for c in key):
        raise ValueError("invalid key input")
    return key


def run(args, *, connector=None, stdin=None, stop_event=None, observer=None, history_store=None, private_budget=None, managed_stop=None, personal_browser_grant=False, browser_user_operation=False):
    validate(args)  # All required user choices are checked before any socket.
    if not args.live:
        return {"mode": "dry-run", "network_connections": 0, "monetary_cap_guaranteed": False}
    if (private_budget is not None or managed_stop is not None) and args.media != 'incoming':
        raise ValueError('private Responses require incoming media')
    if args.media == "incoming":
        from incoming_trial import run_authorized
        phone_connector = getattr(args, "incoming_authorized_phone_connector", None)
        if getattr(args, "incoming_phone_factory", None) is not None and connector is None and not callable(phone_connector):
            raise ValueError("phone connection reservation required")
        default = OpenAILiveAdapter.connect_authorized
        if getattr(args, "voice_provider", "openai") == "gemini":
            from gemini_live import GeminiLiveAdapter
            default = GeminiLiveAdapter.connect_authorized
        result = run_authorized(args, read_key(args, stdin or sys.stdin),
                                connector or phone_connector or default,
                                stop_event=stop_event, observer=observer, history_store=history_store,
                                private_budget=private_budget, managed_stop=managed_stop,
                                personal_browser_grant=personal_browser_grant, browser_user_operation=browser_user_operation,
                                connector_kind="injected-test" if connector is not None else "authorized-live-request")
        result["connector_kind"] = "injected-test" if connector is not None else "authorized-live-request"
        return result
    if args.media == "sip":
        key = read_key(args, stdin or sys.stdin)
        from trial_media import run_media
        result = run_media(args, key, connector or OpenAILiveAdapter.connect_authorized,
                           stop_event=stop_event, observer=observer)
        result["connector_kind"] = "injected-test" if connector is not None else "authorized-live-request"
        result["real_ai_quality"] = "not-evaluated"
        result["structured_reception"] = "not-connected-client-mode"
        return result
    with wave.open(str(ROOT / "fixtures/speech/caller.wav"), "rb") as source:
        if (source.getnchannels(), source.getsampwidth(), source.getframerate()) != (1, 2, 8000):
            raise ValueError("synthetic caller fixture format")
        pcm = source.readframes(source.getnframes())
    key = read_key(args, stdin or sys.stdin)
    connector = connector or OpenAILiveAdapter.connect_authorized
    start = time.monotonic()
    deadline = start + args.max_elapsed
    # Reserve some of the user's elapsed budget for session.closed.
    reserve = min(1.0, args.max_elapsed / 4)
    media_deadline = deadline - reserve
    ai = None
    watchdog = None
    result = {"mode": "live", "reason": "error", "finalization": "unconfirmed",
              "usage_seconds": None, "output_audio_bytes": 0, "monetary_cap_guaranteed": False,
              "structured_reception": "not-connected-client-mode"}
    try:
        ai = connector(api_key=key, allow_network=True, open_timeout=min(5, max(0.001, media_deadline - time.monotonic())))
        del key
        if hasattr(ai.transport, "abort"):
            watchdog = threading.Timer(max(0, deadline - time.monotonic()), ai.transport.abort)
            watchdog.daemon = True
            watchdog.start()
        if time.monotonic() >= media_deadline:
            result["reason"] = "elapsed-limit"
            return result
        ai.start(model=args.model, voice=args.voice)
        while ai.state == "starting" and time.monotonic() < media_deadline:
            if stop_event is not None and stop_event.is_set():
                result["reason"] = "interrupted"
                return result
            try:
                ai.receive(timeout=max(0.001, min(0.05, media_deadline - time.monotonic())))
            except TimeoutError:
                continue
        if ai.state != "active":
            result["reason"] = "startup-unconfirmed"
            return result
        next_frame = time.monotonic()
        position = 0
        result["reason"] = "elapsed-limit"
        while time.monotonic() < media_deadline:
            if stop_event is not None and stop_event.is_set():
                result["reason"] = "interrupted"
                break
            now = time.monotonic()
            if now >= next_frame:
                frame = pcm[position:position + 320]
                position += len(frame)
                ai.append_audio(frame.ljust(320, b"\0"))
                # No high-speed catch-up if the process was delayed.
                next_frame = max(next_frame + 0.02, time.monotonic() + 0.019)
            try:
                event = ai.receive(timeout=max(0.001, min(next_frame, media_deadline) - time.monotonic()))
            except TimeoutError:
                continue
            if event.kind == "audio":
                result["output_audio_bytes"] += len(event.audio)
            if ai.usage_seconds is not None:
                value = ai.usage_seconds
                if isinstance(value, bool) or not isinstance(value, (float, int)) or not math.isfinite(value) or value < 0:
                    raise ValueError("invalid cumulative usage")
                result["usage_seconds"] = value
                if value >= args.max_usage_seconds:
                    result["reason"] = "usage-limit"
                    break
            if event.kind == "closed":
                result["reason"] = "server-closed"
                break
    except KeyboardInterrupt:
        result["reason"] = "interrupted"
    except Exception:
        # Never print raw transport exceptions, headers, transcripts or keys.
        result["reason"] = "error"
    finally:
        if ai is not None:
            try:
                closed = ai.close(timeout=max(0, deadline - time.monotonic()))
                result["finalization"] = "closed" if closed else "unconfirmed"
                result["usage_seconds"] = ai.usage_seconds
            except Exception:
                try:
                    ai.transport.close()
                except Exception:
                    pass
                result["finalization"] = "unconfirmed"
        if watchdog is not None:
            watchdog.cancel()
            watchdog.join(timeout=1)
        elapsed = time.monotonic() - start
        result["elapsed_seconds"] = round(elapsed, 3)
        result["elapsed_limit_exceeded"] = elapsed > args.max_elapsed
    return result


def main(argv=None, *, connector=None, stdin=None, stop_event=None, observer=None):
    args = parser().parse_args(argv)
    old_term = None
    if threading.current_thread() is threading.main_thread():
        old_term = signal.getsignal(signal.SIGTERM)
        def interrupted(*_):
            raise KeyboardInterrupt
        signal.signal(signal.SIGTERM, interrupted)
    try:
        result = run(args, connector=connector, stdin=stdin, stop_event=stop_event, observer=observer)
    except KeyboardInterrupt:
        print("Trial interrupted before connection.", file=sys.stderr)
        return 130
    except (OSError, ValueError, UnicodeError, wave.Error):
        print("Trial refused before connection: check explicit conditions and protected key input.", file=sys.stderr)
        return 2
    finally:
        if old_term is not None:
            signal.signal(signal.SIGTERM, old_term)
    print("Elapsed/usage stops are not a monetary spending cap.")
    print(json.dumps(result, ensure_ascii=False))
    failed = (result.get("reason") in {"error", "startup-unconfirmed", "startup-fault", "control-fault", "media-fault", "cleanup-unconfirmed"}
              or result.get("finalization") == "unconfirmed"
              or result.get("elapsed_limit_exceeded") is True
              or (not getattr(args, "incoming_conversation_timed", False) and type(result.get("elapsed_seconds")) in (int, float) and
                  args.max_elapsed is not None and result["elapsed_seconds"] > args.max_elapsed)
              or result.get("call_end_reason") in {"end-unconfirmed", "media-fault"}
              or (result.get("media_mode") == "incoming" and not result.get("channel_end_confirmed")))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
