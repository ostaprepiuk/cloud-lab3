FROM python:3.12-slim-bookworm
RUN useradd -m -r emulator
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY emulator.py sensors.json ./
USER emulator
ENTRYPOINT ["python", "-u", "emulator.py"]
