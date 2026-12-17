FROM python:3.12-slim
RUN pip install --no-cache-dir paho-mqtt==2.1.0 tzdata
WORKDIR /app
COPY analytics.py .
CMD ["python", "-u", "analytics.py"]
