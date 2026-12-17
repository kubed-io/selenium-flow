# The image is a wrapper around the wheel. No browser here — the browser lives
# on the Grid, which is the whole point; this only speaks WebDriver to it.
#
# Two stages, and the thing that passes between them is a VIRTUALENV.
#
# A venv inside a container looks like ceremony — the container is already an
# isolated box with one Python and one project in it. It is not here for
# isolation. It is here for RELOCATION: it makes the whole installed program
# one directory with a layout that does not depend on how the base image's
# Python was packaged, so `COPY --from` can move it in a single instruction.
#
# The alternative is `pip install --prefix=/install` and copying that onto
# /usr/local, which needs no venv and no PATH. It works on these images, but
# where it lands is decided by the interpreter's sysconfig scheme: a
# Debian-packaged Python writes <prefix>/local/lib/pythonX/dist-packages, and a
# python.org one writes <prefix>/lib/pythonX/site-packages. The official
# python:X images are the second, so it would work — until a base image change
# makes it the first, silently. The venv has no such variance. It also keeps
# pip able to SEE the dependency layer, which is what lets the project install
# below be an ordinary one instead of `--no-deps`.
#
# That is the part this used to get wrong. The builder installed the runtime
# dependencies to build a wheel that does not need them, and then the runner
# installed them ALL OVER AGAIN from that wheel. Two full dependency installs,
# and arm64 runs under emulation where the same install costs 222s instead of
# 21s. Copying the venv is what removes the second one.
#
# Dependencies are installed before the source, so that layer is keyed on
# pyproject.toml rather than on every commit — .git is in the build context for
# setuptools_scm, so `COPY . .` in front of the install invalidated it even for
# a docs-only push. That only pays off with a layer cache, and the `type=gha`
# one configured in docker-compose.yaml had never worked: buildx is run from a
# shell step, which the runner does not give ACTIONS_RUNTIME_TOKEN. Fixed in
# kubed-io/actions' build-image, so every repo calling it got the cache it had
# been configuring all along.
#
# Measured end to end, multi-arch: 9m30 before, 4m15 once the duplicate install
# was gone, and ~2m10 once the cache actually hit — 128s, 139s and 145s over
# three runs, each with 9 CACHED layers and nothing reinstalled. The two
# effects are independent, and the first needs no cache at all, which is why
# they are described separately.
ARG PY_VERSION=3.15

# ---- ui: the admin UI, built by npm (§F4.15). Its own stage so Node never
#      reaches the runner; the lockfile alone first, so a UI edit does not
#      reinstall the toolchain. The output is platform-independent, so it is
#      built once on the build host, never again under emulation for arm64.
FROM --platform=$BUILDPLATFORM node:26 AS ui
WORKDIR /ui
COPY ui/package.json ui/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY ui/ ./
RUN npm run build

# ---- builder: the FAT image, because nothing in it ships.
#      python:${PY_VERSION} already carries git — which setuptools_scm needs to
#      resolve the version — and a toolchain for any dependency that has no
#      wheel for the target architecture. Using -slim here would mean an
#      apt-get to put git back.
FROM python:${PY_VERSION} AS builder

WORKDIR /app

# Everything installs in here, and this is what the runner receives.
RUN python -m venv /opt/venv
ENV PATH=/opt/venv/bin:$PATH

# The only two files that decide the dependency set. Keeping the source out of
# this layer is what keeps a UI edit from reinstalling selenium.
COPY pyproject.toml ./
COPY scripts/requirements.py ./scripts/

# The newest kubed-mcp on PyPI (build-image's `fresh`). Those two files alone would
# keep this layer, and the kubed-mcp it installed, until one of them changes.
ARG DEPS_FRESH

RUN <<'SHELL'
set -eu
# Read out of pyproject.toml rather than restated here: a second copy is a
# second thing to keep in step, and the way that fails is an image built
# against dependencies nobody declared. [redis] is baked in so that turning on
# workspaces that survive a restart is a matter of setting STORE_ENGINE=redis and REDIS_HOST, not a different image.
# [telemetry] likewise, so profiles and traces are TELEMETRY_PROFILES and
# TELEMETRY_OTEL away.
pip install --no-cache-dir --upgrade pip
python scripts/requirements.py runtime --extra redis --extra telemetry > /tmp/requirements.txt
pip install --no-cache-dir -r /tmp/requirements.txt
SHELL

# Then our own code, which changes on every commit and installs in seconds.
COPY . .

# The built UI into the package, where pip collects it (§F4.17: optional for a
# source install; the image always has it).
COPY --from=ui /kubed/selenium_flow/http/static kubed/selenium_flow/http/static

RUN <<'SHELL'
set -eu
git config --global --add safe.directory /app
# An ordinary install, extra and all: pip reports every dependency already
# satisfied by the layer above and installs only this project. It self-heals if
# the two ever drift, which `--no-deps` would instead ship as an ImportError —
# and `--no-deps` silently ignores the extras as well.
pip install --no-cache-dir .[redis,telemetry]
# pip is a build tool, and /opt/venv is copied into the runner WHOLE — so
# leaving it here ships it, at whatever version happened to be latest on the
# day, into a production image that has no use for it. Removing it is also what
# keeps .hadolint.yaml's waiver true: the unpinned pip never reaches the image.
pip uninstall --yes pip
SHELL

# ---- runner: slim, and it receives one directory.
#      No git, no toolchain, no source, and no second dependency install.
FROM python:${PY_VERSION}-slim AS runner

COPY --from=builder /opt/venv /opt/venv
ENV PATH=/opt/venv/bin:$PATH

# Copied to the SAME path it was created at, which is the one rule. A venv
# packages everything installed into one self-contained directory a single
# COPY can move — except it is not freely relocatable: it records its own
# absolute path in pyvenv.cfg and in every console script's shebang. Land it
# anywhere else and it points at an interpreter that is not there.
#
# The venv is built against python:${PY_VERSION} and run on its -slim variant:
# same Debian, same interpreter at the same path, so the symlinks and
# pyvenv.cfg still resolve. That is an assumption worth failing the BUILD over
# rather than a running pod, so it is checked here — this imports the whole
# dependency tree, which is what would break if a wheel needed a shared library
# that only the fat image has; pyroscope, which ships a native library, is the
# likeliest.
RUN python -c "from kubed.selenium_flow.server import SeleniumMCP; import pyroscope, opentelemetry.sdk"

# Pyroscope opens a profiled frame's source at this repository and commit (kubed-mcp 0.8).
# Unlike TRANSPORT, config still wins: a telemetry.tags key of the same name beats these.
ENV SERVICE_REPOSITORY=https://github.com/kubed-io/selenium-flow
ARG GIT_SHA
ENV SERVICE_GIT_REF=${GIT_SHA}

# TRANSPORT is baked: kubed-mcp serves stdio by default, and an image overridden
# at the command line must not quietly stop serving HTTP. The cost is that a
# config file's `transport:` loses to it; `-e TRANSPORT` and `--transport` still
# win. HOST and PORT stay unbaked: `server.host` and `server.port` already default
# to 0.0.0.0 and 8000, and a config file can still set them.
ENV TRANSPORT=http
EXPOSE 8000
# How the MCP Registry proves this image is the server it lists.
LABEL io.modelcontextprotocol.server.name="io.kubed/selenium-flow"
# Numeric UID, not the name: with runAsNonRoot set, the kubelet cannot verify a
# non-numeric USER and refuses to start the container.
USER 65534

ENTRYPOINT ["selenium-flow"]
