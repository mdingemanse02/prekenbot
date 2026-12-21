# whisper.cpp met Vulkan: draait op AMD (ook oudere kaarten zonder ROCm), Intel en NVIDIA; zonder GPU op de CPU
FROM python:3.12-slim-trixie AS whisper
RUN apt-get update && apt-get install -y --no-install-recommends build-essential cmake git ca-certificates glslc libvulkan-dev spirv-headers
RUN git clone --depth 1 --branch v1.9.6 https://github.com/ggml-org/whisper.cpp /src \
 && cmake -S /src -B /build -DGGML_VULKAN=1 -DBUILD_SHARED_LIBS=OFF -DCMAKE_BUILD_TYPE=Release \
 && cmake --build /build -j --target whisper-cli

FROM python:3.12-slim-trixie
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg libgomp1 libvulkan1 mesa-vulkan-drivers \
 && rm -rf /var/lib/apt/lists/*
COPY --from=whisper /build/bin/whisper-cli /usr/local/bin/
# yt-dlp heeft een JS-runtime nodig voor YouTube
COPY --from=denoland/deno:bin /deno /usr/local/bin/deno
RUN pip install --no-cache-dir "yt-dlp[default]"
ENV PYTHONUNBUFFERED=1
WORKDIR /app
COPY app.py prekenbot.html vergaderingen.html ./
EXPOSE 8080
# YouTube breekt oude yt-dlp-versies regelmatig: bij elke start bijwerken
CMD ["sh", "-c", "pip install -qU --no-cache-dir 'yt-dlp[default]'; exec python app.py"]
