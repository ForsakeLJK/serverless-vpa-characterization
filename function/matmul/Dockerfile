FROM node:22.14.0-bookworm-slim
WORKDIR /app
COPY package*.json ./
RUN npm ci --omit=dev
COPY kernel.js server.js ./
EXPOSE 8080 8081
CMD ["node", "/app/server.js"]
