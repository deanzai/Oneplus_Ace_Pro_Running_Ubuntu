#!/usr/bin/env python3
"""Ace Pro unified dual-mode (NAS / Battery) power, thermal, Wi-Fi & s2idle daemon.

Modes (configured via /etc/acepro-power-mode.conf: MODE=auto|nas|battery):
- PCIe baseline (both nas and battery):
  - 0000:00:00.0 & 0000:01:00.0 power/control=on;
    l1_aspm=1, l1_1_aspm=0, l1_1_pcipm=0 (prevents WCN6855 SDES Link Down).
- Wi-Fi 802.11 power_save:
  - nas + screen ON: power_save=off (zero-jitter interactive).
  - nas + screen OFF & battery (screen ON/OFF): traffic-driven hysteresis
    (> 64 KB/s for 2s -> power_save=off; < 8 KB/s for 30s -> power_save=on).
- nas (default when AC/USB/WLS online in auto):
  - Never enters s2idle.
  - CPU managed solely by 70% sweet-spot + 3-tier thermal hysteresis regardless of screen state.
- battery (default when unplugged in auto):
  - Stage 1 (screen off): caps CPU to min(thermal_tier, 1056000/633600/787200), uclamp_max=200.
  - Stage 2 (screen off > 180s & net <= 4096 B/s): enters kernel s2idle (freeze) + WoWLAN.
"""

import os
import subprocess
import time
import gi

gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib

CONF_PATH = "/etc/acepro-power-mode.conf"
VALID_MODES = ("auto", "nas", "battery")

IDLE_TIMEOUT_SEC = 180.0
POST_WAKE_COOLDOWN_SEC = 45.0
NET_WAKE_GRACE_SEC = 15.0
POLL_INTERVAL_SEC = 1
THERMAL_POLL_SEC = 5.0
BOOT_GRACE_SEC = 30.0
WAKE_UNCLAMP_SEC = 5.0
IW_TIMEOUT_SEC = 2
NET_BUSY_BYTES_PER_SEC = 4096.0
WIFI_BOOST_BYTES_PER_SEC = 65536.0
WIFI_IDLE_BYTES_PER_SEC = 8192.0
WIFI_BOOST_HOLD_SEC = 2.0
WIFI_IDLE_HOLD_SEC = 30.0

DPMS_PATH = "/sys/class/drm/card1-DSI-1/dpms"
BL_POWER_PATH = "/sys/class/backlight/ae94000.dsi.0/bl_power"
USB_ONLINE_PATH = "/sys/class/power_supply/qcom-battmgr-usb/online"
WLS_ONLINE_PATH = "/sys/class/power_supply/qcom-battmgr-wls/online"
RX_BYTES_PATH = "/sys/class/net/wlp1s0/statistics/rx_bytes"
TX_BYTES_PATH = "/sys/class/net/wlp1s0/statistics/tx_bytes"
WLP1S0_ADDR_PATH = "/sys/class/net/wlp1s0/address"
WLP1S0_OPERSTATE_PATH = "/sys/class/net/wlp1s0/operstate"
ROOT_PORT_WAKEUP_PATH = "/sys/bus/pci/devices/0000:00:00.0/power/wakeup"
PCIE_WAKEUP_PATH = "/sys/bus/pci/devices/0000:01:00.0/power/wakeup"
ROOT_PORT_PM_PATH = "/sys/bus/pci/devices/0000:00:00.0/power/control"
PCIE_PM_PATH = "/sys/bus/pci/devices/0000:01:00.0/power/control"
L1_ASPM_PATH = "/sys/bus/pci/devices/0000:01:00.0/link/l1_aspm"
L1_1_ASPM_PATH = "/sys/bus/pci/devices/0000:01:00.0/link/l1_1_aspm"
L1_1_PCIPM_PATH = "/sys/bus/pci/devices/0000:01:00.0/link/l1_1_pcipm"

