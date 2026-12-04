ARG BASE_IMAGE=python:3.13-slim
FROM ${BASE_IMAGE}
WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir ".[ui,plugins,mcp]"
ENV MINI_AGENT_HOST=0.0.0.0 MINI_AGENT_PORT=8765 MINI_AGENT_DATA_DIR=/data
EXPOSE 8765
CMD ["mini-agent-ui"]
