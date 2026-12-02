#!/usr/bin/env bash
# Pass the image builder and its build subcommand, e.g. minikube -p vpa-serverless image build.
set -euo pipefail
cd "$(dirname "$0")/.."
"$@" -t vpaexp-pagerank:4 function/
"$@" -t vpaexp-matmul:2 function/matmul/
cd function
"$@" -t vpaexp-crud-api:1 -f crud/Dockerfile .
"$@" -t vpaexp-memory:1 -f memory/Dockerfile .