THERMAL_CAPS = {
    0: (1440000, 1881600, 2246400),
    1: (1056000, 1324800, 1536000),
    2: (806400, 998400, 1036800),
}
BATTERY_STAGE1_CAPS = (1056000, 633600, 787200)


def read_sysfs(path, default=""):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return f.read().strip()
    except (OSError, TypeError, ValueError):
        return default


def write_sysfs(path, value):
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write(str(value) + "\n")
        return True
    except (OSError, TypeError, ValueError):
        return False


def find_thermal_zone(target):
    base = "/sys/class/thermal"
    try:
        for entry in sorted(os.listdir(base)):
            if not entry.startswith("thermal_zone"):
                continue
            if read_sysfs(os.path.join(base, entry, "type")) == target:
                return os.path.join(base, entry, "temp")
    except OSError:
        pass
    return ""


def read_mode_config():
    for line in read_sysfs(CONF_PATH).splitlines():
        line = line.strip()
        if line.startswith("MODE="):
            val = line.split("=", 1)[1].strip().lower()
            if val in VALID_MODES:
                return val
    return "auto"


def is_screen_off():
    dpms = read_sysfs(DPMS_PATH)
    bl = read_sysfs(BL_POWER_PATH)
    return dpms == "Off" or bl == "4"


def is_external_power_online(upower_proxy):
    usb = read_sysfs(USB_ONLINE_PATH, "0")
    wls = read_sysfs(WLS_ONLINE_PATH, "0")
    if usb != "0" or wls != "0":
        return True
    try:
        v = upower_proxy.get_cached_property("OnBattery")
        if v is not None and not v.unpack():
            return True
    except Exception:
        pass
    return False


def read_net_bytes():
    try:
        rx = int(read_sysfs(RX_BYTES_PATH, "0"))
        tx = int(read_sysfs(TX_BYTES_PATH, "0"))
        return rx + tx
    except ValueError:
        return 0


def read_uptime_sec():
    try:
        with open("/proc/uptime", "r", encoding="utf-8") as f:
            return float(f.read().split()[0])
    except (OSError, ValueError, IndexError):
        return BOOT_GRACE_SEC


def read_irq_total(name):
    total = 0
    try:
        with open("/proc/interrupts", "r", encoding="utf-8") as f:
            for line in f:
                if name in line:
                    parts = line.split()
                    for tok in parts[1:]:
                        if tok.isdigit():
                            total += int(tok)
                        else:
                            break
    except OSError:
        pass
    return total


