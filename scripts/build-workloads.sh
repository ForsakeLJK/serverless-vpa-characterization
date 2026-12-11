#!/usr/bin/env bash
# Pass the image builder and its build subcommand, e.g. minikube -p vpa-serverless image build.
set -euo pipefail
cd "$(dirname "$0")/.."
"$@" -t vpaexp-pagerank:4 function/
"$@" -t vpaexp-matmul:2 function/matmul/
cd function
"$@" -t vpaexp-matmul-blas-4096:1 -f matmul-blas/Dockerfile .
"$@" -t vpaexp-crud-api:1 -f crud/Dockerfile .
"$@" -t vpaexp-crud-api-large:1 -f crud/Dockerfile.large .
"$@" -t vpaexp-crud-api-rich:1 -f crud/Dockerfile.rich .
"$@" -t vpaexp-crud-api-rich-spring:1 crud-spring/
"$@" -t vpaexp-memory:1 -f memory/Dockerfile .
