# Baseline image for apps/web (development server, issue #85).
# Build context: the repository root (`docker build -f apps/web/Dockerfile .`).
ARG NODE_VERSION=22
FROM node:${NODE_VERSION}-bookworm-slim
ENV COREPACK_ENABLE_DOWNLOAD_PROMPT=0
RUN corepack enable
WORKDIR /src
COPY package.json pnpm-lock.yaml pnpm-workspace.yaml .npmrc tsconfig.base.json ./
COPY packages ./packages
COPY apps/web ./apps/web
COPY modules ./modules
COPY tools ./tools
RUN pnpm install --no-frozen-lockfile --filter @justerp/web...
EXPOSE 5173
CMD ["pnpm", "--filter", "@justerp/web", "dev", "--host"]
