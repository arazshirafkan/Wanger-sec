"""Runs the project's offline unit, behaviour and real-Telethon integration tests.

The behaviour suite uses a fake client for deterministic edge cases. The separate
integration suite uses the installed Telethon package and real TL objects, without
connecting to Telegram or requiring API credentials.
"""
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PY = sys.executable
STEPS = [
    ("pure logic (state, commands, spam detectors ...)", [PY, "-m", "unittest", "discover", "-s", "tests"]),
    ("real Telethon integration (offline TL objects, requests, event builders, client)",
     [PY, "tests/integration/test_real_telethon.py"]),
    ("bot behaviour: roles, activation, forwarding", [PY, "tests/behaviour/test_behaviour.py"]),
    ("bot behaviour: security features", [PY, "tests/behaviour/test_features.py"]),
    ("bot behaviour: publishing, robots, copy mode", [PY, "tests/behaviour/test_publishing.py"]),
    ("bot behaviour: categories, bot admins, help", [PY, "tests/behaviour/test_routes.py"]),
    ("bot behaviour: weekly timers, channel rights", [PY, "tests/behaviour/test_schedule.py"]),
    ("bot behaviour: pressing a robot's buttons", [PY, "tests/behaviour/test_press.py"]),
    ("bot behaviour: smart forwarding (repeats, skip words, gap)", [PY, "tests/behaviour/test_smartdedup.py"]),
    ("bot behaviour: «پر کردن» (filling a channel with old content)", [PY, "tests/behaviour/test_fill.py"]),
    ("bot behaviour: the «group admins» switch (!مدیران)", [PY, "tests/behaviour/test_gadmins.py"]),
    ("bot-admin claim codes: private-only and exposed-code revocation", [PY, "tests/behaviour/test_claim.py"]),
    ("bounded router and press queues under backpressure", [PY, "tests/behaviour/test_queue_backpressure.py"]),
    ("background task supervision and failure logging", [PY, "tests/behaviour/test_task_supervision.py"]),
    ("bot behaviour: version 6 delivery (queues, hold, quiet hours, digest, copies, catching up ...)",
     [PY, "tests/behaviour/test_delivery.py"]),
    ("bot behaviour: version 6 commands (/set /srcset /dstset /mute)", [PY, "tests/behaviour/test_control.py"]),
    ("bot behaviour: version 6 looking tools (/why /stats /check /daily /backup /restore)",
     [PY, "tests/behaviour/test_insight.py"]),
    ("start-up smoke test", [PY, "tests/behaviour/smoke.py"]),
]


def main() -> int:
    failed = 0
    for name, cmd in STEPS:
        done = subprocess.run(cmd, cwd=HERE, capture_output=True, text=True)
        output = (done.stdout + done.stderr).strip().splitlines()
        summary = next((ln for ln in reversed(output) if ln.startswith(("OK", "FAILED", "ok:"))), "")
        if done.returncode == 0:
            print(f"  ok      {name}  {summary}")
        else:
            failed += 1
            print(f"  FAILED  {name}")
            print("\n".join("      " + ln for ln in output[-25:]))
    print("\nall tests passed" if not failed else f"\n{failed} group(s) of tests FAILED")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
