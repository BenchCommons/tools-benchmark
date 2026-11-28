FROM python:3.12.11-slim-bookworm
COPY server.py /app/server.py
CMD ["python3", "/app/server.py"]
