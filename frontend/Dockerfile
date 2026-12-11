# Production image for the dashboard (Phase 9): build the static site with Node, then serve it
# with Caddy. Caddy also forwards API paths to the backend (one origin, so no CORS, the same as
# the Vite dev proxy) and gets an HTTPS certificate automatically for SITE_ADDRESS.

FROM node:24-alpine AS build
WORKDIR /src
COPY package.json package-lock.json ./
RUN npm ci
COPY . .
RUN npm run build

FROM caddy:2-alpine
COPY Caddyfile /etc/caddy/Caddyfile
COPY --from=build /src/dist /srv
