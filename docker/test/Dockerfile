# Backend test environment: the same Python, packages and system tools as the CI
# self-test job, so a failure means the same thing on every machine.
# Build and run it with `make test-env` / `make test-linux`; the source is mounted, not copied.
FROM python:3.11-slim

ARG DEBIAN_MIRROR=mirrors.huaweicloud.com
ARG PIP_INDEX_URL=https://repo.huaweicloud.com/repository/pypi/simple

# redis-server and bubblewrap: tests that exercise the real binaries.
# nodejs, npm: tests that run the shipped JavaScript. git: repository tooling tests.
# libreoffice: Office previews. media-types: the MIME table, as in the production images.
RUN sed -i "s/deb.debian.org/${DEBIAN_MIRROR}/g" /etc/apt/sources.list.d/debian.sources && \
    apt-get update && apt-get install -y --no-install-recommends \
    bubblewrap curl gcc git libc6-dev libreoffice-calc-nogui libreoffice-impress-nogui \
    libreoffice-writer-nogui \
    media-types nodejs npm procps redis-server tzdata zsh \
    && rm -rf /var/lib/apt/lists/*

ENV PIP_INDEX_URL=${PIP_INDEX_URL} \
    PIP_DEFAULT_TIMEOUT=180 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONPATH=/repo/src/backend:/repo

WORKDIR /deps
COPY requirements.txt pyproject.toml ./
# Only the declared dependencies are installed; the package itself comes from the mount.
RUN --mount=type=cache,target=/root/.cache/pip python -c "import tomllib; \
print('\n'.join(tomllib.load(open('pyproject.toml','rb'))['project']['optional-dependencies']['dev']))" > dev.txt && \
    pip install -r requirements.txt -r dev.txt

# Tests expect an ordinary user: several check permission bits that root ignores.
RUN useradd -m -u 1000 tester
USER tester
WORKDIR /repo
