# OnePlus Ace Pro (PGP110 / ovaltine) Mainline Linux (Ubuntu / Phosh)

> [!CAUTION]
> **仅限测试与研究使用，禁止用于正式生产环境（FOR TESTING & RESEARCH ONLY — NOT FOR PRODUCTION USE）**。  
> 本仓库基于主线 Linux `7.3-rc4` 整理，**所有刷写与调试仅限 Slot `_a`，严禁修改或刷写 Slot `_b`**（保留原厂系统作为急救回退）。

## 修改日志 (Changelog)

- **P3.20**：移植 `SM8450/SM8475` Iris2 硬件视频编码器（`/dev/video1`，H.264/HEVC）与 `secure-nonpixel`（`0x2184`）Secure ARP 缓冲区及 MXC 电源轨适配，打通 Jellyfin（`jellyfin-ffmpeg 8.1.3`）全链路硬件解码+编码转码（1080p H.264 9.06x / 274 fps，720p30 HEVC 12x）；上线双模式电源/温控/Wi-Fi 管理器（`acepro-powerctl`、`acepro-idle-suspend.py`、`/etc/acepro-power-mode.conf`，支持 `auto` 插电 NAS 性能常驻与 `battery` 电池省电休眠自动切换）。另已归档 [Jellyfin 硬件转码配置与指南](docs/JELLYFIN_HW_TRANSCODE.md)（`rootfs/srv/jellyfin/config/`）。
- **P3.19**：修复 Wi-Fi 驱动（`ath11k`）崩溃恢复内核 Panic 与 `qrtr-mhi` 关 Wi-Fi 休眠唤醒超时（`-110`），开启 `ATH11K_DEBUGFS` 与动态国家码切换并解锁 6 GHz（Wi-Fi 6E）60 个信道；修复 `qcom_battmgr` 开机偶发超时导致电量停刷的历史缺陷，新增标准 `charge_behaviour` 真旁路供电 / 断充内核接口，并配套上线用户态智能停充守护进程（`acepro-charge-ctrl` + `acepro-chgctl`，默认 80%/75% 旁路停充与温控保护）。
- **P3.18**：修复电池供电下熄屏定格与解锁后触控无响应问题。合成器切换至 Legacy DRM 以消除息屏与刷新率切换报错，显示与触控驱动补充并发锁及熄屏状态门控，同时解决桌面电源管理与自动休眠脚本的竞态并启用日志持久化。
- **P3.17**：启用 VPU2.0 硬件视频解码（暂时屏蔽触发安全异常的硬件编码路径），开放 Adreno 730 完整性能档位，并固化 Type-C USB 2.0 主从模式及常用 USB 外设驱动支持。
- **P3.16**：由内核原生接管 PCIe ASPM 省电状态收敛并屏蔽不稳定的深层链路休眠，同时启用硬件 RTC 定时唤醒与原厂无线监管区域数据库。
- **P3.15**：实现 `s2idle` 网络保活（Connected Standby）与来包自动唤醒，并在息屏后自动切换至低功耗运行模式、亮屏即刻恢复性能。
- **P3.11 – P3.14**：修复电源与电量计驱动的多项兼容性问题，包括墙充限流与私有快充回落、标准 USB-PD 充电协商、电池满充容量单位上报以及异步缓存以消除系统状态读取阻塞。
- **P3.8 – P3.10**：修复休眠唤醒后的触控配置丢失与中断异常，解决 GPU/GMU 空闲无法挂起及内存序缺陷，并收口显示子系统时钟生命周期与 USB 2.0 时钟占用。
- **P3.7**：完成主线 Linux 基础适配，支持 UFS 存储、多刷新率 OLED 显示、触控、GPU 硬件加速、Wi-Fi 6E / 蓝牙及音频输出。

## 当前未适配 / 暂缓项

- **5G 基带**：暂不支持蜂窝移动网络与通话功能。
- **私有快充**：暂不支持 SuperVOOC / UFCS 私有快充协议，仅支持标准 USB-PD 充电。
- **摄像头**：暂未启用后置与前置相机拍照及预览。
- **屏下指纹**：暂未适配光学屏下指纹识别。
- **CDSP**：Hexagon NPU / CDSP 协处理器暂缓适配。
- **VPU 硬件编码**：视频硬件编码路径暂缓（当前仅开放硬件解码）。
- **深度功耗收敛**：更深层的芯片级休眠功耗与 PCIe 物理低功耗状态暂缓。

## 文档指引

详细的硬件适配清单、内核补丁说明、构建与刷机步骤及实机验证记录，请参阅 [工程指导手册](docs/PROJECT_HANDOVER_GUIDE.md) 与 [里程碑交付摘要](docs/MILESTONES_SUMMARY.md)。
