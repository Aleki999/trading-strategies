FROM python:3.13-slim

ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 TZ=America/New_York
WORKDIR /app
RUN useradd --create-home --uid 1000 bot

COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install .

RUN mkdir -p /app/logs /app/control && chown -R bot:bot /app
USER bot
CMD ["python", "-m", "orb_bot.node"]
