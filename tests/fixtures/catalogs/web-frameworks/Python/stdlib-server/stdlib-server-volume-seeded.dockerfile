FROM python:3.12.11-slim-bookworm
COPY server.py /app/server.py
RUN mkdir -p /data/config && echo seeded > /data/config/settings.txt
VOLUME /data
CMD ["python3", "/app/server.py"]
