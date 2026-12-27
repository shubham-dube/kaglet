#!/usr/bin/env bash
# Build both copies of Kaggle's runtime. The tests start and stop them.
set -e
cd "$(dirname "$0")"
docker build -q -t kaglet-testbed:latest . &
docker build -q --build-arg IPYKERNEL=ipykernel==6.17.1 -t kaglet-testbed:old . &
wait
