# Includes Chromium for the same Playwright version as requirements.txt. Change both together.
FROM mcr.microsoft.com/playwright/python:v1.63.0-noble

RUN apt-get update \
 && apt-get install -y --no-install-recommends xvfb libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz-subset0 fonts-dejavu-core \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
ENV PYTHONUNBUFFERED=1

# Overridden per service in docker-compose.yml.
CMD ["xvfb-run", "-a", "python", "-m", "app.cli", "worker"]
