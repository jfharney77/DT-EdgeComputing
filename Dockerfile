# One image for every DT-EdgeComputing service (sim / edge / central / twin / dashboard).
# Each compose service runs a different module via its `command:` — honest edge topology,
# one process per container (spec 06).
FROM python:3.12-slim

WORKDIR /app

# Deps first for layer caching. Core is stdlib; only paho-mqtt + pyyaml are needed for
# the broker-backed path (LLM calls go over HTTP via urllib — no extra package).
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# Unbuffered so container logs stream; default to the dashboard (compose overrides per service).
ENV PYTHONUNBUFFERED=1
EXPOSE 8077
CMD ["python", "-m", "twin.dashboard"]
