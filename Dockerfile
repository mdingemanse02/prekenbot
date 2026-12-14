FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/*
# yt-dlp heeft een JS-runtime nodig voor YouTube
COPY --from=denoland/deno:bin /deno /usr/local/bin/deno
# cuBLAS/cuDNN zodat faster-whisper een NVIDIA-GPU kan gebruiken; zonder GPU draait het op de CPU
# av<19: faster-whisper 1.2.1 gebruikt een optie die PyAV 19 heeft geschrapt
RUN pip install --no-cache-dir "yt-dlp[default]" faster-whisper "av<19" nvidia-cublas-cu12 "nvidia-cudnn-cu12==9.*"
ENV LD_LIBRARY_PATH=/usr/local/lib/python3.12/site-packages/nvidia/cublas/lib:/usr/local/lib/python3.12/site-packages/nvidia/cudnn/lib \
    HF_HOME=/data/models PYTHONUNBUFFERED=1
WORKDIR /app
COPY app.py index.html ./
EXPOSE 8080
# YouTube breekt oude yt-dlp-versies regelmatig: bij elke start bijwerken
CMD ["sh", "-c", "pip install -qU --no-cache-dir 'yt-dlp[default]'; exec python app.py"]
