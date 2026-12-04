FROM python:3.13-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1 HOST=0.0.0.0 PORT=8000 DATA_DIR=/data
COPY server.py index.html ./
RUN useradd -u 1000 -m app && mkdir -p /data && chown app:app /data
USER app
VOLUME /data
EXPOSE 8000
CMD ["python3", "server.py"]
