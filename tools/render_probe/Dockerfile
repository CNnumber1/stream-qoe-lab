# 渲染侧首帧（TTFF）探针容器
#
# 目的：把「起播 -> 首帧进入呈现管线」这段测量做成可复现的环境，
#       用容器化的无头 Chrome + SwiftShader 替代真实用户端渲染呈现测量。
#
# 它**不能**替代的东西（写在这里是为了防止内部 demo 时说过头）：
#   - 显示器物理出光 / vsync 相位
#   - 真机 GPU 硬解与显卡驱动差异
#   - 真实网络抖动、乱序、重传
#
# 构建：
#   docker build -t strearnqoealab/render-probe:0.7 tools/render_probe
#
# 运行（需要 NET_ADMIN 才能用 netem；不加则仅有应用层限速）：
#   docker run --rm --cap-add=NET_ADMIN \
#     -v /path/to/media:/media:ro -v /path/to/out:/out \
#     strearnqoealab/render-probe:0.7 \
#     --root /media --out /out --media a.mp4 --kbps 0 1000 --reps 3
#
# 说明：容器内用 tc netem 做链路级带宽整形，与应用层的 server.py --kbps
# 是**两套独立机制**，不要在同一组实验里同时开并当作单一变量。

FROM python:3.11-slim

ENV DEBIAN_FRONTEND=noninteractive \
    RENDER_PROBE_CHROME=/usr/bin/chromium \
    PYTHONUNBUFFERED=1

RUN apt-get update && apt-get install -y --no-install-recommends \
        chromium \
        ffmpeg \
        iproute2 \
        ca-certificates \
        fonts-noto-cjk \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /probe
COPY server.py player.html runner.py analyze.py netem.sh ./
RUN chmod +x netem.sh

# 无头 Chrome 在容器内必须走 SwiftShader（无 GPU），并放宽 /dev/shm
ENV CHROME_EXTRA_ARGS="--no-sandbox --disable-dev-shm-usage --use-angle=swiftshader"

ENTRYPOINT ["python", "runner.py"]
CMD ["--help"]
