# BetterAuth sidecar (apps/auth, issue #327): identity, sessions and the
# JWKS the API verifies tokens against. Runs the TypeScript sources with
# Node 22's type stripping; no build step.
# Build context: the repository root (`docker build -f apps/auth/Dockerfile .`).
ARG NODE_VERSION=22
FROM node:${NODE_VERSION}-bookworm-slim
ENV COREPACK_ENABLE_DOWNLOAD_PROMPT=0 NODE_ENV=production
RUN corepack enable
WORKDIR /src
COPY package.json pnpm-lock.yaml pnpm-workspace.yaml .npmrc tsconfig.base.json ./
COPY apps/auth ./apps/auth
RUN pnpm install --frozen-lockfile --prod --filter @justerp/auth
WORKDIR /src/apps/auth
USER node
EXPOSE 7527
HEALTHCHECK --interval=10s --timeout=3s --retries=5 \
  CMD node -e "fetch('http://127.0.0.1:7527/health').then(r=>process.exit(r.ok?0:1)).catch(()=>process.exit(1))"
CMD ["node", "--disable-warning=ExperimentalWarning", "src/main.ts"]
