FROM node:22-bookworm-slim AS node
WORKDIR /worker
COPY execution-worker/package*.json ./
RUN npm ci --omit=dev --ignore-scripts
COPY execution-worker/worker.mjs ./
FROM python:3.13-slim
COPY deploy/sandbox/manager.lock /requirements.lock
RUN pip install --no-cache-dir -r /requirements.lock
COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /worker /worker
COPY src/mini_agent /app/mini_agent
ENV PYTHONPATH=/app
CMD ["python","-m","mini_agent.execution.service"]
