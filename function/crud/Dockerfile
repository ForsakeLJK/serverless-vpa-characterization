FROM python:3.12.8-slim-bookworm
WORKDIR /app
COPY server.py crud/crud.py ./
ENV FUNCTION_MODULE=crud
EXPOSE 8080 8081
CMD ["python", "server.py"]
