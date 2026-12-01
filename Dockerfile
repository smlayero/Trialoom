FROM python:3.12-slim AS build
WORKDIR /build
ENV UV_PROJECT_ENVIRONMENT=/opt/venv UV_PYTHON_DOWNLOADS=never UV_LINK_MODE=copy
RUN python -m pip install --no-cache-dir uv==0.6.12
COPY pyproject.toml uv.lock README.md LICENSE ./
RUN uv sync --locked --no-dev --extra agent --no-install-project
COPY src/ src/
RUN uv sync --locked --no-dev --extra agent --no-editable

FROM python:3.12-slim
ENV PATH="/opt/venv/bin:${PATH}" PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN groupadd --gid 10001 trialoom && useradd --uid 10001 --gid trialoom --create-home trialoom \
    && install -d -o trialoom -g trialoom /data
COPY --from=build /opt/venv /opt/venv
USER trialoom
WORKDIR /home/trialoom
EXPOSE 8765
STOPSIGNAL SIGINT
ENTRYPOINT ["trialoom"]
CMD ["serve", "--host", "0.0.0.0", "--port", "8765", "--root", "/data"]
