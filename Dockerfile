FROM python:3.12-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1
COPY server.py index.html ./
USER 65534:65534
CMD ["python", "server.py"]
