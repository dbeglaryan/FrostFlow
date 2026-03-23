FROM python:3.12-slim

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .

# CLI entry point
ENTRYPOINT ["python", "omni_dl.py"]
CMD ["--help"]
