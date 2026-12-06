#!/usr/bin/env python3
"""Smart charge control & hardware bypass daemon for OnePlus Ace Pro."""

import json
import os
import re
import signal
import sys
import time

CONF_PATH = "/etc/acepro-charge-ctrl.conf"
BAT_DIR = "/sys/class/power_supply/qcom-battmgr-bat"
USB_DIR = "/sys/class/power_supply/qcom-battmgr-usb"

DEFAULT_CONF = {
    "enabled": True,
    "stop_soc": 80,
    "resume_soc": 75,
    "mode": "bypass",
    "manual_bypass": False,
    "temp_stop_c": 42.0,
    "temp_resume_c": 38.0,
    "min_safe_soc": 15,
    "poll_interval_sec": 5,
}

running = True
reload_requested = True


def handle_sigterm(signum, frame):
    global running
    running = False


def handle_sighup(signum, frame):
    global reload_requested
    reload_requested = True


signal.signal(signal.SIGTERM, handle_sigterm)
signal.signal(signal.SIGINT, handle_sigterm)
signal.signal(signal.SIGHUP, handle_sighup)


def read_sysfs(path):
    with open(path, "r") as f:
        return f.read().strip()


def write_sysfs(path, value):
    with open(path, "w") as f:
        f.write(value + "\n")


def get_current_behaviour():
    raw = read_sysfs(os.path.join(BAT_DIR, "charge_behaviour"))
    m = re.search(r"\[([^\]]+)\]", raw)
    return m.group(1) if m else raw.split()[0]


def load_config():
    cfg = dict(DEFAULT_CONF)
    try:
        with open(CONF_PATH, "r") as f:
            data = json.load(f)
        if isinstance(data, dict):
            cfg.update(data)
    except Exception as e:
        print(f"[acepro-charge-ctrl] config load error ({e}), using defaults", flush=True)
    return cfg


def main():
    global reload_requested
    cfg = load_config()
    last_mtime = 0.0
    soc_stopped = False
    thermal_paused = False
    last_desired = None

    print("[acepro-charge-ctrl] Started", flush=True)

    while running:
        try:
            mtime = os.path.getmtime(CONF_PATH)
        except OSError:
            mtime = 0.0

        if reload_requested or mtime != last_mtime:
            cfg = load_config()
            last_mtime = mtime
            reload_requested = False

        try:
            online = int(read_sysfs(os.path.join(USB_DIR, "online")))
            cap = int(read_sysfs(os.path.join(BAT_DIR, "capacity")))
            temp_c = int(read_sysfs(os.path.join(BAT_DIR, "temp"))) / 10.0
            cur_beh = get_current_behaviour()
        except Exception as e:
            print(f"[acepro-charge-ctrl] sysfs read error: {e}", flush=True)
            time.sleep(max(1, int(cfg.get("poll_interval_sec", 5))))
            continue

        enabled = bool(cfg.get("enabled", True))
        stop_soc = int(cfg.get("stop_soc", 80))
        resume_soc = int(cfg.get("resume_soc", 75))
        mode = cfg.get("mode", "bypass")
        manual_bypass = bool(cfg.get("manual_bypass", False))
        temp_stop = float(cfg.get("temp_stop_c", 42.0))
        temp_resume = float(cfg.get("temp_resume_c", 38.0))
        min_safe = int(cfg.get("min_safe_soc", 15))

        if online == 0:
            soc_stopped = False
            thermal_paused = False
            desired = "auto"
        elif not enabled:
            soc_stopped = False
            thermal_paused = False
            desired = "inhibit-charge" if manual_bypass else "auto"
        else:
            if temp_c >= temp_stop:
                thermal_paused = True
            elif temp_c <= temp_resume:
                thermal_paused = False

            if cap >= stop_soc:
                soc_stopped = True
            elif cap <= resume_soc:
                soc_stopped = False

            if cap <= min_safe and temp_c < 48.0:
                desired = "auto"
            elif thermal_paused or manual_bypass:
                desired = "inhibit-charge"
            elif soc_stopped:
                desired = "force-discharge" if mode == "discharge" else "inhibit-charge"
            else:
                desired = "auto"

        if desired != cur_beh:
            try:
                write_sysfs(os.path.join(BAT_DIR, "charge_behaviour"), desired)
                if desired != last_desired:
                    print(
                        f"[acepro-charge-ctrl] {cur_beh} -> {desired} "
                        f"(soc={cap}%, temp={temp_c:.1f}C, online={online}, "
                        f"manual_bypass={manual_bypass})",
                        flush=True,
                    )
                    last_desired = desired
            except Exception as e:
                print(f"[acepro-charge-ctrl] failed to set {desired}: {e}", flush=True)

        interval = max(1, int(cfg.get("poll_interval_sec", 5)))
        for _ in range(interval * 2):
            if not running or reload_requested:
                break
            time.sleep(0.5)

    try:
        if get_current_behaviour() != "auto":
            write_sysfs(os.path.join(BAT_DIR, "charge_behaviour"), "auto")
            print("[acepro-charge-ctrl] Restored charge_behaviour=auto on exit", flush=True)
    except Exception:
        pass


if __name__ == "__main__":
    main()
