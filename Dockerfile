ARG BASE_IMAGE=python:3.13-slim
FROM ${BASE_IMAGE}
WORKDIR /app
COPY requirements.lock ./
RUN pip install --no-cache-dir -r requirements.lock
RUN pip install --no-cache-dir setuptools==80.9.0
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir --no-deps --no-build-isolation .
ENV MINI_AGENT_HOST=0.0.0.0 MINI_AGENT_PORT=8765 MINI_AGENT_DATA_DIR=/data MINI_AGENT_BLOCK_STDIO_MCP=1
EXPOSE 8765
CMD ["mini-agent-ui"]
