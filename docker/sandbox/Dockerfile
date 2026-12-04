# Sandbox image with the default acceptance tools.
# python:3.12-slim does not ship pytest or ruff, so a code task verified with
# the default allowlist fails before it can judge the code.
#
#   docker build -t spoon-agent-sandbox:py312 -f docker/sandbox/Dockerfile .
#   SPOON_SANDBOX_IMAGE=spoon-agent-sandbox:py312 spoon-agent serve
#
# When this image is not set, the gateway still starts from python:3.12-slim
# and tries `pip install pytest ruff` inside the task sandbox (needs network).
# A missing tool is reported as such; it is never treated as a passing run.
FROM python:3.12-slim

RUN pip install --no-cache-dir "pytest>=8.0" "ruff>=0.6"

WORKDIR /workspace
