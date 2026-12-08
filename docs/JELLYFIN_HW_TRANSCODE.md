# Jellyfin SM8475 Iris2 V4L2M2M 硬件转码配置与使用指南

> [!NOTE]
> 本文档对应 **P3.20** 及后续 Jellyfin 实机调优配置，适用于 OnePlus Ace Pro（`ovaltine` / SM8475）Ubuntu ARM64 环境。

## 1. 前置条件

- 内核已包含 P3.20 `qcom-iris` 编码器补丁（`0018-p3_20-sm8475-iris2-encoder-secure-arp.patch`），设备节点就绪：
  - `/dev/video0`（Iris 解码器）
  - `/dev/video1`（Iris 编码器，`secure-nonpixel` IOMMU）
  - `/dev/dri`（`renderD128`）

## 2. 配置文件说明

仓库已备份可复现的最小配置（不含用户数据库、凭据与日志）：

- [`rootfs/srv/jellyfin/config/bin/ffmpeg`](../rootfs/srv/jellyfin/config/bin/ffmpeg)：FFmpeg V4L2M2M 兼容包装脚本，负责：
  1. 将 Jellyfin 硬编码的 `format=yuv420p` / `-pix_fmt yuv420p` 自动替换为 Iris2 要求的 `nv12`；
  2. 剔除 `-force_key_frames`（避免 `qcom-iris` 在周期强制关键帧 ioctl 处卡死，改由 `-g` 原生硬件 GOP 控制）；
  3. 对 8-bit H.264（`yuv420p` / `yuvj420p`）自动注入 `-c:v h264_v4l2m2m` 启用 `/dev/video0` 硬件解码（HEVC 保留 CPU 软解以确保 8-bit/10-bit 稳定）。
- [`rootfs/srv/jellyfin/config/config/encoding.xml`](../rootfs/srv/jellyfin/config/config/encoding.xml)：核心参数：
  - `HardwareAccelerationType = v4l2m2m`
  - `EncoderAppPathDisplay = /config/bin/ffmpeg`
  - `EnableThrottling = true`、`ThrottleDelaySeconds = 120`（缓冲够 120 秒后自动暂停转码，降低持续功耗与发热）
  - `EncodingThreadCount = 4`（限制 CPU 滤镜/软解线程数上限，避免 8 核满载）
  - `AllowHevcEncoding = false`（避免回落 `libx265` CPU 软编）
  - `EnableDecodingColorDepth10Hevc = false`

## 3. 部署与启动命令

```bash
mkdir -p /srv/jellyfin/config/bin /srv/jellyfin/config/config /srv/jellyfin/cache /srv/jellyfin/media
# 将仓库中的 rootfs/srv/jellyfin/config/bin/ffmpeg 与 encoding.xml 放到对应目录后：
chmod 755 /srv/jellyfin/config/bin/ffmpeg
ln -sf /usr/lib/jellyfin-ffmpeg/ffprobe /srv/jellyfin/config/bin/ffprobe

docker run -d \
  --name jellyfin \
  --restart unless-stopped \
  --network host \
  --device /dev/video0:/dev/video0 \
  --device /dev/video1:/dev/video1 \
  --device /dev/dri:/dev/dri \
  -v /srv/jellyfin/config:/config \
  -v /srv/jellyfin/cache:/cache \
  -v /srv/jellyfin/media:/media \
  -e JELLYFIN_FFMPEG=/config/bin/ffmpeg \
  ghcr.io/jellyfin/jellyfin:latest
```

## 4. 实测转码表现与边界（1080p/4K → 720p H.264）

| 片源类型 | 解码 | 滤镜（缩放/色调） | 编码 | 实测速度 | 结论 |
|---|---|---|---|---|---|
| 1080p60 H.264 (8-bit SDR) | 硬件 (`/dev/video0`) | CPU (4 线程) | 硬件 (`/dev/video1`) | **1.44x (88 fps)** | 流畅 |
| 1080p60 HEVC (8-bit SDR) | CPU (4 线程) | CPU (4 线程) | 硬件 (`/dev/video1`) | **1.91x (117 fps)** | 流畅 |
| 1080p60 HEVC (10-bit SDR) | CPU (4 线程) | CPU (4 线程) | 硬件 (`/dev/video1`) | **1.55x (94 fps)** | 流畅 |
| 4K60 HEVC (10-bit HDR10) | CPU (4 线程) | CPU (`scale` + `tonemapx`) | 硬件 (`/dev/video1`) | **0.28x (17 fps)** | 建议客户端 Direct Play |
