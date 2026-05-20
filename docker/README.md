# Hermes Agent — Docker

## Official image

```bash
docker pull nousresearch/hermes-agent:main
docker run -it --rm -v hermes-data:/opt/data nousresearch/hermes-agent:main
```

## Development build (local code on top of official image)

When you've modified the source and want to test in a container without
rebuilding from scratch, use `Dockerfile.dev` from the repo root:

```bash
# Python-only changes (most common) — seconds
docker build -f Dockerfile.dev -t hermes-agent:dev --build-arg BUILD_ASSETS=0 .

# TUI / web changes — a minute or two
docker build -f Dockerfile.dev -t hermes-agent:dev .

# Run
docker run -it --rm -v hermes-data:/opt/data hermes-agent:dev
```

**How it works:** the official image installs Hermes as an *editable* package
(`uv pip install -e .`), so `/opt/hermes/` IS the package.  The dev Dockerfile
just `COPY`s your local tree over the installed one.  No pip reinstall needed.

Copy time is near-instant because `.dockerignore` excludes `node_modules`,
`.venv`, `.git`, and build artifacts.
