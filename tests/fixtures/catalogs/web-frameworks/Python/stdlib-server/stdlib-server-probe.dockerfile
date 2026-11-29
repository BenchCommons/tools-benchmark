FROM python:3.12.11-slim-bookworm
COPY server.py /app/server.py
ENV SERVER_MODE=probe
CMD ["python3", "/app/server.py"]
