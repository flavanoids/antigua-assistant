# Antigua server on the CPU, for trying it out (docker/compose.try.yaml).
# A real install runs on the host with a GPU: docs/deployment.md.
FROM python:3.12-slim
RUN apt-get update -qq \
    && apt-get install -y -qq --no-install-recommends espeak-ng ffmpeg iputils-ping \
    && rm -rf /var/lib/apt/lists/*
RUN useradd --system --uid 10001 --create-home --home-dir /home/antigua antigua
WORKDIR /app
COPY server/requirements.txt server/requirements.txt
RUN pip install --no-cache-dir -q -r server/requirements.txt
COPY --chown=antigua:antigua . .
RUN mkdir -p /config /app/data /app/logs /app/audio_out && chown -R antigua:antigua /config /app/data /app/logs /app/audio_out
USER antigua
ENV ANTIGUA_CONFIG=/config/server.yaml
EXPOSE 9393
ENTRYPOINT ["sh", "docker/try-entrypoint.sh"]
CMD ["python", "server/antigua_server.py"]
