#!/bin/sh
set -e

# The Fly volume is mounted at /app/data. The conversations DB lives there.
# The vacancy list is refreshed from the image on every deploy, so updating
# data/BaitAlMinhaj_Vacancies_AI_READY.xlsx and running `fly deploy` updates the bot.
mkdir -p /app/data
cp -f /app/data_seed/BaitAlMinhaj_Vacancies_AI_READY.xlsx /app/data/BaitAlMinhaj_Vacancies_AI_READY.xlsx

exec "$@"
