FROM gcc:14.2.0-bookworm AS build
COPY memory/*.c /src/
RUN gcc -std=c11 -D_POSIX_C_SOURCE=200809L -O3 -shared -fPIC /src/*.c -o /kernels.so

FROM python:3.12.8-slim-bookworm
WORKDIR /app
COPY --from=build /kernels.so ./
COPY server.py memory/*.py ./
EXPOSE 8080 8081
CMD ["python", "server.py"]
