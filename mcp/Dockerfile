# syntax=docker/dockerfile:1
ARG PYTHON_IMAGE=python:3.12-slim
FROM ${PYTHON_IMAGE}

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /opt/xreds-mcp
COPY requirements.txt ./
RUN python -m pip install --no-cache-dir -r requirements.txt
COPY server.py client.py discovery.py selection.py ./

USER 10001:10001
EXPOSE 8091
ENTRYPOINT ["python", "server.py"]
CMD ["--transport", "streamable-http", "--host", "0.0.0.0"]
