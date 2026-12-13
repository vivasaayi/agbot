FROM python:3.12-slim@sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b
WORKDIR /srv
RUN apt-get update && apt-get install -y --no-install-recommends libexpat1 postgresql-client && rm -rf /var/lib/apt/lists/*
COPY deploy/gis/requirements.lock requirements-raster.txt
RUN pip install --no-cache-dir --only-binary=:all: -r requirements-raster.txt
COPY --chmod=0444 scripts/raster_authority.py scripts/appliance_migration.py scripts/appliance_migration.sql scripts/gis_sync.py scripts/hosted_cutover.py scripts/hosted_spatial.sql scripts/postgis_projection.py scripts/postgis_projection.sql ./
USER 999:999
ENTRYPOINT ["python","-B","/srv/raster_authority.py"]
CMD ["worker"]
RUN python -B -c "import rasterio, boto3, psycopg"
ARG AGRODRONE_COMMIT
LABEL org.opencontainers.image.revision="${AGRODRONE_COMMIT}"
