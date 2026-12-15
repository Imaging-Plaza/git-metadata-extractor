FROM ghcr.io/astral-sh/uv:python3.12-bookworm

# Set locale to avoid warnings
ENV LC_ALL=C.UTF-8
ENV LANG=C.UTF-8

# System tools for operators. No `just`: nothing in the image runs it, and its
# install script (just.systems) answered CI with HTTP 403 twice on 2026-12-02,
# failing the image build.
RUN apt-get update && apt-get install -y \
    sudo \
    curl \
    jq \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*

# Crear usuario no-root con UID/GID que suele usar VS Code (1000:1000)
RUN useradd -ms /bin/bash -u 1000 non-root-user \
    && apt-get update && apt-get install -y sudo \
    && echo "non-root-user ALL=(ALL) NOPASSWD:ALL" >> /etc/sudoers

WORKDIR /app
COPY git_metadata_extractor ./git_metadata_extractor
# Ship operational scripts (e.g. scripts/v2/migrate_monolith_to_split.py) so
# operators can run migrations/re-ingest inside the container without
# bind-mounting them from a checkout.
COPY scripts ./scripts
COPY pyproject.toml .
COPY tools/config/gunicorn_conf.py ./gunicorn_conf.py

# The v3 SHACL shapes: the ontology release pinned in config/ontology.lock.json
# plus ontology/patches/, as scripts/v2/prepare_ontology.py writes them into the
# ignored vendor/ directory before the build. Without them
# `canonical_shapes_available()` is false and the shacl_gate validates v3 output
# against the v2.1.2 bundle. A build from a checkout where that script has not
# run fails here instead. The patch loop re-applies only what is missing, and the
# line-ending pass keeps an image built on a Windows host identical to a CI one.
COPY vendor/open-pulse-ontology/src/ontology ./vendor/open-pulse-ontology/src/ontology
COPY ontology/patches ./ontology/patches
RUN cd vendor/open-pulse-ontology \
    && find src/ontology -type f -exec sed -i 's/\r$//' {} + -exec chmod 0644 {} + \
    && for patch in ../../ontology/patches/*.patch; do \
         [ -e "$patch" ] || continue; \
         git apply --check -R "$patch" 2>/dev/null || git apply "$patch" || exit 1; \
       done \
    && for layer in shapes-canonical shapes-raw shapes-provenance \
         definitions-canonical definitions-raw definitions-provenance \
         enumerations-canonical enumerations-raw; do \
         test -s "src/ontology/ontology-$layer.ttl" \
           || { echo "missing ontology-$layer.ttl: run scripts/v2/prepare_ontology.py before the build" >&2; exit 1; }; \
       done

# The extractor talks to sources over HTTP; its image contains no index library.
RUN uv pip install --system .

# Create data directory for cache and ensure proper permissions
RUN mkdir -p /app/data && chown -R non-root-user:non-root-user /app

USER non-root-user

# Set PYTHONPATH to include /app so the package resolves from the copied tree
ENV PYTHONPATH=/app

ENV WORKERS=2

# Use gunicorn config file with memory optimizations
ENTRYPOINT ["gunicorn", "git_metadata_extractor.app:app", "--config", "gunicorn_conf.py"]
