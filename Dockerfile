# The command line and the server, without the window
FROM python:3.13-slim

RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY . .
RUN pip install --no-cache-dir .

ENTRYPOINT ["frostflow"]
CMD ["--help"]
