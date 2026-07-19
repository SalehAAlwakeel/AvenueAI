#!/bin/sh
set -e

# The Fly volume is mounted at /app/data and is empty on first boot.
# Seed the listings file once from the image; the conversations DB is
# created fresh by init_db() and lives entirely on the volume.
mkdir -p /app/data
if [ ! -f /app/data/BaitAlMinhaj_Vacancies_AI_READY.xlsx ]; then
  cp /app/data_seed/BaitAlMinhaj_Vacancies_AI_READY.xlsx /app/data/BaitAlMinhaj_Vacancies_AI_READY.xlsx
fi

exec "$@"
