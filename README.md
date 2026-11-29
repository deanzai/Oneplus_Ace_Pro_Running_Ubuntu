# OnePlus Ace Pro (PGP110 / ovaltine) Mainline Linux (Ubuntu / Phosh) Test Port

> [!CAUTION]
> **⚠️ 仅限测试与研究使用，禁止用于正式生产环境（FOR TESTING & RESEARCH ONLY — NOT FOR PRODUCTION USE）**  
> 本仓库整理自一加 Ace Pro (SM8475 / `ovaltine`) 主线 Linux `7.3.0-rc4` 移植实验（P3.17 基线），包含内核配置、设备树、增量补丁、用户态 systemd/udev/显示脚本及工程文档。刷写内核与模块存在变砖风险，操作前请务必保留原厂分区与 Slot `_b` 备份。

---

## 1. 已处理 / 已完成模块清单 (P3.17)

- **UFS 3.1 存储**：`ufs_qcom` + `qcom-qmp-ufs-phy`（已修复时钟引用持续累加）。
- **显示与多刷新率 (DSI / DPU1)**：BOE RM692E5 `1080x2412` @ 60Hz / 90Hz / 120Hz，DSC 1.2，DSI PHY AHB `prepare` 生命周期修复（`dispcc` 熄屏收敛至 `suspended`）。
- **触控 (Synaptics S3910)**：`synaptics_tcm` SPI 驱动，已修复 S2R (`deep` / `s2idle`) 唤醒后异步 `REPORT_IDENTIFY` 覆盖 128 字节 `touch_config` 的问题。
- **GPU / GMU 加速 (Adreno 730)**：`msm` + `a6xx_gpu`（OpenGL 4.6 / ES 3.2 Freedreno 730, Vulkan 1.4 Turnip 730），已修复 `a6xx_hfi_irq` 掩码清除与内存序缺陷，**P3.17** 替换为完整的 13 档 SM8475 OPP（`220..900 MHz`），实测 900 MHz 满载与空闲 `off-0` 收敛。
- **VPU2.0 硬件视频解码 (`qcom-iris`)**：**P3.17** 启用 `aa00000.video-codec`（`dma-coherent`、`SLAVE_EBI1`、`RPMHPD_MXC`）并补齐 SM8450/SM8475 HFI Gen2 v1 解码修复，实测 1080p H.264/HEVC/VP9 硬件解码及空闲 `off-0` 收敛通过（`/dev/video1` 编码触发 TZ 复位，已暂时屏蔽）。
- **S2R 休眠唤醒与两段式熄屏 Connected Standby (`deep` & `s2idle`)**：`systemctl suspend` 下 3 轮 `deep` + 1 轮 `s2idle` 验证通过；配合 P3.13/P3.15 `acepro-idle-suspend.service` 实现两段式控制——Stage 1 熄屏立即进入 EAS 节电模式（`wlp1s0 power_save on`、`uclamp_max=200`、三簇 `scaling_max_freq` 限频 `1056000/633600/787200`，亮屏恢复），Stage 2 仅电池供电下持续空闲 180s 进入 `s2idle` Connected Standby（`> 4096 B/s` 流量退让顺延，静默唤醒保持 `PowerSaveMode=3` 并带 15s 宽限期）。
- **Wi-Fi 6E / 蓝牙 5.2**：WCN6855 (`ath11k_pci` + `hci_uart`)，P3.15 完成 `s2idle` WoWLAN Connected Standby 保活与来包自动唤醒（GICv3-ITS `IRQCHIP_SKIP_SET_WAKE`、`pcie-qcom` `keep_min_opp_s2idle`、`D3hot + MHI M3 + PCIe PME`、`acepro-wowlan`）；**P3.16** 移除 `acepro-pcie-aspm.service`（`performance` 规避），改由内核原生启用 **PCIe ASPM L1 + L1.1** 并屏蔽触发 `AER SDES` 的 **L1.2**（`disable_l1_2=true`），启用 **`pmk8350_rtc` (`rtc0`) 硬件 wakealarm**（`CONFIG_RTC_DRV_PM8XXX=y`），并采用原厂 `regdb.bin`。
- **USB 2.0 (Gadget & Host)**：OnePlus Ace Pro 物理 Type-C 端口仅接线 **USB 2.0**（无 SuperSpeed 差分对，无 DP Alt-Mode，即使在原厂 ColorOS 下亦如此）。**P3.17** 固化 HS-only + `qcom,select-utmi-as-pipe-clk`（`gcc_usb3_prim_phy_pipe_clk = 0/0`），修复 `dwc3_qcom_suspend()` Device 模式下误报 `HS-PHY not in L2`，并启用 USB Host 常用驱动（`uas`、`cdc_ncm`、`rndis_host`、`ax88179_178a`、`asix`、`cdc-acm`、`ch341`、`ftdi_sio`、`pl2303`）与 ConfigFS `F_HID`/`F_UAC2`。
- **音频与电池**：WCD9385 + 双路 TFA9874 立体声扬声器 + `qcom_battmgr`（P3.11–P3.14 累计修复 `enum 9` 中断风暴、墙充 `type=9` 2.0A 限流与 VoocPHY `COMMU_TIME_OUT` 回落 [P3.11]，支持 USB-PD/PPS `0x10004` PDO 解码与阶梯 AICL [P3.12]，修复 `mAh/uAh` 满充容量单位导出消除 `upowerd` `nan` [P3.13]，以及 256B OEM 电量计缓冲异步刷新与缓存直读消除 ~450ms sysfs 阻塞 [P3.14]）。

