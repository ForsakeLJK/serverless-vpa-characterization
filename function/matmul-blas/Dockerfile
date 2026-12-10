FROM node:22.14.0-bookworm-slim AS build
RUN apt-get update && apt-get install -y --no-install-recommends gcc libc6-dev libopenblas-pthread-dev && rm -rf /var/lib/apt/lists/*
COPY matmul-blas/blas.c /src/blas.c
RUN cc -O3 -shared -fPIC -I/usr/local/include/node -I/usr/include/$(gcc -print-multiarch)/openblas-pthread /src/blas.c -o /blas.node -lopenblas

FROM node:22.14.0-bookworm-slim
RUN apt-get update && apt-get install -y --no-install-recommends libopenblas0-pthread && rm -rf /var/lib/apt/lists/*
WORKDIR /app
ENV OPENBLAS_NUM_THREADS=1
COPY --from=build /blas.node ./
COPY matmul/server.js matmul-blas/kernel.js ./
RUN node -e "if (require('./kernel').multiply({size:4096,seed:42,products:1}) !== 4365203722388) process.exit(1)"
EXPOSE 8080 8081
CMD ["node", "/app/server.js"]
