"""Run the scoped engineering host with a persistent journal and device lease.

Default mode does not open hardware. Preflight opens the configured port without invoking Run.
Execution is a separate explicit mode. An unresolved run retains its lease.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import subprocess
from uuid import uuid4

from pcr_mhs.config import configured_target, load_settings
from pcr_mhs.driver.functional_trial import FunctionalTrialService
from pcr_mhs.safety.policy import require_hardware
from pcr_mhs.state.lease import DeviceLease


def now():
    return datetime.now(timezone.utc).isoformat()


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--phase", choices=("offline", "preflight", "run"), default="offline")
    parser.add_argument("--max-seconds", type=int, default=7200)
    parser.add_argument("--confirm", action="store_true", help="Explicitly authorize the selected hardware phase")
    parser.add_argument("--program", type=Path)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    settings = load_settings(root)
    target = configured_target(settings)
    if args.phase != "offline":
        require_hardware(settings, confirmed=args.confirm)
    deployment = FunctionalTrialService(root)._deployment()
    shadow = Path(deployment["shadow"])
    trial = shadow.parent
    executable = root / "integrations/dotnet_bridge/bin/FunctionalTrialHost.exe"
    source = root / "integrations/dotnet_bridge/FunctionalTrialHost.cs"
    output = trial / (args.phase + "-" + uuid4().hex)
    output.mkdir(exist_ok=False)
    program = (args.program or root / "configs/programs/empty-block-no-acquisition.json").resolve()
    command = [str(executable), "--vendor-root", str(shadow), "--report-dir", str(output),
               "--program-json", str(program), "--max-seconds", str(args.max_seconds)]
    if args.phase != "offline":
        command += ["--port", target["port"], "--expected-serial", target["expected_serial"],
                    "--preflight-only" if args.phase == "preflight" else "--execute"]
    lease = DeviceLease(root / "runtime")
    acquired = False
    record = {"phase": args.phase, "created_at": now(), "command": command,
              "executable_sha256": digest(executable), "source_sha256": digest(source),
              "report_dir": str(output), "pid": None, "exit_code": None,
              "device_lease_released": False, "physical_completion_verified": False}
    record_path = output / "invocation.json"

    def save():
        record_path.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")

    try:
        if args.phase != "offline":
            lease.acquire("scoped_functional_trial_" + args.phase)
            acquired = True
        save()
        with (output / "stdout.log").open("w", encoding="utf-8") as stdout, (output / "stderr.log").open("w", encoding="utf-8") as stderr:
            process = subprocess.Popen(command, cwd=shadow / "bin", stdout=stdout, stderr=stderr,
                                       stdin=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
            record["pid"] = process.pid
            save()
            print(json.dumps({"phase": args.phase, "pid": process.pid, "report_dir": str(output)}, ensure_ascii=True), flush=True)
            while True:
                try:
                    record["exit_code"] = process.wait()
                    break
                except KeyboardInterrupt:
                    # The original controller receives the stop request; the process is not killed.
                    (output / "stop.request").write_text("operator_cancel", encoding="ascii")
        events_path = output / "trial.events.jsonl"
        events = [json.loads(line) for line in events_path.read_text(encoding="utf-8").splitlines() if line.strip()] if events_path.exists() else []
        final = next((e["data"] for e in reversed(events) if e["event"] == "trial_result"), None)
        preflight = next((e["data"] for e in reversed(events) if e["event"] == "native_preflight"), None)
        record.update({"finished_at": now(), "trial_result": final, "native_preflight": preflight,
                       "run_invoked": any(e["event"] == "run_invoking" for e in events)})
        record["physical_completion_verified"] = bool(final and final.get("completed_functional_run"))
        if acquired and (args.phase == "preflight" or not record["run_invoked"] or record["physical_completion_verified"]):
            lease.release()
            acquired = False
            record["device_lease_released"] = True
        record["needs_state_review"] = acquired
        save()
        print(json.dumps(record, ensure_ascii=True, indent=2), flush=True)
        return record["exit_code"]
    except BaseException:
        # Once spawned, an exception in the wrapper is not proof of stopped hardware.
        if acquired and record["pid"] is None:
            lease.release()
            record["device_lease_released"] = True
        record["wrapper_exception_at"] = now()
        save()
        raise


if __name__ == "__main__":
    raise SystemExit(main())