## 2. 未处理 / 暂缓模块与已知限制

根据当前阶段收敛范围，以下模块**暂不作为当前目标 / 尚未适配**：
- **5G 基带调制解调器 (`modem` / `ipa`)**：未启用蜂窝数据与通话。
- **SuperVOOC / UFCS 私有快充协议**：当前仅支持标准 USB-PD 充电。
- **摄像头子系统 (`camss` / IMX766 / OV08D / OV02B)**：未启用拍照与预览。
- **屏下指纹识别**：未适配 TEE/光学指纹。
- **CDSP / Hexagon NPU (`remoteproc_cdsp`)**：暂缓 / 待开发（`32300000`, `/dev/fastrpc-cdsp`），常规桌面与视频解码负载暂不使用，需额外 S2R/功耗验证。
- **VPU2.0 硬件编码 (`/dev/video1`)**：暂缓（SM8475 `vpu20_4v` 编码路径触发 TZ 复位，已安全屏蔽 `/dev/video1` 注册）。
- **R4 / R5 深度功耗收敛**：`s2idle` Connected Standby (`D3hot + MHI M3 + PCIe PME`) 已在 P3.15 完成，**P3.16** 已进一步实现内核原生 **PCIe ASPM L1 + L1.1**；触发 `AER SDES` 的 **L1.2**（已屏蔽）、带外 **L2 + GPIO 96 `PEWAKE#`**（受限于 `WLAN.HSP.1.1` / 缺乏高通 DRV 协调，仅作为 `allow_l2_wow=1` 开关保留）以及完整的 AOSS/DDR sleep-set 功耗收敛仍暂缓。

## 3. 敏感信息脱敏说明

仓库内已对所有设备隐私及个人环境信息进行脱敏处理：
- 宿主机工作区绝对路径替换为 `<WORKSPACE>` / `<HOME>`；
- 设备序列号替换为 `0123456789ABCDEF`（`rootfs/usr/local/sbin/acepro-usb-gadget.sh`）或 `<DEVICE_SERIAL>`；
- 蓝牙固定地址替换为本地管理占位地址 `02:00:00:00:00:01`（`rootfs/usr/local/sbin/acepro-bt-addr.sh`，请按实际设备修改）；
- 测试 Wi-Fi SSID、BSSID 及内网 IP 段均已替换为占位符。

## 4. 目录结构

```text
.
├── README.md
├── .gitignore
├── docs/
│   ├── PROJECT_HANDOVER_GUIDE.md   # 脱敏版工程指导手册 (v2.10)
│   └── MILESTONES_SUMMARY.md       # P3.8–P3.17 里程碑与验收摘要
├── kernel/
│   ├── configs/ovaltine_p3_17.config
│   ├── dts/{sm8475-oneplus-ovaltine.dts,sm8475-ovaltine.dtso}
│   ├── drivers/panel-boe-rm692e5.c
│   └── patches/                    # 按 0001 -> 0012 顺序应用到 Linux 7.3-rc4 (6d6be0ba1)
└── rootfs/
    ├── etc/{phosh/phoc.ini,systemd/system/*.service,udev/rules.d/90-acepro-input.rules}
    └── usr/
        ├── lib/systemd/system-sleep/acepro-wowlan
        └── local/{bin/acepro-display-sync.py,sbin/*.sh,sbin/acepro-idle-suspend.py}
```

## 5. 内核打补丁与构建指引

1. 准备主线 Linux `7.3-rc4`（基线 commit `6d6be0ba1`），放入新增板级文件：
   ```bash
   cp kernel/dts/sm8475-oneplus-ovaltine.dts kernel/dts/sm8475-ovaltine.dtso <LINUX_SRC>/arch/arm64/boot/dts/qcom/
   cp kernel/drivers/panel-boe-rm692e5.c <LINUX_SRC>/drivers/gpu/drm/panel/
   ```
2. 按编号顺序应用补丁：
   ```bash
   for p in kernel/patches/[0-9][0-9][0-9][0-9]-*.patch; do git -C <LINUX_SRC> apply "$p"; done
   ```
3. 使用 `kernel/configs/ovaltine_p3_17.config` 作为 `.config`，设置 `ARCH=arm64 CROSS_COMPILE=aarch64-linux-gnu- LOCALVERSION=` 编译内核镜像、`dtbs` 与 `modules`。

> [!WARNING]
> **双槽位安全红线**：本移植仅在 **Slot `_a`**（`boot_a` / `vendor_boot_a` / `dtbo_a`）调试，**严禁刷写或修改 Slot `_b`**（保留出厂系统作为急救回退）。
