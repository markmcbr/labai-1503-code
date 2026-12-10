# The lab web page (setup checklist, agent chat, status, audit). Build once; ./lab.sh ui does it for you:
#   docker compose build
#
# The lab folder is mounted at /app when it runs, so the code, .env, keys/intersight.pem, logs/ and
# reports/ all stay in the folder VS Code has open. Nothing secret is baked into the image.
# The container runs as the same user as the person who started it (see docker-compose.yml), so
# the files it writes (.env, logs/) belong to them.
FROM python:3.12-slim

COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt && rm /tmp/requirements.txt

# HOME is writable for whatever user id the container runs as; no .pyc files in the mounted folder
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 HOME=/tmp
WORKDIR /app/ui
EXPOSE 8080
CMD ["python", "-m", "app.main"]
