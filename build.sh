#!/usr/bin/env bash
# Render build script: runs on every deploy of the main branch.
set -o errexit

pip install --upgrade pip
pip install -r requirements.txt

# Copy CSS/images into staticfiles/ for WhiteNoise to serve.
python manage.py collectstatic --no-input

# Apply all migrations to the hosted (Supabase) PostgreSQL database.
python manage.py migrate --no-input

# Create/refresh the demo accounts (one per role) and sample billing data.
# Safe to run on every deploy: existing records are not duplicated.
python manage.py seed_demo

# Report production-settings problems in the build log (warnings only).
python manage.py check --deploy
