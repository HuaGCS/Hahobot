FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim AS runtime-base

# Install Node.js 20 for the WhatsApp bridge
RUN apt-get update && \
    apt-get install -y --no-install-recommends curl ca-certificates gnupg git bubblewrap openssh-client && \
    mkdir -p /etc/apt/keyrings && \
    curl -fsSL https://deb.nodesource.com/gpgkey/nodesource-repo.gpg.key | gpg --dearmor -o /etc/apt/keyrings/nodesource.gpg && \
    echo "deb [signed-by=/etc/apt/keyrings/nodesource.gpg] https://deb.nodesource.com/node_20.x nodistro main" > /etc/apt/sources.list.d/nodesource.list && \
    apt-get update && \
    apt-get install -y --no-install-recommends nodejs && \
    apt-get purge -y gnupg && \
    apt-get autoremove -y && \
    rm -rf /var/lib/apt/lists/*

FROM runtime-base AS builder

WORKDIR /app
ENV UV_PROJECT_ENVIRONMENT=/opt/hahobot-venv UV_LINK_MODE=copy
# Keep the API and previously bundled channel SDKs available in the shared image.
ARG HAHOBOT_EXTRAS="--extra api --extra discord --extra feishu --extra dingtalk --extra qq --extra mochat"
COPY pyproject.toml uv.lock README.md LICENSE ./
RUN --mount=type=cache,id=hahobot-uv,target=/root/.cache/uv,sharing=locked \
    uv sync --frozen --no-dev --no-install-project $HAHOBOT_EXTRAS

COPY hahobot/ hahobot/
COPY nanobot/ nanobot/
COPY bridge/ bridge/
RUN --mount=type=cache,id=hahobot-uv,target=/root/.cache/uv,sharing=locked \
    uv sync --frozen --no-dev --no-editable $HAHOBOT_EXTRAS

# Install the application read-only for the unprivileged runtime user.
FROM runtime-base AS runtime
COPY --from=builder /opt/hahobot-venv /opt/hahobot-venv
ENV PATH="/opt/hahobot-venv/bin:${PATH}"
RUN useradd -m -u 1000 -s /bin/bash hahobot && \
    install -d -o hahobot -g hahobot /home/hahobot/.hahobot

COPY entrypoint.sh /usr/local/bin/entrypoint.sh
RUN sed -i 's/\r$//' /usr/local/bin/entrypoint.sh && chmod +x /usr/local/bin/entrypoint.sh

USER hahobot
ENV HOME=/home/hahobot
WORKDIR /home/hahobot

# Gateway and API default ports
EXPOSE 18790
EXPOSE 8900

ENTRYPOINT ["entrypoint.sh"]
CMD ["status"]
