
FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt requirements-dev.txt ./
RUN pip install --no-cache-dir -r requirements-dev.txt

# Run as an ordinary user, not root (SA-016 b). This image is the local dev container (docker exec ... pytest); Render
# runs the bot as a plain Python service. If a bind-mounted folder ever refuses writes on your machine, the cause is the
# user id: change 1000 to your own id, or remove the two lines below to go back to root.
RUN useradd --create-home --uid 1000 scrollping
USER scrollping
