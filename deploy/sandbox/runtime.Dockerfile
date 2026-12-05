FROM node:22-bookworm-slim AS node
FROM python:3.13-slim
COPY deploy/sandbox/runtime.lock /requirements.lock
RUN pip install --no-cache-dir -r /requirements.lock
COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -s /usr/local/lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm
COPY src/mini_agent/execution /app/mini_agent/execution
RUN mkdir -p /workspace /app/mini_agent && touch /app/mini_agent/__init__.py && chown 1000:1000 /workspace
ENV PYTHONPATH=/app
USER 1000:1000
WORKDIR /workspace
CMD ["sleep","infinity"]
