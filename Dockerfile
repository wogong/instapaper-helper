FROM node:24-bookworm-slim AS pages
WORKDIR /app
COPY package*.json ./
RUN npm ci --no-audit --no-fund

FROM python:3.13-slim-bookworm
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-install-project
COPY --from=pages /usr/local/bin/node /usr/local/bin/node
COPY --from=pages /app/node_modules node_modules
COPY helper helper
RUN uv sync --frozen && node_modules/.bin/wrangler --version
CMD [".venv/bin/instapaper-helper", "run"]