def set_phoc_power_save_mode(mode):
    try:
        subprocess.run(
            [
                "sudo",
                "-u",
                "acepro",
                "DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1001/bus",
                "gdbus",
                "call",
                "--session",
                "--dest",
                "org.gnome.Mutter.DisplayConfig",
                "--object-path",
                "/org/gnome/Mutter/DisplayConfig",
                "--method",
                "org.freedesktop.DBus.Properties.Set",
                "org.gnome.Mutter.DisplayConfig",
                "PowerSaveMode",
                f"<int32 {int(mode)}>",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=3,
            check=False,
        )
    except Exception:
        pass


def get_wlp1s0_phy():
    phy = read_sysfs("/sys/class/net/wlp1s0/phy80211/name")
    if phy:
        return phy
    try:
        out = subprocess.check_output(
            ["iw", "dev", "wlp1s0", "info"],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=IW_TIMEOUT_SEC,
        )
        for line in out.splitlines():
            parts = line.strip().split()
            if len(parts) >= 2 and parts[0] == "wiphy":
                return f"phy{parts[1]}"
    except (subprocess.TimeoutExpired, subprocess.SubprocessError, OSError):
        pass
    return "phy0"


def configure_wowlan_live():
    mac = read_sysfs(WLP1S0_ADDR_PATH)
    phy = get_wlp1s0_phy()
    if mac and phy:
        try:
            subprocess.run(
                [
                    "iw",
                    phy,
                    "wowlan",
                    "enable",
                    "disconnect",
                    "magic-packet",
                    "gtk-rekey-failure",
                    "patterns",
                    f"{mac}:-:-:-:-:-:-:08:00",
                    f"{mac}:-:-:-:-:-:-:86:dd",
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=IW_TIMEOUT_SEC,
                check=False,
            )
        except (subprocess.TimeoutExpired, OSError):
            pass
    write_sysfs(ROOT_PORT_WAKEUP_PATH, "enabled")
    write_sysfs(PCIE_WAKEUP_PATH, "enabled")


def ensure_cpu_online_and_governor():
    write_sysfs("/sys/devices/system/cpu/cpu7/online", "1")
    for p, min_f in ((0, 307200), (4, 633600), (7, 787200)):
        base = f"/sys/devices/system/cpu/cpufreq/policy{p}"
        write_sysfs(f"{base}/scaling_governor", "schedutil")
        write_sysfs(f"{base}/scaling_min_freq", str(min_f))


def apply_pcie_baseline_policy():
    write_sysfs(ROOT_PORT_PM_PATH, "on")
    write_sysfs(PCIE_PM_PATH, "on")
    write_sysfs(L1_1_ASPM_PATH, "0")
    write_sysfs(L1_1_PCIPM_PATH, "0")
    write_sysfs(L1_ASPM_PATH, "1")
    print(
        "[acepro-idle-suspend] PCIe baseline policy APPLIED "
        "(pm=on, l1_aspm=1, l1_1=0)",
        flush=True,
    )


def apply_wifi_power_save(enable_powersave, reason=""):
    if read_sysfs(WLP1S0_OPERSTATE_PATH) != "up":
        return False
    mode_str = "on" if enable_powersave else "off"
    try:
        res = subprocess.run(
            ["iw", "dev", "wlp1s0", "set", "power_save", mode_str],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=IW_TIMEOUT_SEC,
            check=False,
        )
        if res.returncode == 0:
            print(
                f"[acepro-idle-suspend] Wi-Fi power_save APPLIED "
                f"(power_save={mode_str}, reason={reason})",
                flush=True,
            )
            return True
    except (subprocess.TimeoutExpired, OSError):
        pass
    return False


def apply_cpu_profile(effective_mode, screen_off, thermal_tier):
    t0, t4, t7 = THERMAL_CAPS.get(thermal_tier, THERMAL_CAPS[0])
    if effective_mode == "battery" and screen_off:
        p0 = min(t0, BATTERY_STAGE1_CAPS[0])
        p4 = min(t4, BATTERY_STAGE1_CAPS[1])
        p7 = min(t7, BATTERY_STAGE1_CAPS[2])
        uclamp_max = "200"
        rl0, rl4, rl7 = "10000", "20000", "20000"
        dirty = "1500"
    else:
        p0, p4, p7 = t0, t4, t7
        uclamp_max = "1024"
        rl0, rl4, rl7 = "1000", "1000", "1000"
        dirty = "500"

    write_sysfs("/proc/sys/kernel/sched_util_clamp_min", "0")
    write_sysfs("/proc/sys/kernel/sched_util_clamp_max", uclamp_max)
    write_sysfs("/sys/devices/system/cpu/cpufreq/policy0/scaling_max_freq", str(p0))
    write_sysfs("/sys/devices/system/cpu/cpufreq/policy4/scaling_max_freq", str(p4))
    write_sysfs("/sys/devices/system/cpu/cpufreq/policy7/scaling_max_freq", str(p7))
    write_sysfs("/sys/devices/system/cpu/cpufreq/policy0/schedutil/rate_limit_us", rl0)
    write_sysfs("/sys/devices/system/cpu/cpufreq/policy4/schedutil/rate_limit_us", rl4)
    write_sysfs("/sys/devices/system/cpu/cpufreq/policy7/schedutil/rate_limit_us", rl7)
    write_sysfs("/proc/sys/vm/dirty_writeback_centisecs", dirty)
    print(
        f"[acepro-idle-suspend] CPU profile APPLIED "
        f"(mode={effective_mode}, screen_off={screen_off}, tier={thermal_tier}, "
        f"caps={p0}/{p4}/{p7}, uclamp_max={uclamp_max})",
        flush=True,
    )


def has_sleep_block_inhibitor(login1_proxy):
    try:
        res = login1_proxy.call_sync(
            "ListInhibitors", None, Gio.DBusCallFlags.NONE, -1, None
        )
        for what, who, why, mode, uid, pid in res.unpack()[0]:
            if mode == "block" and "sleep" in what.split(":"):
                return True, f"{who} ({why})"
    except Exception as e:
        print(f"[acepro-idle-suspend] ListInhibitors error: {e}", flush=True)
    return False, None


class IdleSuspendDaemon:
    def __init__(self):
        self.bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
        self.login1 = Gio.DBusProxy.new_sync(
            self.bus,
            Gio.DBusProxyFlags.NONE,
            None,
            "org.freedesktop.login1",
            "/org/freedesktop/login1",
            "org.freedesktop.login1.Manager",
            None,
        )
        self.upower = Gio.DBusProxy.new_sync(
            self.bus,
            Gio.DBusProxyFlags.NONE,
            None,
            "org.freedesktop.UPower",
            "/org/freedesktop/UPower",
            "org.freedesktop.UPower",
            None,
        )
        self.batt_temp_file = find_thermal_zone("qcom-battmgr-bat")
        self.soc_temp_file = (
            find_thermal_zone("cpuss0-thermal")
            or find_thermal_zone("cpu7-top-thermal")
        )
        self.thermal_tier = 0
        self.last_thermal_poll = 0.0

        self.conf_mtime = 0.0
        self.mode_cfg = read_mode_config()
        try:
            self.conf_mtime = os.path.getmtime(CONF_PATH)
        except OSError:
            pass

        self.idle_start = None
        self.cooldown_until = time.monotonic() + POST_WAKE_COOLDOWN_SEC
        self.wake_unclamp_until = 0.0
        self.prev_on_battery = not is_external_power_online(self.upower)
        self.effective_mode = (
            ("battery" if self.prev_on_battery else "nas")
            if self.mode_cfg == "auto"
            else self.mode_cfg
        )
        self.suspend_in_progress = False
        self.last_net_bytes = read_net_bytes()
        self.last_net_time = time.monotonic()
        self.pre_sleep_wake_irq = 0
        self.pre_sleep_pwr_irq = 0

        ensure_cpu_online_and_governor()
        self.login1.connect("g-signal", self.on_login1_signal)
        if read_uptime_sec() < BOOT_GRACE_SEC or not is_screen_off():
            self.prev_screen_off = False
        else:
            self.prev_screen_off = True

        apply_pcie_baseline_policy()
        self.wifi_powersave = not (self.effective_mode == "nas" and not self.prev_screen_off)
        self.wifi_applied_state = None
        self.prev_wifi_up = (read_sysfs(WLP1S0_OPERSTATE_PATH) == "up")
        self.wifi_high_since = None
        self.wifi_low_since = None
        if self.prev_wifi_up and apply_wifi_power_save(self.wifi_powersave, reason="startup"):
            self.wifi_applied_state = self.wifi_powersave
        apply_cpu_profile(self.effective_mode, self.prev_screen_off, self.thermal_tier)
        print(
            f"[acepro-idle-suspend] Started (cfg={self.mode_cfg}, effective={self.effective_mode}, "
            f"on_battery={self.prev_on_battery}, timeout={IDLE_TIMEOUT_SEC:.0f}s)",
            flush=True,
        )

    def refresh_mode_config(self):
        try:
            mt = os.path.getmtime(CONF_PATH)
        except OSError:
            mt = 0.0
        if mt != self.conf_mtime:
            self.conf_mtime = mt
            new_cfg = read_mode_config()
            if new_cfg != self.mode_cfg:
                print(
                    f"[acepro-idle-suspend] Config mode changed: {self.mode_cfg} -> {new_cfg}",
                    flush=True,
                )
                self.mode_cfg = new_cfg

    def update_thermal_tier(self, now):
        if now - self.last_thermal_poll < THERMAL_POLL_SEC:
            return False
        self.last_thermal_poll = now
        try:
            batt = int(read_sysfs(self.batt_temp_file, "0") or 0) if self.batt_temp_file else 0
        except ValueError:
            batt = 0
        try:
            soc = int(read_sysfs(self.soc_temp_file, "0") or 0) if self.soc_temp_file else 0
        except ValueError:
            soc = 0

        new_tier = self.thermal_tier
        if self.thermal_tier == 0:
            if batt >= 40000 or soc >= 72000:
                new_tier = 1
        elif self.thermal_tier == 1:
            if batt >= 43000 or soc >= 82000:
                new_tier = 2
            elif batt <= 37000 and soc <= 62000:
                new_tier = 0
        elif self.thermal_tier == 2:
            if batt <= 40000 and soc <= 72000:
                new_tier = 1

        if new_tier != self.thermal_tier:
            print(
                f"[acepro-idle-suspend] Thermal tier {self.thermal_tier} -> {new_tier} "
                f"(batt={batt/1000.0:.1f}C, soc={soc/1000.0:.1f}C)",
                flush=True,
            )
            self.thermal_tier = new_tier
            return True
        return False

    def on_login1_signal(self, proxy, sender, signal_name, params):
        if signal_name != "PrepareForSleep":
            return
        active = params.unpack()[0]
        now = time.monotonic()
        if active:
            self.suspend_in_progress = True
            self.idle_start = None
            self.pre_sleep_wake_irq = read_irq_total("ath11k_wake")
            self.pre_sleep_pwr_irq = read_irq_total("pmic_pwrkey")
        else:
            self.suspend_in_progress = False
            self.idle_start = None
            self.cooldown_until = now + POST_WAKE_COOLDOWN_SEC
            self.last_net_bytes = read_net_bytes()
            self.last_net_time = now

    def enter_connected_s2idle(self):
        blocked, blocker = has_sleep_block_inhibitor(self.login1)
        if blocked:
            print(
                f"[acepro-idle-suspend] Sleep blocked by inhibitor: {blocker}; skipping",
                flush=True,
            )
            self.idle_start = time.monotonic() - (IDLE_TIMEOUT_SEC - 30.0)
            return

        configure_wowlan_live()

        pre_pme = read_irq_total("PCIe PME")
        pre_wake = read_irq_total("ath11k_wake")
        pre_mhi = read_irq_total("mhi")
        pre_pwr = read_irq_total("pmic_pwrkey")
        pre_resin = read_irq_total("pmic_resin")
        pre_gpiokeys = read_irq_total("gpio-keys")

        wc = read_sysfs("/sys/power/wakeup_count")
        if not wc or not write_sysfs("/sys/power/wakeup_count", wc):
            print("[acepro-idle-suspend] wakeup_count race detected; deferring freeze", flush=True)
            return

        print(
            f"[acepro-idle-suspend] Entering kernel s2idle (freeze) "
            f"[pcie_pme={pre_pme}, ath11k_wake={pre_wake}, mhi={pre_mhi}, pmic_pwrkey={pre_pwr}]",
            flush=True,
        )
        self.suspend_in_progress = True
        self.idle_start = None
        ok = write_sysfs("/sys/power/state", "freeze")
        self.suspend_in_progress = False

        now = time.monotonic()
        self.last_net_bytes = read_net_bytes()
        self.last_net_time = now

        post_pme = read_irq_total("PCIe PME")
        post_wake = read_irq_total("ath11k_wake")
        post_mhi = read_irq_total("mhi")
        post_pwr = read_irq_total("pmic_pwrkey")
        post_resin = read_irq_total("pmic_resin")
        post_gpiokeys = read_irq_total("gpio-keys")
        pme_delta = post_pme - pre_pme
        wake_delta = post_wake - pre_wake
        mhi_delta = post_mhi - pre_mhi
        pwr_delta = post_pwr - pre_pwr
        user_wake_delta = pwr_delta + (post_resin - pre_resin) + (post_gpiokeys - pre_gpiokeys)

        apply_pcie_baseline_policy()
        self.wifi_applied_state = None
        self.wifi_high_since = None
        self.wifi_low_since = None

        if not ok:
            print("[acepro-idle-suspend] freeze write aborted/failed; cooling down", flush=True)
            self.cooldown_until = now + NET_WAKE_GRACE_SEC
            return

        if user_wake_delta == 0 and is_screen_off():
            set_phoc_power_save_mode(3)
            self.prev_screen_off = True
            self.wifi_powersave = True
            if apply_wifi_power_save(True, reason="s2idle-silent-wake"):
                self.wifi_applied_state = True
            apply_cpu_profile(self.effective_mode, True, self.thermal_tier)
            self.cooldown_until = now + NET_WAKE_GRACE_SEC
            print(
                f"[acepro-idle-suspend] Silent wake from freeze "
                f"(pcie_pme +{pme_delta}, ath11k_wake +{wake_delta}, mhi +{mhi_delta}, user_wake +0); "
                f"kept PowerSaveMode=3 & Stage 1, grace={NET_WAKE_GRACE_SEC:.0f}s",
                flush=True,
            )
        else:
            self.prev_screen_off = False
            self.wifi_powersave = (self.effective_mode != "nas")
            if apply_wifi_power_save(self.wifi_powersave, reason="s2idle-user-wake"):
                self.wifi_applied_state = self.wifi_powersave
            apply_cpu_profile(self.effective_mode, False, self.thermal_tier)
            self.wake_unclamp_until = now + WAKE_UNCLAMP_SEC
            self.cooldown_until = now + POST_WAKE_COOLDOWN_SEC
            print(
                f"[acepro-idle-suspend] User/screen wake from freeze "
                f"(pcie_pme +{pme_delta}, ath11k_wake +{wake_delta}, mhi +{mhi_delta}, user_wake +{user_wake_delta}); "
                f"unclamped Stage 1 ({WAKE_UNCLAMP_SEC:.0f}s), cooldown={POST_WAKE_COOLDOWN_SEC:.0f}s",
                flush=True,
            )

    def update_wifi_power_save(self, now, net_rate):
        wifi_up = (read_sysfs(WLP1S0_OPERSTATE_PATH) == "up")
        if not wifi_up:
            if self.prev_wifi_up:
                print("[acepro-idle-suspend] Wi-Fi link down; pausing power_save sync", flush=True)
            self.prev_wifi_up = False
            self.wifi_applied_state = None
            self.wifi_high_since = None
            self.wifi_low_since = None
            return

        if not self.prev_wifi_up:
            self.prev_wifi_up = True
            self.wifi_applied_state = None

        reason = ""
        if self.effective_mode == "nas" and not self.prev_screen_off:
            target_ps = False
            self.wifi_high_since = None
            self.wifi_low_since = None
            reason = "nas-screen-on"
        elif self.wifi_powersave:
            if net_rate > WIFI_BOOST_BYTES_PER_SEC:
                if self.wifi_high_since is None:
                    self.wifi_high_since = now
                if now - self.wifi_high_since >= WIFI_BOOST_HOLD_SEC:
                    target_ps = False
                    self.wifi_high_since = None
                    self.wifi_low_since = None
                    reason = f"traffic-boost({net_rate:.0f}B/s)"
                else:
                    target_ps = True
            else:
                self.wifi_high_since = None
                target_ps = True
        else:
            if net_rate < WIFI_IDLE_BYTES_PER_SEC:
                if self.wifi_low_since is None:
                    self.wifi_low_since = now
                if now - self.wifi_low_since >= WIFI_IDLE_HOLD_SEC:
                    target_ps = True
                    self.wifi_low_since = None
                    self.wifi_high_since = None
                    reason = f"traffic-idle({net_rate:.0f}B/s)"
                else:
                    target_ps = False
            else:
                self.wifi_low_since = None
                target_ps = False

        self.wifi_powersave = target_ps
        if self.wifi_applied_state != self.wifi_powersave:
            if apply_wifi_power_save(self.wifi_powersave, reason=reason or "sync"):
                self.wifi_applied_state = self.wifi_powersave

    def tick(self):
        now = time.monotonic()
        if self.suspend_in_progress:
            return True

        self.refresh_mode_config()
        thermal_changed = self.update_thermal_tier(now)

        cur_bytes = read_net_bytes()
        dt = max(now - self.last_net_time, 0.1)
        net_rate = max(0.0, (cur_bytes - self.last_net_bytes) / dt)
        self.last_net_bytes = cur_bytes
        self.last_net_time = now

        on_battery = not is_external_power_online(self.upower)
        if on_battery != self.prev_on_battery:
            print(f"[acepro-idle-suspend] Power state changed: on_battery={on_battery}", flush=True)
            self.prev_on_battery = on_battery
            self.idle_start = None

        new_effective = (
            ("battery" if on_battery else "nas")
            if self.mode_cfg == "auto"
            else self.mode_cfg
        )
        mode_changed = new_effective != self.effective_mode
        if mode_changed:
            print(
                f"[acepro-idle-suspend] Effective mode: {self.effective_mode} -> {new_effective}",
                flush=True,
            )
            self.effective_mode = new_effective
            self.idle_start = None
            apply_pcie_baseline_policy()

        effective_screen_off = False if now < self.wake_unclamp_until else is_screen_off()
        screen_changed = effective_screen_off != self.prev_screen_off
        if screen_changed:
            self.prev_screen_off = effective_screen_off
            if not effective_screen_off:
                self.idle_start = None
                self.cooldown_until = max(self.cooldown_until, now + POST_WAKE_COOLDOWN_SEC)
                print(
                    f"[acepro-idle-suspend] Screen turned ON; reset idle timer "
                    f"(cooldown={POST_WAKE_COOLDOWN_SEC:.0f}s)",
                    flush=True,
                )
            else:
                print("[acepro-idle-suspend] Screen turned OFF", flush=True)

        if mode_changed or screen_changed or thermal_changed:
            apply_cpu_profile(self.effective_mode, self.prev_screen_off, self.thermal_tier)

        self.update_wifi_power_save(now, net_rate)

        if read_uptime_sec() < BOOT_GRACE_SEC:
            self.idle_start = None
            return True

        if self.effective_mode != "battery" or not self.prev_screen_off:
            self.idle_start = None
            return True

        if net_rate > NET_BUSY_BYTES_PER_SEC:
            if self.idle_start is not None:
                print(
                    f"[acepro-idle-suspend] Traffic {net_rate:.0f} B/s > {NET_BUSY_BYTES_PER_SEC:.0f} B/s; "
                    f"deferring s2idle",
                    flush=True,
                )
            self.idle_start = None
            return True

        if now < self.cooldown_until:
            self.idle_start = None
            return True

        if self.idle_start is None:
            self.idle_start = now
            print(
                f"[acepro-idle-suspend] Battery idle timer started ({IDLE_TIMEOUT_SEC:.0f}s)",
                flush=True,
            )
            return True

        if now - self.idle_start >= IDLE_TIMEOUT_SEC:
            self.enter_connected_s2idle()

        return True


def main():
    daemon = IdleSuspendDaemon()
    GLib.timeout_add_seconds(POLL_INTERVAL_SEC, daemon.tick)
    loop = GLib.MainLoop()
    loop.run()


if __name__ == "__main__":
    main()
