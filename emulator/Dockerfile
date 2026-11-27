FROM python:3.13-slim-bookworm
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && useradd --create-home --uid 10001 emulator
COPY emulator.py config.json ./
USER emulator
ENV PYTHONUNBUFFERED=1
ENTRYPOINT ["python", "emulator.py"]
CMD ["--duration", "300"]
